# -*- coding: utf-8 -*-
"""固定版本完整包与 init 初始化的离线测试（只使用临时目录）。"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve()
SCRIPT = HERE.parents[1] / "project_memory.py"
FRAMEWORK = SCRIPT.parent
DATE = "2026-12-10"


def custom_config():
    return {
        "configVersion": 1, "formatVersion": "daily-review-v1",
        "paths": {
            "memoryRoot": "knowledge/memory", "worklogRoot": "notes/logs",
            "worklogIndex": "notes/logs/INDEX.md",
            "formalIndexes": ["knowledge/INDEX.md"],
        },
    }


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pm-package-")
        self.root = Path(self.tmp) / "new-project"
        self.root.mkdir(parents=True)
        self.scratch = Path(self.tmp) / "scratch"
        self.scratch.mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *map(str, args)],
            capture_output=True, text=True, encoding="utf-8", errors="replace")

    def copy_package(self, name):
        dest = self.scratch / name
        shutil.copytree(FRAMEWORK, dest,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        return dest

    def write(self, rel, text):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        return p

    def snapshot(self):
        return {p.relative_to(self.root).as_posix(): p.read_bytes()
                for p in sorted(self.root.rglob("*")) if p.is_file()}

    def test_verify_package_ok(self):
        r = self.run_cli("verify-package")
        self.assertEqual(r.returncode, 0, r.stderr)
        obj = json.loads(r.stdout)
        self.assertTrue(obj["ok"])
        self.assertEqual(obj["frameworkVersion"], "1.1.0")
        self.assertGreaterEqual(obj["files"], 10)

    def test_verify_package_detects_missing_manifest(self):
        pkg = self.copy_package("no-manifest")
        (pkg / "MANIFEST.sha256").unlink()
        self.assertEqual(self.run_cli("verify-package", "--package-dir", pkg).returncode, 4)

    def test_verify_package_detects_tampered_file(self):
        pkg = self.copy_package("tampered")
        (pkg / "docs" / "SPEC.md").write_text("# tampered\n", encoding="utf-8")
        self.assertEqual(self.run_cli("verify-package", "--package-dir", pkg).returncode, 4)

    def test_verify_package_detects_missing_file(self):
        pkg = self.copy_package("no-version")
        (pkg / "VERSION").unlink()
        self.assertEqual(self.run_cli("verify-package", "--package-dir", pkg).returncode, 4)

    def test_verify_package_detects_unregistered_file(self):
        pkg = self.copy_package("extra")
        (pkg / "extra.md").write_text("# not in manifest\n", encoding="utf-8")
        self.assertEqual(self.run_cli("verify-package", "--package-dir", pkg).returncode, 4)

    def test_init_dry_run_writes_nothing(self):
        r = self.run_cli("init", "--repo-root", self.root, "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        obj = json.loads(r.stdout)
        self.assertTrue(obj["dryRun"])
        self.assertTrue(obj["create"])
        self.assertEqual(list(self.root.rglob("*")), [])

    def test_init_creates_skeleton_and_is_idempotent(self):
        r = self.run_cli("init", "--repo-root", self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        obj = json.loads(r.stdout)
        self.assertFalse(obj["dryRun"])
        self.assertEqual(obj["configSource"], "project-memory.json")
        for rel in ("project-memory.json", "memory/RULES.md",
                    "memory/templates/daily-review.md", "logs/INDEX.md",
                    "memory/INDEX.md", "memory/STATUS.md", "memory/AI_POLICY.md"):
            self.assertTrue((self.root / rel).is_file(), rel)
        for rel in ("memory/pending", "memory/staging", "memory/reviewed",
                    "memory/.runtime", "logs"):
            self.assertTrue((self.root / rel).is_dir(), rel)
        self.assertIn("memory/.runtime/", (self.root / ".gitignore").read_text(encoding="utf-8"))
        self.assertIn("daily-review-v2",
                      (self.root / "memory/templates/daily-review.md").read_text(encoding="utf-8"))
        self.assertFalse((self.root / ("logs/%s.md" % DATE)).exists())

        before = self.snapshot()
        second = self.run_cli("init", "--repo-root", self.root)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(json.loads(second.stdout)["create"])

    def test_init_does_not_overwrite_existing_data(self):
        self.write("project-memory.json", json.dumps(custom_config(), indent=2) + "\n")
        self.write("knowledge/memory/RULES.md", "# 项目自有规则，不得覆盖\n")
        self.write("knowledge/memory/reviewed/2026-01-01.md", "sentinel archive\n")
        r = self.run_cli("init", "--repo-root", self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.root / "knowledge/memory/RULES.md").read_text(encoding="utf-8"),
                         "# 项目自有规则，不得覆盖\n")
        self.assertEqual((self.root / "knowledge/memory/reviewed/2026-01-01.md").read_text(
            encoding="utf-8"), "sentinel archive\n")
        self.assertEqual(json.loads((self.root / "project-memory.json").read_text(
            encoding="utf-8")), custom_config())
        self.assertTrue((self.root / "knowledge/memory/pending").is_dir())
        self.assertTrue((self.root / "knowledge/INDEX.md").is_file())

    def test_init_then_validate_and_prepare(self):
        self.assertEqual(self.run_cli("init", "--repo-root", self.root).returncode, 0)
        self.write("logs/%s.md" % DATE, "## 09:32 - init 后的首条日志\n")
        v = self.run_cli("validate-config", "--repo-root", self.root)
        self.assertEqual(v.returncode, 0, v.stderr)
        self.assertEqual(json.loads(v.stdout)["review"]["mode"], "human_required")
        p = self.run_cli("prepare", "--repo-root", self.root, "--date", DATE)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("memory/RULES.md", p.stdout)
        self.assertIn("logs/%s.md" % DATE, p.stdout)
        self.assertNotIn("doc/memory/", p.stdout)

    def test_init_refuses_incomplete_package(self):
        pkg = self.copy_package("broken")
        (pkg / "MANIFEST.sha256").unlink()
        r = self.run_cli("init", "--repo-root", self.root, "--package-dir", pkg)
        self.assertEqual(r.returncode, 4)
        self.assertEqual(list(self.root.rglob("*")), [])

    def test_config_rejects_incompatible_framework_version(self):
        data = custom_config()
        data["frameworkVersion"] = "9.9.9"
        self.write("project-memory.json", json.dumps(data, indent=2) + "\n")
        r = self.run_cli("validate-config", "--repo-root", self.root)
        self.assertEqual(r.returncode, 3)
        self.assertIn("frameworkVersion", r.stderr)
        self.assertIn("9.9.9", r.stderr)

    def test_init_custom_config_uses_project_layout(self):
        self.write("project-memory.json", json.dumps(custom_config(), indent=2) + "\n")
        r = self.run_cli("init", "--repo-root", self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("knowledge/memory/.runtime/",
                      (self.root / ".gitignore").read_text(encoding="utf-8"))
        self.assertFalse((self.root / "memory").exists())


if __name__ == "__main__":
    unittest.main()
