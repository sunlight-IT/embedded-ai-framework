#!/usr/bin/env python3
"""Regression tests for the packaged cmake-scaffold skill layout."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SKILL_DIR = Path(__file__).resolve().parents[1]
BOOTSTRAP = SKILL_DIR / "scripts" / "cmake_bootstrap.py"
S1_ARGS = [
    "--target", "app",
    "--source-root", "source",
    "--mcu", "STM32H743IIT6",
    "--cpu", "cortex-m7",
    "--fpu", "fpv5-d16",
    "--float-abi", "hard",
    "--libc", "none",
    "--toolchain-file", "obj/cmake/arm-none-eabi.cmake",
    "--startup", "obj/startup.c",
    "--linker-script", "obj/linker.ld",
]


def _load_backend():
    name = "_packaged_cmake_scaffold_under_test"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, BOOTSTRAP)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


class PackagedScaffoldTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.project = self.tmp / "firmware"
        source = self.project / "source" / "main.c"
        source.parent.mkdir(parents=True)
        source.write_text("int main(void) { return 0; }\n", encoding="utf-8")

    def run_backend(self, *args):
        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        return subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(BOOTSTRAP), *map(str, args)],
            cwd=str(self.tmp),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )

    def plan(self, *args):
        result = self.run_backend(
            "plan", "--root", self.project, "--json", *args,
        )
        self.assertTrue(result.stdout.strip(), result.stderr)
        return result, json.loads(result.stdout)

    def test_packaged_template_root_and_required_assets_are_complete(self):
        module = _load_backend()
        root = module.TEMPLATE_ROOT.resolve()
        self.assertEqual(root, (SKILL_DIR / "assets" / "minimal").resolve())
        descriptor = json.loads((root / "template.json").read_text(encoding="utf-8"))
        self.assertTrue(descriptor["requiredFiles"])
        for rel in descriptor["requiredFiles"]:
            self.assertTrue((root / rel).is_file(), rel)
        config = json.loads((root / "cmake-source.json").read_text(encoding="utf-8"))
        self.assertEqual(config["sourceRoots"], ["source"])
        self.assertNotIn("sourceRoot", config)

    def test_template_resolver_supports_workbench_and_packaged_layouts(self):
        module = _load_backend()
        base = self.tmp / "layout"
        packaged = base / "assets" / "minimal"
        packaged.mkdir(parents=True)
        self.assertEqual(module._resolve_template_root(base), packaged)
        canonical = base / "templates" / "cortex-m7-minimal"
        canonical.mkdir(parents=True)
        self.assertEqual(module._resolve_template_root(base), canonical)

    def test_s1_builds_custom_target_using_packaged_template(self):
        original_main = (self.project / "source" / "main.c").read_bytes()
        args = list(S1_ARGS)
        args[args.index("--target") + 1] = "STM32H743"
        result, plan = self.plan(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(plan["state"], "no_cmake")
        self.assertEqual(plan["status"], "ready")
        self.assertEqual(plan["target"], "STM32H743")

        contents = {action["path"]: action["content"] for action in plan["actions"]}
        expected_paths = {
            "obj/CMakeLists.txt",
            "obj/CMakePresets.json",
            "obj/linker.ld",
            "obj/startup.c",
            "obj/cmake/arm-none-eabi.cmake",
            "cmake-source.json",
            "obj/workbench_sources.cmake",
            "workbench.json",
            "tool/build.py",
        }
        self.assertTrue(expected_paths <= set(contents), contents.keys())
        self.assertNotIn("source/main.c", contents)
        cmake = contents["obj/CMakeLists.txt"]
        self.assertIn("project(STM32H743 C ASM)", cmake)
        self.assertIn("add_executable(STM32H743)", cmake)
        self.assertIn("target_sources(STM32H743 PRIVATE", cmake)
        self.assertIn("$<TARGET_FILE:STM32H743>", cmake)
        self.assertIn("STM32H743.hex", cmake)
        self.assertIn("STM32H743.bin", cmake)
        self.assertNotIn("add_executable(app)", cmake)
        self.assertIn("target_sources(STM32H743 PRIVATE", contents["obj/workbench_sources.cmake"])
        self.assertFalse((self.project / "obj").exists())
        self.assertFalse((self.project / "cmake-source.json").exists())

        plan_path = self.tmp / "s1-plan.json"
        plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        applied = self.run_backend("apply", "--root", self.project, "--plan", plan_path, "--json")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertEqual((self.project / "source" / "main.c").read_bytes(), original_main)
        config = json.loads((self.project / "cmake-source.json").read_text(encoding="utf-8"))
        self.assertEqual(config["target"], "STM32H743")
        self.assertEqual(config["sourceRoots"], ["source"])
        self.assertEqual(config["sources"], ["source/main.c"])
        self.assertEqual(config["manifest"], "obj/workbench_sources.cmake")
        workbench = json.loads((self.project / "workbench.json").read_text(encoding="utf-8"))
        self.assertEqual(workbench["name"], self.project.name)
        self.assertIn("Build", [action["label"] for action in workbench["actions"]])
        self.assertTrue((self.project / "tool" / "build.py").is_file())
        self.assertEqual(
            (self.project / "obj" / "cmake" / "arm-none-eabi.cmake").read_bytes(),
            (SKILL_DIR / "assets" / "minimal" / "obj" / "cmake" / "arm-none-eabi.cmake").read_bytes(),
        )

        again = self.run_backend("apply", "--root", self.project, "--plan", plan_path, "--json")
        self.assertEqual(again.returncode, 0, again.stderr)

    def test_s1_rejects_unsafe_target_with_zero_writes(self):
        args = list(S1_ARGS)
        args[args.index("--target") + 1] = "bad;target"
        result, plan = self.plan(*args)
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertEqual(plan["status"], "needs_input")
        self.assertEqual(plan["actions"], [])
        self.assertIn("target", plan["message"].lower())
        self.assertFalse((self.project / "obj").exists())
        self.assertFalse((self.project / "cmake-source.json").exists())

    def test_missing_template_is_controlled_failure_with_zero_writes(self):
        module = _load_backend()
        original = module.TEMPLATE_ROOT
        module.TEMPLATE_ROOT = self.tmp / "missing-templates"
        try:
            options = module.Options(
                target="app",
                source_roots=["source"],
                mcu="STM32H743IIT6",
                cpu="cortex-m7",
                fpu="fpv5-d16",
                float_abi="hard",
                libc="none",
                toolchain_file="obj/cmake/arm-none-eabi.cmake",
                startup="obj/startup.c",
                linker_script="obj/linker.ld",
            )
            plan = module.make_plan(self.project, options)
        finally:
            module.TEMPLATE_ROOT = original
        self.assertEqual(plan["status"], "needs_manual")
        self.assertEqual(plan["actions"], [])
        self.assertIn("template", plan["message"].lower())
        self.assertFalse((self.project / "obj").exists())
        self.assertFalse((self.project / "cmake-source.json").exists())
        self.assertFalse((self.project / "workbench.json").exists())

    def test_flat_cubemx_adaptation_from_packaged_skill(self):
        project = self.tmp / "flat"
        (project / "Core" / "Src").mkdir(parents=True)
        (project / "Core" / "Inc").mkdir(parents=True)
        (project / "Usr").mkdir(parents=True)
        (project / "Core" / "Inc" / "main.h").write_text("#define MAIN_H 1\n", encoding="utf-8")
        (project / "Core" / "Src" / "main.c").write_text(
            '#include "main.h"\nint main(void) { return 0; }\n', encoding="utf-8"
        )
        (project / "Usr" / "core.c").write_text("int usr_core(void) { return 0; }\n", encoding="utf-8")
        (project / "startup.s").write_text(".syntax unified\n", encoding="utf-8")
        (project / "linker.ld").write_text("ENTRY(Reset_Handler)\n", encoding="utf-8")
        args = [
            "--layout", "flat-cubemx",
            "--confirm-modules",
            "--target", "STM32H743",
            "--source-root", "Core/Src",
            "--source-root", "Usr",
            "--include-dir", "Core/Inc",
            "--include-dir", "Usr",
            "--define", "STM32H743xx",
            "--define", "DEBUG",
            "--mcu", "STM32H743xx",
            "--cpu", "cortex-m7",
            "--fpu", "fpv5-d16",
            "--float-abi", "hard",
            "--toolchain-file", "cmake/arm-none-eabi.cmake",
            "--startup", "startup.s",
            "--linker-script", "linker.ld",
        ]
        result = self.run_backend("plan", "--root", project, "--json", *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        plan = json.loads(result.stdout)
        self.assertEqual(plan["status"], "ready")
        self.assertEqual(plan["mode"], "flat-cubemx")
        contents = {action["path"]: action["content"] for action in plan["actions"]}
        self.assertEqual(
            set(contents),
            {
                "CMakeLists.txt",
                "CMakePresets.json",
                "cmake/arm-none-eabi.cmake",
                "cmake-source.json",
                "cmake/workbench_sources.cmake",
            },
        )
        self.assertIn("project(STM32H743 C ASM)", contents["CMakeLists.txt"])
        self.assertIn("add_executable(STM32H743)", contents["CMakeLists.txt"])
        self.assertIn('"${CMAKE_CURRENT_LIST_DIR}/startup.s"', contents["CMakeLists.txt"])
        self.assertIn('"$<$<CONFIG:Debug>:DEBUG>"', contents["CMakeLists.txt"])
        self.assertNotIn("\n    DEBUG\n", contents["CMakeLists.txt"])
        self.assertIn("target_link_libraries(STM32H743 PRIVATE m)", contents["CMakeLists.txt"])
        self.assertIn("--specs=nano.specs", contents["cmake/arm-none-eabi.cmake"])
        self.assertIn("--specs=nosys.specs", contents["cmake/arm-none-eabi.cmake"])
        self.assertNotIn("-nostdlib", contents["cmake/arm-none-eabi.cmake"])
        toolchain = contents["cmake/arm-none-eabi.cmake"]
        self.assertIn(
            'set(CMAKE_C_FLAGS_DEBUG "-Og -g3" CACHE STRING "C flags for Debug" FORCE)',
            toolchain,
        )
        self.assertIn(
            'set(CMAKE_C_FLAGS_RELEASE "-Os -g0 -DNDEBUG" CACHE STRING "C flags for Release" FORCE)',
            toolchain,
        )
        self.assertIn(
            'set(CMAKE_ASM_FLAGS_RELEASE "-g0" CACHE STRING "ASM flags for Release" FORCE)',
            toolchain,
        )
        self.assertNotIn("_FLAGS_RELEASE_INIT", toolchain)
        self.assertNotIn("_FLAGS_DEBUG_INIT", toolchain)
        self.assertIn(
            'include("${CMAKE_CURRENT_LIST_DIR}/cmake/workbench_sources.cmake")',
            contents["CMakeLists.txt"],
        )
        startup_before = (project / "startup.s").read_bytes()
        linker_before = (project / "linker.ld").read_bytes()
        plan_path = self.tmp / "flat-plan.json"
        plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        applied = self.run_backend("apply", "--root", project, "--plan", plan_path, "--json")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertEqual((project / "startup.s").read_bytes(), startup_before)
        self.assertEqual((project / "linker.ld").read_bytes(), linker_before)
        config = json.loads((project / "cmake-source.json").read_text(encoding="utf-8"))
        self.assertEqual(config["target"], "STM32H743")
        self.assertEqual(
            config["sources"], ["Core/Src/main.c", "Usr/core.c"]
        )
        self.assertEqual(config["includeDirs"], ["Core/Inc", "Usr"])
        self.assertEqual(config["includeVisibility"], "PUBLIC")
        manifest = (project / "cmake" / "workbench_sources.cmake").read_text(encoding="utf-8")
        self.assertIn("target_sources(STM32H743 PRIVATE", manifest)
        self.assertIn("target_include_directories(STM32H743 PUBLIC", manifest)


    def test_flat_cubemx_cortex_m3_soft_float_from_packaged_skill(self):
        project = self.tmp / "flat-m3"
        (project / "source").mkdir(parents=True)
        (project / "include").mkdir(parents=True)
        (project / "source" / "main.c").write_text(
            "int main(void) { return 0; }\n", encoding="utf-8"
        )
        (project / "startup_stm32f10x_md.s").write_text(
            ".syntax unified\n", encoding="utf-8"
        )
        (project / "STM32F103CB_FLASH.ld").write_text(
            "ENTRY(Reset_Handler)\n", encoding="utf-8"
        )
        args = [
            "--layout", "flat-cubemx",
            "--confirm-modules",
            "--target", "airspeed_v3.0",
            "--source-root", "source",
            "--include-dir", "include",
            "--define", "USE_STDPERIPH_DRIVER",
            "--define", "DEBUG",
            "--mcu", "STM32F10X_MD",
            "--cpu", "cortex-m3",
            "--fpu", "none",
            "--float-abi", "soft",
            "--toolchain-file", "cmake/arm-none-eabi.cmake",
            "--startup", "startup_stm32f10x_md.s",
            "--linker-script", "STM32F103CB_FLASH.ld",
        ]
        result = self.run_backend("plan", "--root", project, "--json", *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        plan = json.loads(result.stdout)
        self.assertEqual(plan["status"], "ready")
        self.assertEqual(plan["mode"], "flat-cubemx")
        self.assertEqual(plan["libc"], "newlib-nano")
        contents = {action["path"]: action["content"] for action in plan["actions"]}
        toolchain = contents["cmake/arm-none-eabi.cmake"]
        self.assertIn(
            'set(TARGET_FLAGS "-mcpu=cortex-m3 -mthumb -mfloat-abi=soft")',
            toolchain,
        )
        self.assertNotIn("-mfpu=", toolchain)
        self.assertIn("--specs=nano.specs", toolchain)
        self.assertIn("--specs=nosys.specs", toolchain)
        self.assertNotIn("-nostdlib", toolchain)
        self.assertIn(
            "target_link_libraries(airspeed_v3.0 PRIVATE m)",
            contents["CMakeLists.txt"],
        )

        plan_path = self.tmp / "flat-m3-plan.json"
        plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        applied = self.run_backend("apply", "--root", project, "--plan", plan_path, "--json")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertTrue((project / "CMakeLists.txt").is_file())
        self.assertTrue((project / "cmake" / "arm-none-eabi.cmake").is_file())
        self.assertNotIn(
            "-mfpu=",
            (project / "cmake" / "arm-none-eabi.cmake").read_text(encoding="utf-8"),
        )


    def test_flat_cubemx_reads_confirmed_hardware_description_from_packaged_skill(self):
        project = self.tmp / "flat-from-hardware"
        (project / "source").mkdir(parents=True)
        (project / "source" / "main.c").write_text(
            "int main(void) { return 0; }\n", encoding="utf-8"
        )
        (project / "startup_stm32f10x_md.s").write_text(
            ".syntax unified\n", encoding="utf-8"
        )
        (project / "STM32F103CB_FLASH.ld").write_text(
            "ENTRY(Reset_Handler)\n", encoding="utf-8"
        )
        (project / "facts").mkdir()
        (project / "facts" / "hardware-description.json").write_text(
            json.dumps(
                {
                    "status": "needs_review",
                    "target": {
                        "status": "confirmed",
                        "mcu": {
                            "core": {"value": "cortex-m3", "status": "confirmed"},
                            "fpu": {"value": "none", "status": "confirmed"},
                            "float_abi": {"value": "soft", "status": "confirmed"},
                            "toolchain_family": {
                                "value": "arm-none-eabi",
                                "status": "confirmed",
                            },
                        },
                    },
                    "issues": [],
                }
            )
            + "\n",
            encoding="utf-8",
        )
        args = [
            "--layout", "flat-cubemx",
            "--confirm-modules",
            "--target", "airspeed_v3.0",
            "--source-root", "source",
            "--define", "USE_STDPERIPH_DRIVER",
            "--define", "DEBUG",
            "--mcu", "STM32F10X_MD",
            "--hardware-description", "facts/hardware-description.json",
            "--toolchain-file", "cmake/arm-none-eabi.cmake",
            "--startup", "startup_stm32f10x_md.s",
            "--linker-script", "STM32F103CB_FLASH.ld",
        ]
        result = self.run_backend("plan", "--root", project, "--json", *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        plan = json.loads(result.stdout)
        self.assertEqual(plan["status"], "ready")
        self.assertEqual(
            plan["hardwareProfile"]["derived"],
            {"cpu": "cortex-m3", "fpu": "none", "float_abi": "soft"},
        )
        self.assertIn(
            "facts/hardware-description.json",
            [entry["path"] for entry in plan["inputs"]["files"]],
        )
        contents = {action["path"]: action["content"] for action in plan["actions"]}
        self.assertIn(
            'set(TARGET_FLAGS "-mcpu=cortex-m3 -mthumb -mfloat-abi=soft")',
            contents["cmake/arm-none-eabi.cmake"],
        )
        self.assertNotIn("-mfpu=", contents["cmake/arm-none-eabi.cmake"])


    def test_flat_cubemx_ignores_vendored_cmake_with_ignore_option(self):
        project = self.tmp / "flat-vendored"
        (project / "Core" / "Src").mkdir(parents=True)
        (project / "Core" / "Inc").mkdir(parents=True)
        (project / "Usr").mkdir(parents=True)
        (project / "Core" / "Inc" / "main.h").write_text("#define MAIN_H 1\n", encoding="utf-8")
        (project / "Core" / "Src" / "main.c").write_text(
            '#include "main.h"\nint main(void) { return 0; }\n', encoding="utf-8"
        )
        (project / "Usr" / "core.c").write_text("int usr_core(void) { return 0; }\n", encoding="utf-8")
        (project / "startup.s").write_text(".syntax unified\n", encoding="utf-8")
        (project / "linker.ld").write_text("ENTRY(Reset_Handler)\n", encoding="utf-8")
        # vendored third-party trees ship their own CMake entry points
        vendored_project = project / "Usr" / "component" / "lib" / "embedded-cli" / "CMakeLists.txt"
        vendored_project.parent.mkdir(parents=True)
        vendored_project.write_text("project(embedded_cli_lib)\n", encoding="utf-8")
        vendored_example = (
            project / "Usr" / "component" / "lib" / "embedded-cli" / "examples" / "CMakeLists.txt"
        )
        vendored_example.parent.mkdir(parents=True)
        vendored_example.write_text("project(example)\n", encoding="utf-8")
        dsp = project / "Drivers" / "CMSIS" / "DSP" / "Source" / "CMakeLists.txt"
        dsp.parent.mkdir(parents=True)
        dsp.write_text("project(CMSISDSP)\n", encoding="utf-8")
        args = [
            "--layout", "flat-cubemx",
            "--confirm-modules",
            "--target", "STM32H743",
            "--source-root", "Core/Src",
            "--source-root", "Usr",
            "--include-dir", "Core/Inc",
            "--include-dir", "Usr",
            "--define", "STM32H743xx",
            "--mcu", "STM32H743xx",
            "--cpu", "cortex-m7",
            "--fpu", "fpv5-d16",
            "--float-abi", "hard",
            "--toolchain-file", "cmake/arm-none-eabi.cmake",
            "--startup", "startup.s",
            "--linker-script", "linker.ld",
        ]
        blocked = self.run_backend("plan", "--root", project, "--json", *args)
        self.assertEqual(blocked.returncode, 3, blocked.stderr)
        blocked_plan = json.loads(blocked.stdout)
        self.assertEqual(blocked_plan["status"], "needs_manual")
        self.assertIn("--ignore-cmake", blocked_plan["message"])
        self.assertEqual(blocked_plan["actions"], [])
        self.assertFalse((project / "cmake-source.json").exists())

        ignored = [
            "--ignore-cmake", "Drivers/CMSIS/DSP",
            "--ignore-cmake", "Usr/component/lib/embedded-cli",
        ]
        result = self.run_backend("plan", "--root", project, "--json", *args, *ignored)
        self.assertEqual(result.returncode, 0, result.stderr)
        plan = json.loads(result.stdout)
        self.assertEqual(plan["status"], "ready")
        self.assertEqual(plan["mode"], "flat-cubemx")
        self.assertEqual(
            plan["ignoredCmake"],
            [
                "Drivers/CMSIS/DSP/Source/CMakeLists.txt",
                "Usr/component/lib/embedded-cli/CMakeLists.txt",
                "Usr/component/lib/embedded-cli/examples/CMakeLists.txt",
            ],
        )
        self.assertEqual(
            set(plan["allowedWrites"]),
            {
                "CMakeLists.txt",
                "CMakePresets.json",
                "cmake/arm-none-eabi.cmake",
                "cmake-source.json",
                "cmake/workbench_sources.cmake",
            },
        )
        for path in (vendored_project, vendored_example, dsp):
            self.assertTrue(path.is_file())

        missing = self.run_backend(
            "plan", "--root", project, "--json", *args, "--ignore-cmake", "no/such/dir"
        )
        self.assertEqual(missing.returncode, 3, missing.stderr)
        missing_plan = json.loads(missing.stdout)
        self.assertEqual(missing_plan["status"], "needs_input")
        self.assertIn("ignore-cmake", " ".join(missing_plan["missingInputs"]))


if __name__ == "__main__":
    unittest.main()
