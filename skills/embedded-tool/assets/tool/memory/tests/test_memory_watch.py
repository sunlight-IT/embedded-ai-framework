import json
import sys
import unittest
from pathlib import Path
from unittest import mock


TOOL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import memory
import memory_target
from test_memory_target import CONFIG, FakeImage, FakeSession, InitHaltSession


RAW_CONFIG = json.loads((TOOL_ROOT / "memory.json").read_text(encoding="utf-8"))


def watchProfile(**overrides) -> dict:
    profile = {
        "action": "watch",
        "intervalMs": 50,
        "maxSamples": 3,
        "haltMode": "perSample",
        "samples": [
            {"kind": "memory", "label": "a", "address": "0x24000000", "width": 32, "count": 1},
        ],
    }
    profile.update(overrides)
    return profile


def runWatch(profile: dict, session=None, image=None, emit=None) -> tuple:
    session = session or FakeSession("running")
    request = {
        "action": "watch",
        "profileName": "watch_test",
        "profile": profile,
        "config": CONFIG,
        "image": image or FakeImage(),
        "emit": emit,
    }
    with mock.patch.object(memory_target, "_precheckPorts"), mock.patch.object(
        memory_target, "createSession", return_value=session
    ):
        result = memory_target.runWatch(request)
    return result, session


class WatchValidationTests(unittest.TestCase):
    def validate(self, profile: dict) -> dict:
        raw = json.loads(json.dumps(RAW_CONFIG))
        raw["profiles"]["watch_test"] = profile
        raw["defaults"]["profiles"]["watch"] = "watch_test"
        return memory.validateConfig(raw, TOOL_ROOT / "memory.json")

    def test_valid_profile_is_accepted(self):
        config = self.validate(watchProfile())
        self.assertEqual(config["profiles"]["watch_test"]["samples"][0]["label"], "a")

    def test_missing_samples_is_rejected(self):
        with self.assertRaises(memory.ConfigError) as ctx:
            self.validate({"action": "watch", "intervalMs": 100})
        self.assertEqual(ctx.exception.code, "config_type")

    def test_empty_samples_is_rejected(self):
        with self.assertRaises(memory.ConfigError):
            self.validate(watchProfile(samples=[]))

    def test_duplicate_label_is_rejected(self):
        sample = {"kind": "memory", "label": "dup", "address": "0x24000000", "width": 32, "count": 1}
        with self.assertRaises(memory.ConfigError) as ctx:
            self.validate(watchProfile(samples=[sample, dict(sample)]))
        self.assertEqual(ctx.exception.code, "config_duplicate")

    def test_interval_below_minimum_is_rejected(self):
        with self.assertRaises(memory.ConfigError) as ctx:
            self.validate(watchProfile(intervalMs=10))
        self.assertEqual(ctx.exception.code, "config_range")

    def test_variable_sample_rejects_address(self):
        sample = {"kind": "variable", "label": "v", "name": "a.b", "address": "0x24000000"}
        with self.assertRaises(memory.ConfigError) as ctx:
            self.validate(watchProfile(samples=[sample]))
        self.assertEqual(ctx.exception.code, "config_selector_conflict")

    def test_memory_sample_requires_width(self):
        sample = {"kind": "memory", "label": "m", "address": "0x24000000", "count": 1}
        with self.assertRaises(memory.ConfigError):
            self.validate(watchProfile(samples=[sample]))

    def test_unknown_halt_mode_is_rejected(self):
        with self.assertRaises(memory.ConfigError) as ctx:
            self.validate(watchProfile(haltMode="sometimes"))
        self.assertEqual(ctx.exception.code, "config_enum")


class WatchRuntimeTests(unittest.TestCase):
    def test_samples_and_interval_bound(self):
        result, session = runWatch(watchProfile(maxSamples=3))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["details"]["samples"], 3)
        self.assertEqual(result["details"]["stopReason"], "maxSamples")
        self.assertEqual(session.calls.count("halt"), 3)
        self.assertEqual(session.calls.count("resume"), 3)

    def test_duration_stops_before_max_samples(self):
        result, _ = runWatch(watchProfile(maxSamples=0, durationMs=120, intervalMs=50))
        self.assertIn(result["details"]["stopReason"], ("duration", "completed"))
        self.assertLessEqual(result["details"]["samples"], 4)

    def test_change_detection_marks_changed_labels(self):
        counter = {"n": 0}

        def reader(address, width, count):
            counter["n"] += 1
            return {"values": [counter["n"]], "transfers": count, "requestedWidth": width}

        session = FakeSession("running")
        session.reader = reader
        events = []
        result, _ = runWatch(watchProfile(maxSamples=3), session=session, emit=events.append)
        self.assertEqual(len(events), 3)
        self.assertEqual(events[0]["changed"], [])
        self.assertEqual(events[1]["changed"], ["a"])
        self.assertEqual(events[2]["changed"], ["a"])
        self.assertEqual(result["details"]["changedTotal"], 2)

    def test_change_only_suppresses_unchanged_rows(self):
        session = FakeSession("running")
        session.reader = lambda address, width, count: {
            "values": [7],
            "transfers": count,
            "requestedWidth": width,
        }
        events = []
        runWatch(watchProfile(maxSamples=3, changeOnly=True), session=session, emit=events.append)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["seq"], 0)

    def test_single_item_failure_yields_partial(self):
        def classifier(address, size):
            if address == 0x24000000:
                return {"kind": "unknown", "region": None, "source": None}
            return {"kind": "ram", "region": "RAM", "source": "linkerScript"}

        profile = watchProfile(
            maxSamples=2,
            samples=[
                {"kind": "memory", "label": "bad", "address": "0x24000000", "width": 32, "count": 1},
                {"kind": "memory", "label": "good", "address": "0x24000010", "width": 32, "count": 1},
            ],
        )
        result, _ = runWatch(profile, image=FakeImage(classifier=classifier))
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["details"]["sampleErrors"], 2)
        self.assertTrue(any(error["details"]["label"] == "bad" for error in result["errors"]))

    def test_snapshot_restores_running_state(self):
        result, session = runWatch(watchProfile(maxSamples=2))
        targetState = result["context"]["targetState"]
        self.assertEqual(targetState["haltOwner"], "tool")
        self.assertTrue(targetState["restoreSucceeded"])
        self.assertEqual(targetState["final"]["state"], "running")

    def test_external_halted_target_is_left_halted(self):
        session = FakeSession("halted")
        result, session = runWatch(watchProfile(maxSamples=2, haltMode="hold"), session=session)
        self.assertEqual(result["context"]["targetState"]["haltOwner"], "external")
        self.assertEqual(result["context"]["targetState"]["final"]["state"], "halted")
        self.assertNotIn("resume", session.calls)

    def test_hold_mode_keeps_halted_during_sampling(self):
        result, session = runWatch(watchProfile(maxSamples=2, haltMode="hold"))
        self.assertEqual(result["details"]["haltMode"], "hold")
        self.assertEqual(session.calls.count("halt"), 1)
        self.assertEqual(session.calls.count("resume"), 1)

    def test_keyboard_interrupt_stops_and_restores(self):
        session = FakeSession("running")
        profile = watchProfile(maxSamples=0, durationMs=0, intervalMs=500)
        with mock.patch.object(memory_target.time, "sleep", side_effect=KeyboardInterrupt):
            result, session = runWatch(profile, session=session)
        self.assertEqual(result["details"]["stopReason"], "interrupted")
        self.assertEqual(result["details"]["samples"], 1)
        self.assertTrue(result["context"]["targetState"]["restoreSucceeded"])
        self.assertEqual(result["context"]["targetState"]["final"]["state"], "running")

    def test_watch_read_profile_copies_selector_fields(self):
        sample = {
            "kind": "variable",
            "label": "v",
            "name": "a.b",
            "allowMmio": True,
            "source": "x.c",
            "frame": 1,
        }
        profile = memory_target._watchReadProfile(sample)
        self.assertEqual(profile["action"], "read")
        self.assertEqual(profile["kind"], "variable")
        self.assertEqual(profile["name"], "a.b")
        self.assertTrue(profile["allowMmio"])
        self.assertEqual(profile["source"], "x.c")
        self.assertEqual(profile["frame"], 1)


class WatchEmitterTests(unittest.TestCase):
    def test_jsonl_emitter_writes_one_line_per_event(self):
        profile = {
            "action": "watch",
            "intervalMs": 50,
            "format": "jsonl",
            "samples": [{"kind": "memory", "label": "a"}],
        }
        emitter, close = memory.buildWatchEmitter(profile, CONFIG)
        event = {"type": "sample", "seq": 0, "tMs": 1.0, "values": {"a": 1}, "raw": {"a": "01"}, "changed": [], "errors": {}}
        with mock.patch("sys.stdout") as stdout:
            emitter(event)
            close()
        written = "".join(call.args[0] for call in stdout.write.call_args_list)
        self.assertEqual(len(written.strip().splitlines()), 1)
        self.assertIn('"seq": 0', written)

    def test_table_emitter_prints_header_once(self):
        profile = {"action": "watch", "intervalMs": 50, "samples": [{"kind": "memory", "label": "a"}]}
        emitter, close = memory.buildWatchEmitter(profile, CONFIG)
        event = {"type": "sample", "seq": 0, "tMs": 1.0, "values": {"a": 1}, "raw": {"a": "01"}, "changed": [], "errors": {}}
        with mock.patch("sys.stdout") as stdout:
            emitter(event)
            emitter({**event, "seq": 1})
            close()
        written = "".join(call.args[0] for call in stdout.write.call_args_list)
        self.assertEqual(written.count("seq"), 1)
        self.assertIn("0x00000001", written)


class RunningWatchTests(unittest.TestCase):
    """不 halt 持续读取：running 模式与修正后的 none 模式。"""

    def runWatch(self, profile, session=None, image=None, emit=None):
        session = session or InitHaltSession()
        request = {
            "action": "watch",
            "profileName": "running_watch_test",
            "profile": profile,
            "config": CONFIG,
            "image": image or FakeImage(),
            "emit": emit,
        }
        with mock.patch.object(memory_target, "_precheckPorts"), mock.patch.object(
            memory_target, "createSession", return_value=session
        ):
            result = memory_target.runWatch(request)
        return result, session

    def test_running_mode_never_halts_and_undoes_init_halt(self):
        result, session = self.runWatch(watchProfile(maxSamples=3, haltMode="running"))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(session.calls.count("halt"), 0)
        self.assertEqual(session.calls.count("resume"), 1)  # 仅撤销 init halt
        self.assertTrue(result["details"]["runningRead"])
        self.assertTrue(result["details"]["initHaltUndone"])
        state = result["context"]["targetState"]
        self.assertEqual(state["beforeSample"]["state"], "running")
        self.assertEqual(state["final"]["state"], "running")
        self.assertEqual(state["haltOwner"], "none")
        self.assertEqual(state["restoreRequested"], "running")
        self.assertTrue(state["restoreSucceeded"])

    def test_none_mode_also_undoes_init_halt(self):
        result, session = self.runWatch(watchProfile(maxSamples=2, haltMode="none"))
        self.assertEqual(session.calls.count("halt"), 0)
        self.assertEqual(session.calls.count("resume"), 1)
        self.assertTrue(result["details"]["runningRead"])

    def test_none_mode_keeps_external_halt(self):
        # 非 assumed 的 halted 属于外部调试器，none 不接管，如实披露不是运行中读取。
        session = FakeSession("halted")
        result, session = self.runWatch(watchProfile(maxSamples=2, haltMode="none"), session=session)
        self.assertEqual(session.calls.count("halt"), 0)
        self.assertEqual(session.calls.count("resume"), 0)
        self.assertFalse(result["details"]["runningRead"])
        self.assertEqual(result["context"]["targetState"]["final"]["state"], "halted")

    def test_running_mode_samples_change_without_halt(self):
        counter = {"n": 0}

        def reader(address, width, count):
            counter["n"] += 1
            return {"values": [counter["n"]] * count, "transfers": count, "requestedWidth": width}

        session = InitHaltSession()
        session.reader = reader
        events = []
        result, _ = self.runWatch(
            watchProfile(maxSamples=4, haltMode="running"), session=session, emit=events.append
        )
        self.assertEqual(len(events), 4)
        self.assertEqual([event["values"]["a"] for event in events], [1, 2, 3, 4])
        self.assertEqual(result["details"]["changedTotal"], 3)
        self.assertIn("未 halt", result["summary"])

    def test_running_read_failure_includes_hint(self):
        def reader(address, width, count):
            raise memory_target.TargetError("read_failed", "模拟运行中读 AXI SRAM 失败")

        session = InitHaltSession()
        session.reader = reader
        result, _ = self.runWatch(watchProfile(maxSamples=1, haltMode="running"), session=session)
        self.assertEqual(result["status"], "partial")
        self.assertTrue(
            any(error["details"].get("runningReadHint") for error in result["errors"]),
            result["errors"],
        )

    def test_running_mode_resume_failure_aborts(self):
        session = InitHaltSession()
        session.resume = lambda: session.calls.append("resume")  # 状态仍为 halted
        result, _ = self.runWatch(watchProfile(maxSamples=2, haltMode="running"), session=session)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["primaryError"]["code"], "running_read_resume_failed")
        self.assertEqual(result["details"]["samples"], 0)

    def test_per_sample_mode_still_halts(self):
        """回归：真正 running 的目标走默认 perSample 时仍逐轮 halt/resume。"""
        session = FakeSession("running")
        result, session = self.runWatch(watchProfile(maxSamples=2), session=session)
        self.assertEqual(session.calls.count("halt"), 2)
        self.assertEqual(session.calls.count("resume"), 2)
        self.assertFalse(result["details"]["runningRead"])


if __name__ == "__main__":
    unittest.main()
