import json
import socket
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock


TOOL_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = TOOL_ROOT.parents[1]
sys.path.insert(0, str(TOOL_ROOT))

import memory
import memory_target


def loadConfig() -> dict:
    raw = json.loads((TOOL_ROOT / "memory.json").read_text(encoding="utf-8"))
    return memory.validateConfig(raw, TOOL_ROOT / "memory.json")


CONFIG = loadConfig()


class FakeSession:
    backend = "fake"

    def __init__(self, initialState="running"):
        self.state = initialState
        self.calls = []
        self.reads = []
        self.closed = False
        self.reader = None
        self.failRestore = False

    def open(self, config, image=None):
        self.calls.append("open")

    def getState(self):
        return {"state": self.state, "raw": self.state}

    def initialState(self):
        return self.getState()

    def halt(self, timeoutMs=5000):
        self.calls.append("halt")
        self.state = "halted"

    def resume(self):
        self.calls.append("resume")
        if self.failRestore:
            raise memory_target.TargetError("resume_failed", "resume 失败")
        self.state = "running"

    def readMemory(self, address, widthBits, count):
        self.reads.append((address, widthBits, count))
        if self.reader is not None:
            return self.reader(address, widthBits, count)
        return {"values": [0] * count, "transfers": count, "requestedWidth": widthBits}

    def gdbEndpoint(self):
        return {"host": "127.0.0.1", "port": 3333}

    def attachEffects(self):
        return [{"effect": "fake"}]

    def close(self):
        self.closed = True
        self.calls.append("close")


class FakeImage:
    def __init__(self, resolveResult=None, classifier=None):
        self._resolveResult = resolveResult
        self._classifier = classifier or (lambda address, size: {"kind": "ram", "region": "RAM", "source": "linkerScript"})

    def resolve(self, name, source=None, frame=None, readPointer=None):
        if callable(self._resolveResult):
            return self._resolveResult(readPointer)
        if self._resolveResult is not None:
            return self._resolveResult
        return {
            "name": name,
            "status": "resolved",
            "dwarfAvailable": True,
            "errors": [],
            "candidates": [
                {
                    "address": "0x24000000",
                    "size": 4,
                    "typeName": "uint32_t",
                    "storage": "static",
                    "location": "static",
                }
            ],
        }

    def classify(self, address, size=1):
        return self._classifier(address, size)

    def identity(self):
        return {"elf": {"path": str(TOOL_ROOT / "fake.elf")}}

    def regionSummary(self):
        return {"regions": []}


class InitHaltSession(FakeSession):
    """模拟真实情形：OpenOCD init/examine 把原本 running 的目标 halt。

    ``initialState()`` 返回 ``running`` + ``assumed=True``，而 ``getState()``
    是 ``halted``。这是 ``tool/memory`` 连上板子后的实际状态，也是旧
    ``haltMode=none`` 读静止内核的根因。
    """

    def __init__(self):
        super().__init__("halted")
        self._initialState = {
            "state": "running",
            "raw": "running",
            "assumed": True,
            "reason": "openocd_init_halts_target",
        }

    def initialState(self):
        return dict(self._initialState)


def makeRequest(action, profileName, image=None, batch=None):
    profile = CONFIG["profiles"][profileName]
    return {
        "action": action,
        "profileName": profileName,
        "profile": profile,
        "config": CONFIG,
        "image": image or FakeImage(),
        "batch": batch,
    }


def runAction(request, session=None):
    session = session or FakeSession()
    with mock.patch.object(memory_target, "_precheckPorts"), mock.patch.object(
        memory_target, "createSession", return_value=session
    ):
        result = memory_target.runTargetAction(request)
    return result, session


class OpenOcdArgvTests(unittest.TestCase):
    def test_argv_uses_verified_connection_fields(self):
        session = memory_target.OpenOcdSession()
        argv = session._buildArgv(CONFIG)
        self.assertEqual(argv[0], CONFIG["backends"]["openocd"]["executable"])
        self.assertIn("interface/stlink.cfg", argv)
        self.assertIn("target/stm32h7x.cfg", argv)
        self.assertIn("adapter speed 1000", argv)
        self.assertIn("tcl port 6666", argv)
        self.assertIn("telnet port 4444", argv)
        self.assertIn("gdb port 3333", argv)
        self.assertIn("init", argv)
        self.assertNotIn("reset", argv)
        self.assertNotIn("reset init", argv)

    def test_uid_is_forwarded_as_adapter_serial(self):
        config = json.loads(json.dumps(CONFIG))
        config["probes"]["stlink"]["uid"] = "ABC123"
        argv = memory_target.OpenOcdSession()._buildArgv(config)
        self.assertIn("adapter serial ABC123", argv)


class OpenOcdTclTests(unittest.TestCase):
    def makeSession(self, responses):
        client, server = socket.socketpair()
        session = memory_target.OpenOcdSession()
        session.socket = client
        session.config = {"session": {"commandTimeoutMs": 1000}}

        def serve():
            for response in responses:
                server.recv(4096)
                server.sendall(response + memory_target.OPENOCD_TCL_END)
            server.close()

        threading.Thread(target=serve, daemon=True).start()
        self.addCleanup(client.close)
        return session

    def test_getState_maps_curstate(self):
        session = self.makeSession([b"halted"])
        self.assertEqual(session.getState()["state"], "halted")

    def test_unknown_state_is_reported(self):
        session = self.makeSession([b"weird"])
        self.assertEqual(session.getState()["state"], "unknown")

    def test_read_memory_parses_values(self):
        session = self.makeSession([b"1 2 3 4"])
        result = session.readMemory(0x24000000, 32, 4)
        self.assertEqual(result["values"], [1, 2, 3, 4])
        self.assertEqual(result["transfers"], 4)

    def test_read_memory_rejects_64_bit(self):
        session = self.makeSession([])
        with self.assertRaises(memory_target.TargetError) as ctx:
            session.readMemory(0x24000000, 64, 1)
        self.assertEqual(ctx.exception.code, "width_unsupported")

    def test_error_response_raises(self):
        session = self.makeSession([b"-error: target not halted"])
        with self.assertRaises(memory_target.TargetError) as ctx:
            session._tcl("curstate")
        self.assertEqual(ctx.exception.code, "openocd_command_failed")


class PortTests(unittest.TestCase):
    def test_port_in_use_detection(self):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        try:
            self.assertTrue(memory_target._portInUse("127.0.0.1", port))
        finally:
            listener.close()

    def test_precheck_raises_port_in_use(self):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        try:
            config = json.loads(json.dumps(CONFIG))
            config["backends"]["openocd"]["tclPort"] = port
            with self.assertRaises(memory_target.TargetError) as ctx:
                memory_target._precheckPorts(config)
            self.assertEqual(ctx.exception.code, "port_in_use")
        finally:
            listener.close()


class PyocdClientTests(unittest.TestCase):
    def test_missing_pyocd_reports_tool_unavailable(self):
        config = json.loads(json.dumps(CONFIG))
        config["connection"]["backend"] = "pyocd"
        session = memory_target.PyocdSession()
        with mock.patch.object(memory, "checkPyocdAvailability", return_value={"available": False, "error": "missing"}):
            with self.assertRaises(memory_target.TargetError) as ctx:
                session.open(config)
        self.assertEqual(ctx.exception.code, "tool_unavailable")

    def test_worker_dispatch_rejects_unknown_operation(self):
        import memory_pyocd

        class FakeWorker:
            pass

        with self.assertRaises(ValueError):
            memory_pyocd._dispatch(FakeWorker(), {"op": "bogus"})


class SnapshotStateTests(unittest.TestCase):
    def test_running_target_is_halted_then_resumed(self):
        session = FakeSession("running")
        result, _ = runAction(makeRequest("read", "scht16t_counter"), session)
        self.assertEqual(result["status"], "ok")
        self.assertIn("halt", session.calls)
        self.assertIn("resume", session.calls)
        state = result["context"]["targetState"]
        self.assertEqual(state["beforeAttach"]["state"], "running")
        self.assertEqual(state["haltOwner"], "tool")
        self.assertEqual(state["restoreRequested"], "running")
        self.assertTrue(state["restoreSucceeded"])
        self.assertEqual(state["final"]["state"], "running")

    def test_already_halted_target_stays_halted(self):
        session = FakeSession("halted")
        result, _ = runAction(makeRequest("read", "scht16t_counter"), session)
        self.assertEqual(result["status"], "ok")
        self.assertNotIn("halt", session.calls)
        self.assertNotIn("resume", session.calls)
        self.assertEqual(result["context"]["targetState"]["haltOwner"], "external")
        self.assertEqual(result["context"]["targetState"]["final"]["state"], "halted")

    def test_always_policy_keeps_target_halted(self):
        global CONFIG
        original = CONFIG["session"]["haltPolicy"]
        try:
            CONFIG = json.loads(json.dumps(CONFIG))
            CONFIG["session"]["haltPolicy"] = "always"
            session = FakeSession("running")
            result, _ = runAction(makeRequest("read", "scht16t_counter"), session)
            self.assertEqual(result["status"], "ok")
            self.assertEqual(result["context"]["targetState"]["final"]["state"], "halted")
            self.assertNotIn("resume", session.calls)
        finally:
            CONFIG = loadConfig()

    def test_unknown_initial_state_is_an_error(self):
        session = FakeSession("unknown")
        result, _ = runAction(makeRequest("read", "scht16t_counter"), session)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["primaryError"]["code"], "initial_state_unknown")

    def test_changed_state_before_restore_does_not_resume(self):
        session = FakeSession("running")

        def haltThenChange(timeoutMs=5000):
            session.state = "running"  # simulate an external stop/resume race
            session.calls.append("halt")

        session.halt = haltThenChange
        result, _ = runAction(makeRequest("read", "scht16t_counter"), session)
        self.assertNotIn("resume", session.calls)
        self.assertTrue(result["cleanupErrors"])
        self.assertEqual(result["status"], "error")

    def test_restore_failure_keeps_primary_read_error(self):
        session = FakeSession("running")
        session.failRestore = True
        result, _ = runAction(makeRequest("read", "scht16t_counter"), session)
        self.assertTrue(result["cleanupErrors"])
        self.assertEqual(result["context"]["targetState"]["restoreRequested"], "running")
        self.assertFalse(result["context"]["targetState"]["restoreSucceeded"])


class ReadPathTests(unittest.TestCase):
    def test_variable_read_uses_symbol_address(self):
        session = FakeSession("halted")
        session.reader = lambda address, width, count: {
            "values": [0x11223344] if width == 32 else [0x44] * count,
            "transfers": count,
            "requestedWidth": width,
        }
        result, _ = runAction(makeRequest("read", "scht16t_counter"), session)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["details"]["address"], "0x24000000")
        self.assertEqual(result["details"]["widthBits"], 8)
        self.assertEqual(result["details"]["typedValue"], [0x44, 0x44, 0x44, 0x44])

    def test_memory_read_respects_width_count(self):
        session = FakeSession("halted")
        session.reader = lambda address, width, count: {"values": [1] * count, "transfers": count, "requestedWidth": width}
        result, _ = runAction(makeRequest("read", "uart_dma_window"), session)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["details"]["widthBits"], 32)
        self.assertEqual(result["details"]["count"], 8)
        self.assertEqual(result["details"]["bytes"], 32)

    def test_mmio_requires_explicit_permission(self):
        image = FakeImage(classifier=lambda address, size: {"kind": "mmio", "region": "cortexM_scs"})
        session = FakeSession("halted")
        result, _ = runAction(makeRequest("read", "uart_dma_window", image=image), session)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["primaryError"]["code"], "mmio_not_allowed")
        self.assertEqual(session.reads, [])

    def test_mmio_with_permission_is_marked_best_effort(self):
        image = FakeImage(classifier=lambda address, size: {"kind": "mmio", "region": "cortexM_scs"})
        session = FakeSession("halted")
        session.reader = lambda address, width, count: {"values": [0x410FC271], "transfers": 1, "requestedWidth": width}
        result, _ = runAction(makeRequest("read", "cpuid", image=image), session)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["details"]["busSemantics"], "best_effort")
        self.assertEqual(result["details"]["physicalBusWidthEvidence"], "unverified")

    def test_unknown_region_is_rejected_before_read(self):
        image = FakeImage(classifier=lambda address, size: {"kind": "unknown", "region": None})
        session = FakeSession("halted")
        result, _ = runAction(makeRequest("read", "uart_dma_window", image=image), session)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["primaryError"]["code"], "region_unknown")
        self.assertEqual(session.reads, [])

    def test_misaligned_read_is_rejected(self):
        global CONFIG
        config = json.loads(json.dumps(CONFIG))
        config["profiles"]["misaligned"] = {"action": "read", "kind": "memory", "address": "0x24000001", "width": 32, "count": 1}
        try:
            CONFIG = config
            session = FakeSession("halted")
            result, _ = runAction(makeRequest("read", "misaligned"), session)
            self.assertEqual(result["status"], "error")
            self.assertEqual(result["primaryError"]["code"], "misaligned_read")
            self.assertEqual(session.reads, [])
        finally:
            CONFIG = loadConfig()

    def test_64_bit_read_is_two_32_bit_transfers(self):
        global CONFIG
        config = json.loads(json.dumps(CONFIG))
        config["profiles"]["wide"] = {"action": "read", "kind": "memory", "address": "0x24000000", "width": 64, "count": 1}
        try:
            CONFIG = config
            session = FakeSession("halted")
            session.reader = lambda address, width, count: {
                "values": [0x55667788 if address % 8 == 0 else 0x11223344],
                "transfers": 1,
                "requestedWidth": width,
            }
            result, _ = runAction(makeRequest("read", "wide"), session)
            self.assertEqual(result["status"], "ok")
            self.assertTrue(result["details"]["nonAtomic"])
            self.assertEqual(len(session.reads), 2)
            self.assertEqual(result["details"]["values"][0], 0x1122334455667788)
        finally:
            CONFIG = loadConfig()

    def test_ambiguous_variable_is_an_error(self):
        image = FakeImage(
            resolveResult={
                "name": "x",
                "status": "ambiguous_symbol",
                "candidates": [],
                "dwarfAvailable": True,
                "errors": [],
            }
        )
        session = FakeSession("halted")
        result, _ = runAction(makeRequest("read", "scht16t_counter", image=image), session)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["primaryError"]["code"], "ambiguous_symbol")


class PointerChainTests(unittest.TestCase):
    def test_pointer_is_dereferenced_and_classified(self):
        calls = []

        def resolve(resolvePointer):
            self.assertIsNotNone(resolvePointer)
            value = resolvePointer(0x24000000, 4, 0)
            calls.append(value)
            return {
                "name": "p->field",
                "status": "resolved",
                "dwarfAvailable": True,
                "errors": [],
                "candidates": [{"address": hex(value), "size": 4, "typeName": "uint32_t", "storage": "static", "location": "static"}],
            }

        image = FakeImage(resolveResult=resolve)
        session = FakeSession("halted")
        session.reader = lambda address, width, count: {
            "values": [0x24001000] if (address == 0x24000000 and width == 32) else [0] * count,
            "transfers": 1,
            "requestedWidth": width,
        }
        result, _ = runAction(makeRequest("read", "scht16t_counter", image=image), session)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(calls, [0x24001000])

    def test_pointer_to_mmio_without_permission_is_rejected(self):
        def resolve(resolvePointer):
            resolvePointer(0x24000000, 4, 0)
            raise AssertionError("should not reach")

        image = FakeImage(
            resolveResult=resolve,
            classifier=lambda address, size: {"kind": "mmio" if address >= 0xE0000000 else "ram", "region": "scs"},
        )
        session = FakeSession("halted")
        session.reader = lambda address, width, count: {"values": [0xE000ED00], "transfers": 1, "requestedWidth": width}
        result, _ = runAction(makeRequest("read", "scht16t_counter", image=image), session)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["primaryError"]["code"], "mmio_not_allowed")

    def test_pointer_storage_in_unknown_region_is_rejected_before_read(self):
        def resolve(resolvePointer):
            resolvePointer(0x90000000, 4, 0)
            raise AssertionError("should not reach")

        image = FakeImage(
            resolveResult=resolve,
            classifier=lambda address, size: {"kind": "unknown", "region": None},
        )
        session = FakeSession("halted")
        result, _ = runAction(makeRequest("read", "scht16t_counter", image=image), session)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["primaryError"]["code"], "region_unknown")
        self.assertEqual(session.reads, [])


class CpuRegisterTests(unittest.TestCase):
    def test_cpu_regs_delegates_to_gdb(self):
        fakeGdb = mock.Mock()
        fakeGdb.cpuRegisters.return_value = {"status": "ok", "registers": [{"name": "pc", "number": 15, "value": "0x8000000"}]}
        session = FakeSession("halted")
        with mock.patch.object(memory_target, "_openGdb", return_value=fakeGdb), mock.patch.object(
            memory_target, "_detachGdb", return_value=[]
        ):
            result, _ = runAction(makeRequest("cpu-regs", "core_registers"), session)
        self.assertEqual(result["status"], "ok")
        self.assertIn("cpuRegisters", result["details"])

    def test_target_info_reports_state_and_effects(self):
        session = FakeSession("halted")
        result, _ = runAction(makeRequest("target-info", "target_status"), session)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["details"]["state"]["state"], "halted")
        self.assertEqual(result["context"]["attachEffects"], [{"effect": "fake"}])


class BatchTests(unittest.TestCase):
    def test_batch_runs_in_one_session_and_keeps_order(self):
        session = FakeSession("halted")
        session.reader = lambda address, width, count: {"values": [1] * count, "transfers": count, "requestedWidth": width}
        batch = memory.expandBatch(CONFIG, "daily_diagnostics")
        # core_registers needs GDB; stub it for this test
        fakeGdb = mock.Mock()
        fakeGdb.cpuRegisters.return_value = {"status": "ok", "registers": []}
        with mock.patch.object(memory_target, "_openGdb", return_value=fakeGdb), mock.patch.object(
            memory_target, "_detachGdb", return_value=[]
        ):
            result, _ = runAction(makeRequest("batch", "daily_diagnostics", batch=batch), session)
        self.assertEqual(result["status"], "ok")
        self.assertEqual([item["name"] for item in result["details"]["requests"]], ["scht16t_counter", "uart_dma_window", "core_registers"])
        self.assertEqual(session.calls.count("open"), 1)
        self.assertEqual(session.calls.count("close"), 1)

    def test_batch_partial_failure_marks_partial_and_keeps_other_results(self):
        session = FakeSession("halted")

        def reader(address, width, count):
            if address == 0x300224C0:
                raise memory_target.TargetError("read_failed", "模拟读取失败")
            return {"values": [1] * count, "transfers": count, "requestedWidth": width}

        session.reader = reader
        batch = [{"name": "scht16t_counter", "profile": CONFIG["profiles"]["scht16t_counter"]}, {"name": "uart_dma_window", "profile": CONFIG["profiles"]["uart_dma_window"]}]
        result, _ = runAction(makeRequest("batch", "daily_diagnostics", batch=batch), session)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["details"]["requests"][0]["status"], "ok")
        self.assertEqual(result["details"]["requests"][1]["status"], "error")
        self.assertTrue(result["cleanupErrors"] == [])
        self.assertIn("close", session.calls)


class EffectsTests(unittest.TestCase):
    def test_openocd_effects_are_disclosed(self):
        session = memory_target.OpenOcdSession()
        config = json.loads(json.dumps(CONFIG))
        session.config = config
        # Build effects without starting a process.
        session._effects = [
            {"effect": "openocd-init", "detail": "x"},
            {"effect": "gdb-server", "detail": "x"},
        ]
        self.assertTrue(session.attachEffects())

    def test_readable_regions_include_firmware_and_custom(self):
        image = FakeImage()
        image.regionSummary = lambda: {
            "regions": [
                {"name": "RAM", "origin": 0x24000000, "length": 0x80000, "kind": "ram"},
                {"name": "FLASH", "origin": 0x08000000, "length": 0x200000, "kind": "flash"},
            ]
        }
        config = json.loads(json.dumps(CONFIG))
        config["memoryRegions"] = [{"name": "ext", "start": 0xC0000000, "size": 0x1000, "kind": "ram"}]
        regions = memory_target._readableRegions(config, image)
        self.assertEqual(len(regions), 3)
        self.assertTrue(all(region["kind"] in ("ram", "flash") for region in regions))


class RunningConfigTests(unittest.TestCase):
    """readMode / haltMode=running 的配置校验。"""

    def validate(self, mutate=None) -> dict:
        raw = json.loads((TOOL_ROOT / "memory.json").read_text(encoding="utf-8"))
        if mutate is not None:
            mutate(raw)
        return memory.validateConfig(raw, TOOL_ROOT / "memory.json")

    def test_default_read_mode_is_halt(self):
        self.assertEqual(self.validate()["session"]["readMode"], "halt")

    def test_session_read_mode_running_is_accepted(self):
        config = self.validate(lambda raw: raw["session"].update({"readMode": "running"}))
        self.assertEqual(config["session"]["readMode"], "running")

    def test_unknown_read_mode_is_rejected(self):
        with self.assertRaises(memory.ConfigError) as ctx:
            self.validate(lambda raw: raw["session"].update({"readMode": "sometimes"}))
        self.assertEqual(ctx.exception.code, "config_enum")

    def test_running_halt_mode_is_accepted(self):
        config = self.validate(lambda raw: raw["profiles"]["runtime_watch"].update({"haltMode": "running"}))
        self.assertEqual(config["profiles"]["runtime_watch"]["haltMode"], "running")

    def test_profile_read_mode_override_is_accepted(self):
        config = self.validate(lambda raw: raw["profiles"]["scht16t_counter"].update({"readMode": "running"}))
        self.assertEqual(config["profiles"]["scht16t_counter"]["readMode"], "running")

    def test_unknown_profile_read_mode_is_rejected(self):
        with self.assertRaises(memory.ConfigError):
            self.validate(lambda raw: raw["profiles"]["scht16t_counter"].update({"readMode": "none"}))

    def test_running_with_always_halt_policy_is_rejected(self):
        def mutate(raw):
            raw["session"]["haltPolicy"] = "always"
            raw["session"]["readMode"] = "running"

        with self.assertRaises(memory.ConfigError) as ctx:
            self.validate(mutate)
        self.assertEqual(ctx.exception.code, "config_contract")

    def test_watch_running_with_always_halt_policy_is_rejected(self):
        def mutate(raw):
            raw["session"]["haltPolicy"] = "always"
            raw["profiles"]["runtime_watch"]["haltMode"] = "running"

        with self.assertRaises(memory.ConfigError):
            self.validate(mutate)

    def test_default_config_ships_running_examples(self):
        config = self.validate()
        self.assertEqual(config["profiles"]["runtime_stream_watch"]["haltMode"], "running")
        self.assertEqual(config["profiles"]["dtcm_word"]["readMode"], "running")


class RunningReadTests(unittest.TestCase):
    """read / batch / cpu-regs / target-info 的不 halt 读取分支。"""

    def runningConfig(self) -> dict:
        config = json.loads(json.dumps(CONFIG))
        config["session"]["readMode"] = "running"
        return config

    def makeRequest(self, action, profileName, config=None, image=None, batch=None) -> dict:
        config = config or CONFIG
        return {
            "action": action,
            "profileName": profileName,
            "profile": config["profiles"][profileName],
            "config": config,
            "image": image or FakeImage(),
            "batch": batch,
        }

    def runAction(self, request, session=None):
        session = session or InitHaltSession()
        with mock.patch.object(memory_target, "_precheckPorts"), mock.patch.object(
            memory_target, "createSession", return_value=session
        ):
            result = memory_target.runTargetAction(request)
        return result, session

    def test_running_read_does_not_halt(self):
        result, session = self.runAction(self.makeRequest("read", "scht16t_counter", self.runningConfig()))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(session.calls.count("halt"), 0)
        self.assertEqual(session.calls.count("resume"), 1)  # 仅撤销 init halt
        state = result["context"]["targetState"]
        self.assertEqual(state["beforeRead"]["state"], "running")
        self.assertEqual(state["haltOwner"], "none")
        self.assertEqual(state["final"]["state"], "running")
        self.assertEqual(state["restoreRequested"], "running")
        self.assertTrue(state["restoreSucceeded"])
        self.assertTrue(state["initHaltUndone"])

    def test_running_read_payload_discloses_running(self):
        result, _ = self.runAction(self.makeRequest("read", "scht16t_counter", self.runningConfig()))
        details = result["details"]
        self.assertEqual(details["readMode"], "running")
        self.assertTrue(details["runningRead"])
        self.assertEqual(details["consistency"], "core_running_non_atomic")
        self.assertEqual(details["tearingRisk"], "concurrent_writer")
        self.assertEqual(details["targetStateAtRead"], "running")

    def test_profile_read_mode_overrides_session(self):
        config = json.loads(json.dumps(CONFIG))  # session.readMode 仍是 halt
        config["profiles"]["scht16t_counter"]["readMode"] = "running"
        result, session = self.runAction(self.makeRequest("read", "scht16t_counter", config))
        self.assertEqual(session.calls.count("halt"), 0)
        self.assertEqual(result["details"]["readMode"], "running")
        self.assertEqual(result["context"]["readMode"], "running")

    def test_halt_mode_still_halts(self):
        # 用真正 running 的目标：默认 readMode=halt 仍会 halt -> 读 -> resume。
        session = FakeSession("running")
        result, session = self.runAction(self.makeRequest("read", "scht16t_counter"), session)
        self.assertIn("halt", session.calls)
        self.assertIn("resume", session.calls)
        self.assertEqual(result["details"]["consistency"], "core_halted_non_atomic")

    def test_running_cpu_regs_is_rejected(self):
        result, session = self.runAction(self.makeRequest("cpu-regs", "core_registers", self.runningConfig()))
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["primaryError"]["code"], "cpu_regs_requires_halt")
        self.assertEqual(session.calls.count("halt"), 0)

    def test_running_batch_marks_cpu_regs_partial(self):
        config = self.runningConfig()
        batch = memory.expandBatch(config, "daily_diagnostics")
        result, session = self.runAction(
            self.makeRequest("batch", "daily_diagnostics", config, batch=batch)
        )
        self.assertEqual(result["status"], "partial")
        items = {item["name"]: item for item in result["details"]["requests"]}
        self.assertEqual(items["core_registers"]["status"], "error")
        self.assertEqual(items["core_registers"]["error"]["code"], "cpu_regs_requires_halt")
        self.assertEqual(items["scht16t_counter"]["status"], "ok")
        self.assertEqual(session.calls.count("halt"), 0)

    def test_running_read_failure_includes_hint(self):
        session = InitHaltSession()

        def reader(address, width, count):
            raise memory_target.TargetError("read_failed", "模拟运行中读 AXI SRAM 失败")

        session.reader = reader
        result, _ = self.runAction(
            self.makeRequest("read", "uart_dma_window", self.runningConfig()), session
        )
        self.assertEqual(result["status"], "error")
        self.assertIn("runningReadHint", result["primaryError"]["details"])

    def test_running_resume_failure_aborts_read(self):
        session = InitHaltSession()
        session.resume = lambda: session.calls.append("resume")  # 状态仍为 halted
        result, session = self.runAction(
            self.makeRequest("read", "scht16t_counter", self.runningConfig()), session
        )
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["primaryError"]["code"], "running_read_resume_failed")
        self.assertEqual(session.reads, [])

    def test_target_info_in_running_mode_reports_running(self):
        result, session = self.runAction(
            self.makeRequest("target-info", "target_status", self.runningConfig())
        )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["details"]["currentState"]["state"], "running")
        self.assertEqual(result["details"]["readMode"], "running")
        self.assertEqual(session.calls.count("halt"), 0)


if __name__ == "__main__":
    unittest.main()
