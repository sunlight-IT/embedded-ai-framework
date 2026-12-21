import json
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path


TOOL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL_ROOT))

import rtt


class NormalizeChannelsTests(unittest.TestCase):
    def test_normalizes_independent_channel_fields_and_disabled_records(self):
        config = {
            "channels": [
                {"id": 0, "name": "console", "enabled": True, "tcp_port": 9100, "log_file": "console.log"},
                {"id": 2, "name": "trace", "enabled": False, "tcp_port": 9102, "log_file": "trace.log"},
            ]
        }

        channels = rtt.normalize_channels(config)

        self.assertEqual(channels[0]["log_file"], "console.log")
        self.assertEqual(channels[0]["tcp_port"], 9100)
        self.assertEqual(channels[0]["terminal"], {"enabled": False, "command": None})
        self.assertFalse(channels[1]["enabled"])
        self.assertEqual(channels[1]["tcp_port"], 9102)

    def test_channels_array_takes_precedence_even_when_empty(self):
        with self.assertRaisesRegex(ValueError, "enabled"):
            rtt.normalize_channels({"channels": [], "tcp_port": 9000, "log_file": "old.log"})

    def test_legacy_values_adapt_to_one_enabled_channel(self):
        channels = rtt.normalize_channels({"channel": 3, "tcp_port": 9003, "log_file": "legacy.log"})

        self.assertEqual(channels, [{
            "id": 3,
            "name": "channel-3",
            "enabled": True,
            "tcp_port": 9003,
            "log_file": "legacy.log",
            "terminal": {"enabled": False, "command": None},
        }])

    def test_legacy_missing_port_uses_configuration_value_error(self):
        with self.assertRaises(SystemExit):
            rtt.normalize_channels({"channel": 0, "log_file": "legacy.log"})


class ValidateChannelsTests(unittest.TestCase):
    def setUp(self):
        self.valid = {"id": 0, "name": "main", "enabled": True, "tcp_port": 9000, "log_file": "main.log"}

    def assert_invalid(self, **changes):
        channel = dict(self.valid, **changes)
        with self.assertRaises(ValueError):
            rtt.validate_channels([channel])

    def test_rejects_duplicate_ids_and_ports_including_disabled_records(self):
        duplicate_id = dict(self.valid, enabled=False, tcp_port=9001)
        with self.assertRaisesRegex(ValueError, "id"):
            rtt.validate_channels([self.valid, duplicate_id])

        duplicate_port = dict(self.valid, id=1, name="other", enabled=False)
        with self.assertRaisesRegex(ValueError, "port"):
            rtt.validate_channels([self.valid, duplicate_port])

    def test_rejects_negative_and_boolean_ids(self):
        self.assert_invalid(id=-1)
        self.assert_invalid(id=True)

    def test_rejects_boolean_and_out_of_range_ports(self):
        self.assert_invalid(tcp_port=True)
        self.assert_invalid(tcp_port=0)
        self.assert_invalid(tcp_port=65536)

    def test_rejects_invalid_name_enabled_log_and_terminal(self):
        self.assert_invalid(name=" ")
        self.assert_invalid(enabled=1)
        self.assert_invalid(log_file="")
        self.assert_invalid(terminal=[])

    def test_requires_at_least_one_enabled_channel(self):
        disabled = dict(self.valid, enabled=False)
        with self.assertRaisesRegex(ValueError, "enabled"):
            rtt.validate_channels([disabled])

    def test_selection_returns_enabled_channels_and_rejects_unknown_or_disabled(self):
        enabled = dict(self.valid)
        disabled = dict(self.valid, id=2, name="disabled", enabled=False, tcp_port=9002)
        self.assertEqual(rtt.select_channels([enabled, disabled]), [enabled])
        self.assertEqual(rtt.select_channels([enabled, disabled], 0), [enabled])
        with self.assertRaisesRegex(ValueError, "2"):
            rtt.select_channels([enabled, disabled], 2)
        with self.assertRaisesRegex(ValueError, "9"):
            rtt.select_channels([enabled, disabled], 9)


class OpenOcdAndTerminalTests(unittest.TestCase):
    def setUp(self):
        self.config = {
            "rtt": {
                "channels": [],
                "startup_delay_ms": 1,
                "polling_interval_ms": 7,
                "resume_after_start": True,
            }
        }
        self.adapter = {"interface": "stlink", "target": "stm32h7x", "speed_khz": 1000}
        self.channels = [
            {"id": 0, "name": "console", "enabled": True, "tcp_port": 9100, "log_file": "logs/console.log", "terminal": {"enabled": False, "command": None}},
            {"id": 2, "name": "trace", "enabled": True, "tcp_port": 9102, "log_file": "logs/trace.log", "terminal": {"enabled": False, "command": None}},
        ]

    def test_build_args_starts_one_server_for_each_channel_after_shared_setup(self):
        args = rtt.build_openocd_args(
            self.config, self.adapter, "0x100", "0x40", None, self.channels
        )
        commands = [args[index + 1] for index, value in enumerate(args[:-1]) if value == "-c"]
        self.assertEqual(commands[1:9], [
            "init", "reset init", "resume", "sleep 1", "halt",
            "rtt setup 0x100 0x40", "rtt polling_interval 7", "rtt start",
        ])
        self.assertEqual(commands[9:11], ["rtt server start 9100 0", "rtt server start 9102 2"])
        self.assertEqual(commands[-1], "resume")

    def test_wait_for_servers_requires_every_port_ready(self):
        class RunningProcess:
            returncode = None
            def poll(self):
                return None

        with tempfile.TemporaryDirectory() as temp_dir:
            log_path = Path(temp_dir) / "openocd.log"
            log_path.write_text("Listening on port 9100 for rtt connections\\n", encoding="utf-8")
            original_sleep = rtt.time.sleep
            try:
                rtt.time.sleep = lambda _: log_path.write_text(
                    "Listening on port 9100 for rtt connections\\nListening on port 9102 for rtt connections\\n",
                    encoding="utf-8",
                )
                ok, message = rtt.wait_for_servers(RunningProcess(), log_path, self.channels, 0.2)
            finally:
                rtt.time.sleep = original_sleep
        self.assertTrue(ok, message)

    def test_check_channel_ports_reports_every_occupied_channel(self):
        original = rtt.port_in_use
        try:
            rtt.port_in_use = lambda host, port: port in {9100, 9102}
            occupied = rtt.check_channel_ports("127.0.0.1", self.channels)
        finally:
            rtt.port_in_use = original
        self.assertEqual([channel["id"] for channel in occupied], [0, 2])

    def test_expand_terminal_command_preserves_argument_boundaries(self):
        channel = dict(self.channels[1], _config_file=Path("settings.json"))
        command = rtt.expand_terminal_command(
            ["terminal", "--title={name}", "{channel}", "{host}:{port}", "{log}", "{config}", "{rtt_script}", "attach"],
            channel,
            "localhost",
            Path("trace.log"),
        )
        self.assertEqual(command[:5], ["terminal", "--title=trace", "2", "localhost:9102", "trace.log"])
        self.assertEqual(command[5], str(Path("settings.json").resolve()))
        self.assertTrue(command[6].endswith("tool\\rtt\\rtt.py") or command[6].endswith("tool/rtt/rtt.py"))
        self.assertEqual(command[7:], ["attach", "--channel", "2", "--port", "9102", "--config", str(Path("settings.json").resolve()), "--display-only"])

    def test_terminal_expansion_adds_attach_subcommand_before_required_options(self):
        channel = dict(self.channels[0], _config_file=Path("settings.json"))
        command = rtt.expand_terminal_command(
            ["xterm", "-e", "python", "{rtt_script}"], channel, "localhost", Path("console.log")
        )
        self.assertEqual(command[4:], [
            "attach", "--channel", "0", "--port", "9100", "--config",
            str(Path("settings.json").resolve()), "--display-only",
        ])

    def test_empty_terminal_command_is_not_launchable(self):
        channel = dict(self.channels[0])
        self.assertEqual(rtt.expand_terminal_command([], channel, "127.0.0.1", Path("x.log")), [])
        self.assertEqual(rtt.expand_terminal_command(None, channel, "127.0.0.1", Path("x.log")), [])

    def test_collector_does_not_capture_partial_eof_line(self):
        class FakeSocket:
            def __init__(self):
                self.chunks = [b"ERROR partial"]
            def settimeout(self, timeout):
                pass
            def recv(self, size):
                return self.chunks.pop(0) if self.chunks else b""
            def close(self):
                pass

        class FakeCapture:
            def __init__(self):
                self.lines = []
            def feed_line(self, line):
                self.lines.append(line)

        channel = dict(self.channels[0])
        capture = FakeCapture()
        collector = rtt.Collector("localhost", {"channel": channel, "log": Path("unused.log")}, capture,
                                  None, __import__("threading").Event(), [])
        with tempfile.TemporaryDirectory() as temp_dir, mock.patch.object(
            rtt.socket, "create_connection", return_value=FakeSocket()
        ), mock.patch("builtins.open", mock.mock_open()):
            collector.output["log"] = Path(temp_dir) / "log.txt"
            collector.run()
        self.assertEqual(capture.lines, [])

    def test_display_only_collector_does_not_write_log_or_capture(self):
        class FakeSocket:
            def __init__(self):
                self.chunks = [b"display only\n", b""]
            def settimeout(self, timeout):
                pass
            def recv(self, size):
                return self.chunks.pop(0)
            def close(self):
                pass

        class FakeConsole:
            def __init__(self):
                self.chunks = []
            def write(self, channel, data):
                self.chunks.append(data)

        channel = dict(self.channels[0])
        console = FakeConsole()
        collector = rtt.Collector("localhost", {"channel": channel, "log": Path("forbidden.log")},
                                  object(), console, __import__("threading").Event(), [], display_only=True)
        with (
            mock.patch.object(rtt.socket, "create_connection", return_value=FakeSocket()),
            mock.patch("builtins.open", side_effect=AssertionError("display-only opened a file")),
        ):
            collector.run()
        self.assertEqual(console.chunks, [b"display only\n"])

    def test_display_only_collector_group_accepts_missing_capture_workers(self):
        output = {"channel": self.channels[0], "log": Path("unused.log")}
        group = rtt.CollectorGroup("localhost", [output], [], console=True, display_only=True)
        self.assertEqual(len(group.collectors), 1)
        self.assertIsNone(group.collectors[0].capture)
        self.assertIsNotNone(group.collectors[0].console)

    def test_cli_only_capture_keywords_still_validate_output_collisions(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config = {
                "paths": {"project_root": temp_dir},
                "rtt": {
                    "channels": self.channels,
                    "capture": {"enabled": True, "keywords": [], "capture_file": "logs/console.log"},
                },
            }
            with self.assertRaisesRegex(ValueError, "capture path"):
                rtt.resolve_channel_outputs(config, self.channels, ["ERR"])

    def test_run_collectors_terminates_terminal_children_on_completion(self):
        channel = dict(self.channels[0], terminal={"enabled": True, "command": ["terminal"]})
        output = {"channel": channel, "log": Path("unused.log"), "capture": None}
        collector = mock.Mock()
        collector.thread.is_alive.return_value = False
        group = mock.Mock(collectors=[collector], errors=[])
        child = mock.Mock()
        child.poll.return_value = None
        with (
            mock.patch.object(rtt, "make_captures", return_value=[None]),
            mock.patch.object(rtt, "CollectorGroup", return_value=group),
            mock.patch.object(rtt.subprocess, "Popen", return_value=child),
            mock.patch.object(rtt, "terminate_process") as terminate,
        ):
            result = rtt.run_collectors(
                {"rtt": {"host": "localhost"}}, [channel], [output], [], launch_terminals=True,
            )
        self.assertEqual(result, 0)
        terminate.assert_called_once_with(child)
        group.stop.assert_called_once()

    def test_run_collectors_display_only_forwards_console_and_skips_capture(self):
        config = {"rtt": {"host": "127.0.0.1"}}
        outputs = [{"channel": self.channels[0], "log": Path("unused.log"), "capture": None}]
        fake_group = mock.Mock()
        fake_group.collectors = []
        fake_group.errors = []
        with (
            mock.patch.object(rtt, "make_captures", side_effect=AssertionError("display-only created captures")),
            mock.patch.object(rtt, "CollectorGroup", return_value=fake_group) as group_factory,
        ):
            result = rtt.run_collectors(
                config, [self.channels[0]], outputs, [], launch_terminals=False,
                console=True, display_only=True,
            )
        self.assertEqual(result, 0)
        group_factory.assert_called_once_with(
            "127.0.0.1", outputs, [], console=True, display_only=True,
        )

    def test_terminal_configuration_validates_disabled_records(self):
        invalid = dict(self.channels[1], enabled=False, terminal={"enabled": True, "command": "python bad"})
        with self.assertRaisesRegex(ValueError, "terminal"):
            rtt.validate_channels([self.channels[0], invalid])

    def test_output_paths_reject_normalized_alias_collisions(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir).resolve()
            config = {"paths": {"project_root": str(root)}, "rtt": {"capture": {"enabled": True, "keywords": ["ERR"], "capture_file": "logs/console.log"}}}
            with self.assertRaisesRegex(ValueError, "channel 0.*logs.*console.log"):
                rtt.resolve_channel_outputs(config, self.channels)

    def test_multichannel_nonzero_capture_uses_log_stem(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config = {"paths": {"project_root": temp_dir}, "rtt": {"channels": [1, 2], "capture": {"enabled": True, "keywords": ["ERR"], "capture_file": "logs/all.matches"}}}
            outputs = rtt.resolve_channel_outputs(config, self.channels)
            self.assertEqual(outputs[0]["capture"], (Path(temp_dir).resolve() / "logs/all.matches").resolve())
            self.assertEqual(outputs[1]["capture"], (Path(temp_dir).resolve() / "logs/trace.match.txt").resolve())

    def test_selected_nonzero_channel_keeps_multichannel_capture_path(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config = {
                "paths": {"project_root": temp_dir},
                "rtt": {
                    "channels": self.channels,
                    "capture": {"enabled": True, "keywords": ["ERR"], "capture_file": "logs/all.matches"},
                },
            }
            outputs = rtt.resolve_channel_outputs(config, [self.channels[1]])
            self.assertEqual(
                outputs[0]["capture"],
                (Path(temp_dir).resolve() / "logs/trace.match.txt").resolve(),
            )


class ConfigRelativePathsTests(unittest.TestCase):
    def test_external_config_resolves_project_and_asset_paths_from_config_location(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            config_dir = base / "external" / "settings"
            project = base / "projects" / "board"
            config_dir.mkdir(parents=True)
            config_path = config_dir / "custom.json"
            config_path.write_text(json.dumps({
                "paths": {"project_root": "../../projects/board"},
                "modes": {"Debug": {"elf": "build/debug.elf"}},
                "rtt": {"tcp_port": 9000, "log_file": "logs/session.log",
                        "capture": {"capture_file": "logs/matches.txt"}},
            }), encoding="utf-8")

            config = rtt.load_config(config_path)

            self.assertEqual(rtt.get_project_root(config), project.resolve())
            self.assertEqual(rtt.find_elf(config, "Debug"), (project / "build/debug.elf").resolve())
            self.assertEqual(rtt.resolve_log_path(config, None), (project / "logs/session.log").resolve())
            self.assertEqual(rtt.resolve_capture_path(config, "logs/matches.txt"), (project / "logs/matches.txt").resolve())

    def test_legacy_default_root_remains_script_directory_parent(self):
        self.assertEqual(rtt.get_project_root({}), TOOL_ROOT.parent.resolve())

    def test_external_channel_log_resolves_from_project_root_outside_cwd(self):
        with tempfile.TemporaryDirectory() as temp_dir, tempfile.TemporaryDirectory() as other_cwd:
            base = Path(temp_dir)
            project = base / "project"
            config_path = base / "settings" / "custom.json"
            config_path.parent.mkdir()
            config_path.write_text(json.dumps({
                "paths": {"project_root": "../project"},
                "rtt": {"channels": [
                    {"id": 0, "name": "zero", "enabled": True, "tcp_port": 9010, "log_file": "logs/zero.log"},
                    {"id": 2, "name": "two", "enabled": True, "tcp_port": 9012, "log_file": "logs/two.log"},
                ], "capture": {"enabled": True, "keywords": ["ERR"], "capture_file": "logs/capture.txt"}},
            }), encoding="utf-8")
            config = rtt.load_config(config_path)
            old_cwd = Path.cwd()
            try:
                import os
                os.chdir(other_cwd)
                channels = rtt.normalize_channels(config["rtt"])
                outputs = rtt.resolve_channel_outputs(config, channels)
            finally:
                os.chdir(old_cwd)
            self.assertEqual([output["log"] for output in outputs], [
                (project / "logs/zero.log").resolve(), (project / "logs/two.log").resolve(),
            ])
            self.assertEqual(outputs[0]["capture"], (project / "logs/capture.txt").resolve())
            selected = rtt.prepare_selected_channels(config, 2, None, "custom/two.log")
            selected_outputs = rtt.resolve_channel_outputs(config, selected)
            self.assertEqual(selected_outputs[0]["log"], (project / "custom/two.log").resolve())
            self.assertEqual(selected_outputs[0]["capture"], (project / "custom/two.match.txt").resolve())

    def test_selected_channel_and_single_channel_overrides(self):
        config = {"rtt": {"channels": [
            {"id": 0, "name": "zero", "enabled": True, "tcp_port": 9010, "log_file": "logs/zero.log"},
            {"id": 2, "name": "two", "enabled": True, "tcp_port": 9012, "log_file": "logs/two.log"},
        ]}}
        selected = rtt.prepare_selected_channels(config, 2, 9022, "custom/two.log")
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]["id"], 2)
        self.assertEqual(selected[0]["tcp_port"], 9022)
        self.assertEqual(selected[0]["log_file"], "custom/two.log")
        with self.assertRaisesRegex(ValueError, "exactly one"):
            rtt.prepare_selected_channels(config, None, 9020, None)

    def test_selected_log_override_resolves_to_project_root(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config = {"_config_file": Path(temp_dir) / "settings.json", "paths": {"project_root": temp_dir}, "rtt": {
                "channels": [
                    {"id": 0, "name": "zero", "enabled": True, "tcp_port": 9010, "log_file": "logs/zero.log"},
                    {"id": 2, "name": "two", "enabled": True, "tcp_port": 9012, "log_file": "logs/two.log"},
                ]}}
            selected = rtt.prepare_selected_channels(config, 2, None, "custom/two.log")
            outputs = rtt.resolve_channel_outputs(config, selected)
            self.assertEqual(outputs[0]["log"], (Path(temp_dir) / "custom/two.log").resolve())


if __name__ == "__main__":
    unittest.main()
