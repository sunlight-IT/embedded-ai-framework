#!/usr/bin/env python3
"""Regression tests for project initialization and readiness reporting."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPTS = SKILL_DIR / "scripts"


class ProjectInitAndRouteTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.root = self.base / "firmware"
        self.root.mkdir()
        # Isolate these tests from host tools installed on the test machine.
        self.empty_deps = self.base / "empty-dependencies.json"
        self.empty_deps.write_text(
            json.dumps({"dependencies": {"required": [], "optional": []}}),
            encoding="utf-8",
        )

    def cli(self, script, *args):
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        return subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(SCRIPTS / script), *map(str, args)],
            cwd=str(self.root),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

    def init_project(self):
        result = self.cli(
            "init_project.py", "--root", self.root,
            "--profile", "stm32h743-example",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def route(self, *args):
        return self.cli(
            "toolchain_route.py", "--root", self.root,
            "--config", self.empty_deps, *args,
        )

    def run_tool(self, capability, *args):
        return self.cli(
            "run_tool.py", capability, "--root", self.root,
            "--config", self.empty_deps, *args,
        )

    def write_build_definitions(self):
        (self.root / "cmake").mkdir()
        (self.root / "CMakeLists.txt").write_text(
            "cmake_minimum_required(VERSION 3.22)\n", encoding="utf-8",
        )
        (self.root / "cmake" / "arm-none-eabi.cmake").write_text(
            "# fixture toolchain file\n", encoding="utf-8",
        )
        presets = {
            "version": 3,
            "configurePresets": [
                {
                    "name": "embedded",
                    "hidden": True,
                    "generator": "Ninja",
                    "binaryDir": "${sourceDir}/build/${presetName}",
                    "toolchainFile": "${sourceDir}/cmake/arm-none-eabi.cmake",
                },
                {"name": "Debug", "inherits": "embedded"},
                {"name": "Release", "inherits": "embedded"},
            ],
            "buildPresets": [
                {"name": "Debug", "configurePreset": "Debug"},
                {"name": "Release", "configurePreset": "Release"},
            ],
        }
        (self.root / "CMakePresets.json").write_text(
            json.dumps(presets, indent=2), encoding="utf-8",
        )

    def test_check_profile_previews_fresh_project_without_writing(self):
        result = self.cli(
            "init_project.py", "--root", self.root,
            "--profile", "stm32h743-example", "--check",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("would write 8 config file(s)", result.stdout)
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertFalse((self.root / ".embedded-tool").exists())

    def test_check_profile_keeps_existing_manifest_without_force(self):
        self.init_project()
        manifest = self.root / ".embedded-tool" / "project.json"
        before = manifest.read_bytes()
        result = self.cli(
            "init_project.py", "--root", self.root,
            "--profile", "stm32h743-example", "--check",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("keeping existing", result.stdout)
        self.assertNotIn("would copy", result.stdout)
        self.assertEqual(manifest.read_bytes(), before)

    def test_defaults_declare_build_and_artifact_dependencies(self):
        defaults = json.loads(
            (SKILL_DIR / "config" / "defaults.json").read_text(encoding="utf-8")
        )
        caps = defaults["capabilities"]
        for name in ("build", "clangd", "verify"):
            self.assertIs(caps[name].get("requiresBuildDefinitions"), True, name)
        self.assertFalse(caps["codegraph"].get("requiresBuildDefinitions", False))
        self.assertEqual(caps["flash"].get("requiredArtifacts"), ["hex"])
        self.assertEqual(caps["rtt"].get("requiredArtifacts"), ["elf"])
        self.assertEqual(caps["memory"].get("requiredArtifacts"), ["elf", "map"])

    def test_config_only_route_is_green_without_build_definitions(self):
        self.init_project()
        result = self.route("--json", "--check", "--config-only")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertIs(report["configured"], True)
        self.assertIs(report["buildReady"], False)
        self.assertEqual(report["errors"], [])
        blocking = "\n".join(report["blocking"])
        self.assertIn("CMakeLists.txt", blocking)
        self.assertIn("CMakePresets.json", blocking)

    def test_default_route_rejects_missing_build_definitions(self):
        self.init_project()
        result = self.route("--json", "--check")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertIs(report["configured"], True)
        self.assertIs(report["buildReady"], False)
        errors = "\n".join(report["errors"])
        self.assertIn("CMakeLists.txt", errors)
        self.assertIn("CMakePresets.json", errors)
        self.assertEqual(report["blocking"], report["errors"][-len(report["blocking"]):])

    def test_route_is_build_ready_with_complete_presets_and_toolchain(self):
        self.init_project()
        self.write_build_definitions()
        result = self.route("--json", "--check")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertIs(report["buildReady"], True)
        self.assertEqual(report["blocking"], [])
        self.assertEqual(report["errors"], [])

    def test_route_rejects_missing_toolchain_referenced_by_preset(self):
        self.init_project()
        self.write_build_definitions()
        (self.root / "cmake" / "arm-none-eabi.cmake").unlink()
        result = self.route("--json", "--check")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertIs(report["buildReady"], False)
        self.assertIn("toolchain file", "\n".join(report["blocking"]).lower())

    def test_route_rejects_malformed_readiness_metadata(self):
        self.init_project()
        override = self.base / "bad-readiness.json"
        override.write_text(
            json.dumps({
                "dependencies": {"required": [], "optional": []},
                "capabilities": {
                    "build": {
                        "requiresBuildDefinitions": "yes",
                        "requiredArtifacts": ["hex", "unknown"],
                    },
                },
            }),
            encoding="utf-8",
        )
        result = self.cli(
            "toolchain_route.py", "--root", self.root,
            "--config", override, "--json", "--check", "--config-only",
        )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        errors = "\n".join(report["errors"])
        self.assertIn("requiresBuildDefinitions", errors)
        self.assertIn("requiredArtifacts", errors)

    def test_unbound_route_is_not_configured_or_build_ready(self):
        result = self.route("--json", "--check")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertIs(report["configured"], False)
        self.assertIsNone(report["buildReady"])
        self.assertEqual(report["blocking"], [])
        self.assertTrue(all(cap["state"] == "disabled" for cap in report["capabilities"]))

    def test_run_tool_refuses_build_before_invoking_tool_without_definitions(self):
        self.init_project()
        result = self.run_tool("build", "--json")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertIs(payload["success"], False)
        self.assertIn("preflight", payload["reason"])
        self.assertEqual(payload["outputTail"], [])
        self.assertIn("CMakeLists.txt", "\n".join(payload["blocking"]))

    def test_run_tool_refuses_flash_when_required_artifact_is_missing(self):
        self.init_project()
        self.write_build_definitions()
        result = self.run_tool("flash", "--json")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertIs(payload["success"], False)
        self.assertIn("preflight", payload["reason"])
        self.assertEqual(payload["outputTail"], [])
        self.assertIn("STM32H743.hex", "\n".join(payload["blocking"]))

    def test_run_tool_dry_run_still_shows_plan_but_exposes_blockers(self):
        self.init_project()
        result = self.run_tool("build", "--dry-run", "--json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertIsNone(payload["success"])
        self.assertIn("dry-run", payload["reason"])
        self.assertIn("CMakeLists.txt", "\n".join(payload["blocking"]))
        self.assertEqual(payload["outputTail"], [])


if __name__ == "__main__":
    unittest.main()
