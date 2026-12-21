import json
import sys
import tempfile
import unittest
from pathlib import Path


TOOL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL_ROOT))

import verify


def load_project_config() -> dict:
    with open(TOOL_ROOT / "verify.json", "r", encoding="utf-8") as config_file:
        return json.load(config_file)


class VerifyWorkflowTests(unittest.TestCase):
    def test_project_config_resolves_to_tool_root(self):
        config = load_project_config()

        self.assertEqual(verify.resolve_tool_root(config, TOOL_ROOT), TOOL_ROOT.resolve())
        self.assertEqual(verify.missing_stage_files(config, TOOL_ROOT), [])

    def test_stage_commands_follow_config_order_and_arguments(self):
        stages = verify.build_stage_commands(load_project_config(), "Debug", "stlink", None, None, None)

        self.assertEqual([stage[0] for stage in stages], ["build", "flash", "rtt"])
        self.assertEqual(stages[0][1][1:], ["build/build.py", "all", "--mode", "Debug", "--config", "build/build.json"])
        self.assertEqual(
            stages[1][1][1:],
            ["flash/flash.py", "--mode", "Debug", "--adapter", "stlink", "--config", "flash/flash.json"],
        )

    def test_dma_layout_is_opt_in(self):
        stages = verify.build_stage_commands(
            load_project_config(), "Debug", "stlink", None, None, None, include_optional=True
        )

        self.assertEqual([stage[0] for stage in stages], ["build", "dma-layout", "flash", "rtt"])
        self.assertEqual(stages[1][1][1:], ["build/check_dma_layout.py", "--mode", "Debug"])

    def test_optional_flags_appear_only_when_configured(self):
        stages = verify.build_stage_commands(load_project_config(), "Debug", "stlink", None, None, None)
        rtt_command = stages[2][1]
        self.assertNotIn("--port", rtt_command)
        self.assertNotIn("--channel", rtt_command)
        self.assertNotIn("--log", rtt_command)
        self.assertEqual(rtt_command[1:], ["rtt/rtt.py", "start", "--mode", "Debug", "--adapter", "stlink", "--config", "rtt/rtt.json"])

        stages = verify.build_stage_commands(load_project_config(), "Release", "cmsis-dap", 9091, 1, "logs/rtt.txt")
        rtt_command = stages[2][1]
        self.assertEqual(rtt_command[rtt_command.index("--port"):rtt_command.index("--port") + 2], ["--port", "9091"])
        self.assertEqual(rtt_command[rtt_command.index("--channel"):rtt_command.index("--channel") + 2], ["--channel", "1"])
        self.assertEqual(rtt_command[rtt_command.index("--log"):rtt_command.index("--log") + 2], ["--log", "logs/rtt.txt"])

    def test_commands_carry_no_absolute_paths(self):
        stages = verify.build_stage_commands(load_project_config(), "Debug", "stlink", 9091, 0, "logs/rtt.txt")

        for stage_name, command in stages:
            self.assertEqual(command[0], sys.executable)
            for argument in command[1:]:
                self.assertFalse(Path(argument).is_absolute(), f"{stage_name} 含绝对路径: {argument}")

    def test_stage_definition_is_data_driven(self):
        config = load_project_config()
        config["stages"] = [
            {"name": "configure", "script": "build.py", "args": ["configure", "--mode", "{mode}"]},
        ]

        stages = verify.build_stage_commands(config, "Release", None, None, None, None)

        self.assertEqual(stages, [("configure", [sys.executable, "build.py", "configure", "--mode", "Release"])])

    def test_unresolved_placeholders_drop_the_whole_argument(self):
        config = load_project_config()

        stages = verify.build_stage_commands(config, "Debug", None, None, None, None)

        self.assertNotIn("--adapter", stages[1][1])
        self.assertNotIn("--adapter", stages[2][1])

    def test_tool_root_is_resolved_relative_to_the_config_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config_dir = Path(temp_dir).resolve()
            (config_dir / "nested" / "tool").mkdir(parents=True)
            config = load_project_config()
            config["paths"]["tool_root"] = "nested/tool"

            self.assertEqual(verify.resolve_tool_root(config, config_dir), config_dir / "nested" / "tool")

    def test_missing_script_is_reported(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            tool_root = Path(temp_dir).resolve()
            config = load_project_config()

            self.assertIn("build/build.py", verify.missing_stage_files(config, tool_root))

    def test_command_display_hides_current_interpreter(self):
        self.assertEqual(verify.format_command([sys.executable, "build.py", "all"]), "python build.py all")


if __name__ == "__main__":
    unittest.main()
