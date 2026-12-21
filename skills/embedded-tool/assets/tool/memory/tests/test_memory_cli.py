import copy
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock


TOOL_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = TOOL_ROOT.parents[1]
sys.path.insert(0, str(TOOL_ROOT))

import memory


def baseConfig() -> dict:
    """Return memory.json with absolute paths so tests are cwd-independent."""
    data = json.loads((TOOL_ROOT / "memory.json").read_text(encoding="utf-8"))
    data["projectRoot"] = str(PROJECT_ROOT)
    for mode in data["firmware"]["modes"].values():
        mode["elf"] = str(PROJECT_ROOT / mode["elf"])
        if mode.get("map"):
            mode["map"] = str(PROJECT_ROOT / mode["map"])
    data["firmware"]["linkerScript"] = str(PROJECT_ROOT / data["firmware"]["linkerScript"])
    return data


def validate(data: dict) -> dict:
    return memory.validateConfig(data, TOOL_ROOT / "memory.json")


class FakeImage:
    def identity(self):
        return {"elf": {"path": "fake"}}

    def imageSummary(self):
        return {"entryPoint": "0x0", "totals": {}}


FAKE_TARGET = mock.Mock()


def fakeTargetAction(request):
    result = memory.makeResult(request["action"], "fake target")
    result["context"] = memory.buildContext(request["config"], request["profileName"], request["profile"])
    result["details"] = {"requests": [item["name"] for item in (request.get("batch") or [])]}
    return result


FAKE_TARGET.runTargetAction.side_effect = fakeTargetAction


class ConfigLoadingTests(unittest.TestCase):
    def writeRaw(self, directory: Path, text: str) -> Path:
        path = directory / "memory.json"
        path.write_text(text, encoding="utf-8")
        return path

    def test_duplicate_keys_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.writeRaw(Path(tmp), '{"schemaVersion": 1, "schemaVersion": 1}')
            with self.assertRaises(memory.ConfigError) as ctx:
                memory.loadConfigFile(path)
            self.assertEqual(ctx.exception.code, "config_duplicate_key")

    def test_invalid_json_reports_line_and_column(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.writeRaw(Path(tmp), '{"schemaVersion": 1,}')
            with self.assertRaises(memory.ConfigError) as ctx:
                memory.loadConfigFile(path)
            self.assertEqual(ctx.exception.code, "config_invalid_json")
            self.assertIn("line", ctx.exception.details)

    def test_missing_config_reports_unreadable(self):
        with self.assertRaises(memory.ConfigError) as ctx:
            memory.loadConfigFile(TOOL_ROOT / "does-not-exist.json")
        self.assertEqual(ctx.exception.code, "config_unreadable")

    def test_unknown_field_reports_full_path(self):
        data = baseConfig()
        data["firmware"]["bogus"] = 1
        with self.assertRaises(memory.ConfigError) as ctx:
            validate(data)
        self.assertEqual(ctx.exception.code, "config_unknown_field")
        self.assertEqual(ctx.exception.details["path"], "firmware.bogus")

    def test_schema_version_is_enforced(self):
        data = baseConfig()
        data["schemaVersion"] = 2
        with self.assertRaises(memory.ConfigError) as ctx:
            validate(data)
        self.assertEqual(ctx.exception.code, "config_schema_version")


class ProfileValidationTests(unittest.TestCase):
    def test_default_profiles_match_commands(self):
        config = validate(baseConfig())
        for command in memory.COMMANDS:
            name, profile = memory.selectProfile(config, command, None)
            self.assertEqual(profile["action"], command, command)
            self.assertEqual(name, config["defaults"]["profiles"][command])

    def test_explicit_profile_overrides_default(self):
        config = validate(baseConfig())
        name, profile = memory.selectProfile(config, "read", "cpuid")
        self.assertEqual(name, "cpuid")
        self.assertEqual(profile["kind"], "memory")

    def test_missing_default_profile_is_an_error(self):
        data = baseConfig()
        del data["defaults"]["profiles"]["read"]
        config = validate(data)
        with self.assertRaises(memory.ConfigError) as ctx:
            memory.selectProfile(config, "read", None)
        self.assertEqual(ctx.exception.code, "profile_missing_default")

    def test_profile_action_mismatch(self):
        config = validate(baseConfig())
        with self.assertRaises(memory.ConfigError) as ctx:
            memory.selectProfile(config, "read", "image_summary")
        self.assertEqual(ctx.exception.code, "profile_action_mismatch")

    def test_unknown_profile(self):
        config = validate(baseConfig())
        with self.assertRaises(memory.ConfigError) as ctx:
            memory.selectProfile(config, "read", "nope")
        self.assertEqual(ctx.exception.code, "profile_unknown")

    def test_variable_selector_conflict(self):
        data = baseConfig()
        data["profiles"]["scht16t_counter"]["address"] = "0x24000000"
        with self.assertRaises(memory.ConfigError) as ctx:
            validate(data)
        self.assertEqual(ctx.exception.code, "config_selector_conflict")

    def test_memory_selector_rejects_name(self):
        data = baseConfig()
        data["profiles"]["uart_dma_window"]["name"] = "uartDmaBuf"
        with self.assertRaises(memory.ConfigError) as ctx:
            validate(data)
        self.assertEqual(ctx.exception.code, "config_selector_conflict")

    def test_width_and_count_must_pair(self):
        data = baseConfig()
        del data["profiles"]["uart_dma_window"]["count"]
        with self.assertRaises(memory.ConfigError) as ctx:
            validate(data)
        self.assertEqual(ctx.exception.code, "config_type")

    def test_invalid_variable_ast_is_rejected(self):
        data = baseConfig()
        data["profiles"]["scht16t_counter"]["name"] = "scht16t.counter+1"
        with self.assertRaises(memory.ConfigError) as ctx:
            validate(data)
        self.assertEqual(ctx.exception.code, "invalid_path")

    def test_negative_array_index_is_rejected(self):
        data = baseConfig()
        data["profiles"]["uart_diag_location"]["name"] = "comRxDiag[-1]"
        with self.assertRaises(memory.ConfigError) as ctx:
            validate(data)
        self.assertEqual(ctx.exception.code, "invalid_path")

    def test_read_limit_is_enforced(self):
        data = baseConfig()
        data["session"]["maxReadBytes"] = 16
        with self.assertRaises(memory.ConfigError) as ctx:
            validate(data)
        self.assertEqual(ctx.exception.code, "config_read_limit")

    def test_batch_allow_mmio_is_not_a_field(self):
        data = baseConfig()
        data["profiles"]["daily_diagnostics"]["allowMmio"] = True
        with self.assertRaises(memory.ConfigError) as ctx:
            validate(data)
        self.assertEqual(ctx.exception.code, "config_unknown_field")

    def test_symbols_pattern_must_compile(self):
        data = baseConfig()
        data["profiles"]["uart_symbols"]["pattern"] = "("
        with self.assertRaises(memory.ConfigError) as ctx:
            validate(data)
        self.assertEqual(ctx.exception.code, "config_pattern")


class BatchValidationTests(unittest.TestCase):
    def test_batch_expands_in_user_order_with_duplicates(self):
        data = baseConfig()
        data["profiles"]["daily_diagnostics"]["requests"] = [
            "core_registers",
            "scht16t_counter",
            "core_registers",
        ]
        config = validate(data)
        expanded = memory.expandBatch(config, "daily_diagnostics")
        self.assertEqual([item["name"] for item in expanded], ["core_registers", "scht16t_counter", "core_registers"])

    def test_batch_missing_reference(self):
        data = baseConfig()
        data["profiles"]["daily_diagnostics"]["requests"] = ["missing_profile"]
        with self.assertRaises(memory.ConfigError) as ctx:
            validate(data)
        self.assertEqual(ctx.exception.code, "config_reference_missing")

    def test_batch_cannot_nest(self):
        data = baseConfig()
        data["profiles"]["nested_batch"] = {"action": "batch", "requests": ["core_registers"]}
        data["profiles"]["daily_diagnostics"]["requests"] = ["nested_batch"]
        with self.assertRaises(memory.ConfigError) as ctx:
            validate(data)
        self.assertEqual(ctx.exception.code, "config_batch_nested")

    def test_batch_rejects_non_read_action(self):
        data = baseConfig()
        data["profiles"]["daily_diagnostics"]["requests"] = ["image_summary"]
        with self.assertRaises(memory.ConfigError) as ctx:
            validate(data)
        self.assertEqual(ctx.exception.code, "config_batch_action")

    def test_batch_limit_counts_duplicates(self):
        data = baseConfig()
        data["session"]["maxBatchRequests"] = 2
        data["profiles"]["daily_diagnostics"]["requests"] = [
            "scht16t_counter",
            "scht16t_counter",
            "scht16t_counter",
        ]
        with self.assertRaises(memory.ConfigError) as ctx:
            validate(data)
        self.assertEqual(ctx.exception.code, "config_batch_limit")

    def test_empty_batch_requests(self):
        data = baseConfig()
        data["profiles"]["daily_diagnostics"]["requests"] = []
        with self.assertRaises(memory.ConfigError) as ctx:
            validate(data)
        self.assertEqual(ctx.exception.code, "config_range")


class ConnectionValidationTests(unittest.TestCase):
    def test_openocd_speed_must_be_divisible_by_1000(self):
        data = baseConfig()
        data["probes"]["stlink"]["speedHz"] = 1000500
        with self.assertRaises(memory.ConfigError) as ctx:
            validate(data)
        self.assertEqual(ctx.exception.code, "config_speed_not_divisible")

    def test_pyocd_accepts_non_divisible_speed(self):
        data = baseConfig()
        data["connection"]["backend"] = "pyocd"
        data["probes"]["stlink"]["speedHz"] = 1000500
        config = validate(data)
        self.assertEqual(config["probes"]["stlink"]["speedHz"], 1000500)

    def test_transport_is_swd_only(self):
        data = baseConfig()
        data["probes"]["stlink"]["transport"] = "jtag"
        with self.assertRaises(memory.ConfigError) as ctx:
            validate(data)
        self.assertEqual(ctx.exception.code, "config_enum")

    def test_pyocd_contract_values(self):
        data = baseConfig()
        data["backends"]["pyocd"]["resumeOnDisconnect"] = True
        with self.assertRaises(memory.ConfigError) as ctx:
            validate(data)
        self.assertEqual(ctx.exception.code, "config_contract")

    def test_pyocd_cache_must_be_disabled(self):
        data = baseConfig()
        data["connection"]["backend"] = "pyocd"
        data["backends"]["pyocd"]["memoryCache"] = True
        with self.assertRaises(memory.ConfigError) as ctx:
            validate(data)
        self.assertEqual(ctx.exception.code, "config_contract")

    def test_missing_probe_record(self):
        data = baseConfig()
        del data["probes"]["cmsis-dap"]
        with self.assertRaises(memory.ConfigError) as ctx:
            validate(data)
        self.assertEqual(ctx.exception.code, "config_reference_missing")

    def test_missing_backend_record(self):
        data = baseConfig()
        del data["backends"]["openocd"]
        with self.assertRaises(memory.ConfigError) as ctx:
            validate(data)
        self.assertEqual(ctx.exception.code, "config_reference_missing")

    def test_port_conflict(self):
        data = baseConfig()
        data["backends"]["openocd"]["tclPort"] = data["gdb"]["port"]
        with self.assertRaises(memory.ConfigError) as ctx:
            validate(data)
        self.assertEqual(ctx.exception.code, "config_port_conflict")

    def test_python_executable_defaults_to_sys_executable(self):
        data = baseConfig()
        config = validate(data)
        self.assertEqual(memory.resolvePythonExecutable(config), sys.executable)

    def test_python_executable_with_separator_is_project_relative(self):
        data = baseConfig()
        data["backends"]["pyocd"]["pythonExecutable"] = "tools/python/python.exe"
        config = validate(data)
        self.assertEqual(
            memory.resolvePythonExecutable(config),
            str((PROJECT_ROOT / "tools/python/python.exe").resolve()),
        )


class MemoryRegionTests(unittest.TestCase):
    def test_valid_custom_region(self):
        data = baseConfig()
        data["memoryRegions"] = [{"name": "extSdram", "start": "0xC0000000", "size": 8388608, "kind": "ram"}]
        config = validate(data)
        self.assertEqual(config["memoryRegions"][0]["start"], 0xC0000000)

    def test_custom_region_cannot_redeclare_peripherals(self):
        data = baseConfig()
        data["memoryRegions"] = [{"name": "bad", "start": "0x40000000", "size": 4096, "kind": "ram"}]
        with self.assertRaises(memory.ConfigError) as ctx:
            validate(data)
        self.assertEqual(ctx.exception.code, "region_mmio_redeclared")

    def test_custom_mmio_region_is_allowed(self):
        data = baseConfig()
        data["memoryRegions"] = [{"name": "extMmio", "start": "0xA0000000", "size": 4096, "kind": "mmio"}]
        config = validate(data)
        self.assertEqual(config["memoryRegions"][0]["kind"], "mmio")

    def test_duplicate_region_name(self):
        data = baseConfig()
        data["memoryRegions"] = [
            {"name": "same", "start": "0xC0000000", "size": 4096, "kind": "ram"},
            {"name": "same", "start": "0xD0000000", "size": 4096, "kind": "ram"},
        ]
        with self.assertRaises(memory.ConfigError) as ctx:
            validate(data)
        self.assertEqual(ctx.exception.code, "region_duplicate_name")

    def test_region_overflow(self):
        data = baseConfig()
        data["memoryRegions"] = [{"name": "big", "start": "0xFFFFF000", "size": 0x2000, "kind": "ram"}]
        with self.assertRaises(memory.ConfigError) as ctx:
            validate(data)
        self.assertEqual(ctx.exception.code, "region_overflow")

    def test_region_overlap(self):
        data = baseConfig()
        data["memoryRegions"] = [
            {"name": "a", "start": "0xC0000000", "size": 0x1000, "kind": "ram"},
            {"name": "b", "start": "0xC0000800", "size": 0x1000, "kind": "ram"},
        ]
        with self.assertRaises(memory.ConfigError) as ctx:
            validate(data)
        self.assertEqual(ctx.exception.code, "region_overlap")

    def test_region_size_must_be_positive(self):
        data = baseConfig()
        data["memoryRegions"] = [{"name": "zero", "start": "0xC0000000", "size": 0, "kind": "ram"}]
        with self.assertRaises(memory.ConfigError) as ctx:
            validate(data)
        self.assertEqual(ctx.exception.code, "config_range")


class DispatchTests(unittest.TestCase):
    def runMain(self, argv, fakeImage=True):
        buffer = io.StringIO()
        patches = []
        if fakeImage:
            patches.append(mock.patch.object(memory, "buildImage", return_value=FakeImage()))
        patches.append(mock.patch.dict(sys.modules, {"memory_target": FAKE_TARGET}))
        FAKE_TARGET.runTargetAction.reset_mock(side_effect=False)
        for patch in patches:
            patch.start()
        try:
            with redirect_stdout(buffer):
                code = memory.main(argv)
        finally:
            for patch in reversed(patches):
                patch.stop()
        return code, json.loads(buffer.getvalue()), buffer.getvalue()

    def test_offline_commands_do_not_load_target(self):
        with mock.patch.object(memory, "buildImage", return_value=FakeImage()):
            result = memory.dispatch("image", "image_summary", {"action": "image"}, validate(baseConfig()))
        self.assertEqual(result["status"], "ok")

    def test_target_command_returns_full_request(self):
        code, payload, _ = self.runMain(["read"])
        self.assertEqual(code, 0)
        self.assertEqual(payload["action"], "read")
        request = FAKE_TARGET.runTargetAction.call_args[0][0]
        self.assertEqual(request["profileName"], "scht16t_counter")
        self.assertEqual(request["profile"]["name"], "scht16t.counter")
        self.assertIsNone(request["batch"])

    def test_batch_request_carries_expanded_profiles(self):
        code, payload, _ = self.runMain(["batch"])
        self.assertEqual(code, 0)
        self.assertEqual(payload["details"]["requests"], ["scht16t_counter", "uart_dma_window", "core_registers"])
        request = FAKE_TARGET.runTargetAction.call_args[0][0]
        self.assertEqual([item["name"] for item in request["batch"]], ["scht16t_counter", "uart_dma_window", "core_registers"])

    def test_json_is_the_only_stdout_output(self):
        code, payload, raw = self.runMain(["read"])
        self.assertEqual(code, 0)
        self.assertTrue(raw.lstrip().startswith("{"))
        self.assertEqual(payload["schemaVersion"], 1)

    def test_config_error_exits_2_with_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            configPath = Path(tmp) / "bad.json"
            data = baseConfig()
            data["bogus"] = True
            configPath.write_text(json.dumps(data), encoding="utf-8")
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                code = memory.main(["image", "--config", str(configPath)])
            payload = json.loads(buffer.getvalue())
        self.assertEqual(code, 2)
        self.assertEqual(payload["status"], "error")
        self.assertEqual(payload["primaryError"]["code"], "config_unknown_field")

    def test_missing_image_exits_3(self):
        with tempfile.TemporaryDirectory() as tmp:
            configPath = Path(tmp) / "missing.json"
            data = baseConfig()
            data["firmware"]["modes"]["Debug"]["elf"] = str(Path(tmp) / "nope.elf")
            configPath.write_text(json.dumps(data), encoding="utf-8")
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                code = memory.main(["image", "--config", str(configPath)])
            payload = json.loads(buffer.getvalue())
        self.assertEqual(code, 3)
        self.assertEqual(payload["status"], "error")

    def test_default_config_is_cwd_independent(self):
        oldCwd = os.getcwd()
        results = []
        try:
            for directory in [str(TOOL_ROOT), str(PROJECT_ROOT)]:
                os.chdir(directory)
                code, payload, _ = self.runMain(["read"])
                results.append((code, payload["context"]["configPath"], payload["context"]["profile"]))
        finally:
            os.chdir(oldCwd)
        self.assertEqual(results[0][0], 0)
        self.assertEqual(results[0][1], str(memory.DEFAULT_CONFIG_PATH))
        self.assertEqual(results[0], results[1])

    def test_absolute_config_overrides_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            configPath = Path(tmp) / "alt.json"
            data = baseConfig()
            data["profiles"]["scht16t_counter"]["name"] = "comRxDiag"
            configPath.write_text(json.dumps(data), encoding="utf-8")
            code, payload, _ = self.runMain(["read", "--config", str(configPath)])
        self.assertEqual(code, 0)
        self.assertEqual(payload["context"]["configPath"], str(Path(configPath).resolve()))
        request = FAKE_TARGET.runTargetAction.call_args[0][0]
        self.assertEqual(request["profile"]["name"], "comRxDiag")

    def test_offline_image_ignores_missing_backend_tool(self):
        data = baseConfig()
        data["backends"]["openocd"]["executable"] = "definitely-not-a-real-openocd"
        data["backends"]["pyocd"]["pythonExecutable"] = "definitely-not-a-real-python"
        config = validate(data)
        with mock.patch.object(memory, "buildImage", return_value=FakeImage()):
            result = memory.runOffline("image", "image_summary", {"action": "image"}, config)
        self.assertEqual(result["status"], "ok")

    def test_offline_command_does_not_check_pyocd(self):
        with mock.patch.object(memory, "buildImage", return_value=FakeImage()), mock.patch.object(
            memory, "checkPyocdAvailability"
        ) as checker:
            memory.dispatch("image", "image_summary", {"action": "image"}, validate(baseConfig()))
        checker.assert_not_called()


class ExitCodeTests(unittest.TestCase):
    def test_ok(self):
        self.assertEqual(memory.exitCodeFor({"status": "ok"}), 0)

    def test_partial(self):
        self.assertEqual(memory.exitCodeFor({"status": "partial", "cleanupErrors": []}), 5)

    def test_cleanup_failure_wins(self):
        result = {"status": "error", "cleanupErrors": [{"code": "x"}], "primaryError": {"code": "read_error"}}
        self.assertEqual(memory.exitCodeFor(result), 6)

    def test_backend_error(self):
        result = {"status": "error", "cleanupErrors": [], "primaryError": {"code": "port_in_use"}}
        self.assertEqual(memory.exitCodeFor(result), 4)

    def test_image_error(self):
        result = {"status": "error", "cleanupErrors": [], "primaryError": {"code": "image_mismatch"}}
        self.assertEqual(memory.exitCodeFor(result), 3)

    def test_read_error(self):
        result = {"status": "error", "cleanupErrors": [], "primaryError": {"code": "read_failed"}}
        self.assertEqual(memory.exitCodeFor(result), 5)


if __name__ == "__main__":
    unittest.main()
