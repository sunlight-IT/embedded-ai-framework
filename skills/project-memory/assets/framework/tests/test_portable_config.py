# -*- coding: utf-8 -*-
"""阶段 A：项目配置与跨目录布局可移植性测试（只用临时仓库夹具）。"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve()
SCRIPT = HERE.parents[1] / "project_memory.py"
sys.path.insert(0, str(SCRIPT.parent))
import project_memory as pm  # noqa: E402

DATE = "2026-12-08"
ZERO = "sha256:" + "0" * 64
CONFIG_NAME = "project-memory.json"
FOREIGN_SOURCE = "notes/logs/%s.md" % DATE


def base_config():
    return {
        "configVersion": 1,
        "formatVersion": "daily-review-v1",
        "paths": {
            "memoryRoot": "knowledge/memory",
            "worklogRoot": "notes/logs",
            "worklogIndex": "notes/logs/INDEX.md",
            "formalIndexes": ["knowledge/INDEX.md"],
            "projectRules": "knowledge/memory/rules.md",
            "candidateTemplate": "knowledge/memory/templates/daily-review.md",
        },
    }


def candidate_text(date, ctx_hash, source, note="不同目录布局下的候选格式互操作。"):
    text = "\n".join([
        "# 每日记忆整理：%s" % date,
        "- 格式版本：daily-review-v1",
        "- 候选 ID：daily-%s" % date,
        "- 修订号：1",
        "- 前一版本：-",
        "- 取代候选：-",
        "- 来源日期：%s" % date,
        "- 上下文摘要：%s" % ctx_hash,
        "- 候选内容摘要：%s" % ZERO,
        "- 文件状态：pending",
        "- 替换确认：pending",
        "- 替换确认人：-",
        "- 替换确认时间：-",
        "- 替换确认字符串：-",
        "- 替换拒绝原因：-",
        "",
        "## 条目 MEM-%s-01" % date,
        "- 条目状态：proposed",
        "- 分类：问题经验",
        "- 适用范围：跨布局 fixture（仅测试）",
        "- 证据状态：主机测试",
        "- 来源：[`%s`](../../%s)" % (source, source.split("/", 1)[-1]),
        "- 建议正式落点：`knowledge/notes.md` §1",
        "- 与现有知识关系：新增",
        "",
        "### 候选总结",
        note,
        "",
        "### 注意事项",
        "无。",
        "",
        "### 处置记录",
        "- 决定：pending",
        "- 确认人：-",
        "- 确认时间：-",
        "- 确认字符串：-",
        "- 正式落点：-",
        "- 处置说明：-",
        "",
    ])
    cand_hash = pm.content_hash(text)
    text = text.replace("- 候选内容摘要：" + ZERO, "- 候选内容摘要：" + cand_hash)
    return text, cand_hash


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pm-portable-")
        self.root = Path(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, rel, text):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        return p

    def write_config(self, data, name=CONFIG_NAME):
        return self.write(name, json.dumps(data, ensure_ascii=False, indent=2) + "\n")

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *map(str, args)],
            capture_output=True, text=True, encoding="utf-8", errors="replace")

    def validate_config(self, *extra):
        return self.run_cli("validate-config", "--repo-root", self.root, *extra)

    def legacy_fixture(self):
        self.write("doc/INDEX.md", "# 索引\n")
        self.write("doc/worklog/INDEX.md", "# 工作日志索引\n")
        self.write("doc/worklog/%s.md" % DATE, "## 09:50 - legacy 布局\n")
        self.write("doc/memory/RULES.md", "# 规则\n")
        self.write("doc/memory/templates/daily-review.md", "# 模板\n")

    def foreign_fixture(self):
        self.write("knowledge/INDEX.md", "# 知识索引\n")
        self.write("knowledge/memory/rules.md", "# 项目规则\n")
        self.write("knowledge/memory/templates/daily-review.md", "# 候选模板\n")
        self.write("notes/logs/INDEX.md", "# 日志索引\n")
        self.write(FOREIGN_SOURCE, "## 09:50 - foreign 布局\n")
        return self.write_config(base_config(), "configs/memory.json")


class ValidateConfigTests(Base):
    def test_minimal_config_is_normalized_with_safe_defaults(self):
        data = base_config()
        del data["paths"]["projectRules"]
        del data["paths"]["candidateTemplate"]
        self.write_config(data)
        r = self.validate_config()
        self.assertEqual(r.returncode, 0, r.stderr)
        obj = json.loads(r.stdout)
        self.assertEqual(obj["configVersion"], 1)
        self.assertEqual(obj["configSource"], CONFIG_NAME)
        self.assertFalse(obj["legacyMode"])
        self.assertEqual(obj["paths"]["projectRules"], "knowledge/memory/RULES.md")
        self.assertEqual(obj["paths"]["candidateTemplate"],
                         "knowledge/memory/templates/daily-review.md")
        self.assertEqual(obj["review"], {
            "mode": "human_required", "noLogBehavior": "silent",
            "allowFormalKnowledgeUpdate": False, "allowFirmwareChanges": False,
            "allowGitCommit": False,
        })
        self.assertEqual(obj["schedule"],
                         {"timezone": "UTC", "time": "21:00", "owner": "harness"})

    def test_full_config_round_trips(self):
        data = base_config()
        data["frameworkVersion"] = "1.0.0"
        data["paths"].update({"aiPolicy": "knowledge/policy.md",
                              "memoryIndex": "knowledge/memory/INDEX.md",
                              "status": "knowledge/memory/STATUS.md"})
        data["review"] = {"mode": "ai_then_human", "noLogBehavior": "report",
                          "allowFormalKnowledgeUpdate": True}
        data["schedule"] = {"timezone": "Asia/Shanghai", "time": "21:00", "owner": "harness"}
        self.write_config(data)
        r = self.validate_config()
        self.assertEqual(r.returncode, 0, r.stderr)
        obj = json.loads(r.stdout)
        self.assertEqual(obj["review"]["mode"], "ai_then_human")
        self.assertEqual(obj["review"]["allowFirmwareChanges"], False)
        self.assertEqual(obj["paths"]["aiPolicy"], "knowledge/policy.md")

    def test_unknown_fields_are_rejected(self):
        cases = [
            lambda d: d.update({"unexpected": 1}),
            lambda d: d["paths"].update({"unexpected": "x.md"}),
            lambda d: d.update({"review": {"unexpected": True}}),
            lambda d: d.update({"schedule": {"unexpected": "daily"}}),
        ]
        for mutate in cases:
            with self.subTest(mutate=mutate):
                data = base_config()
                mutate(data)
                self.write_config(data)
                self.assertEqual(self.validate_config().returncode, 3)

    def test_version_and_format_are_enforced(self):
        for value in (2, "1", True, None):
            with self.subTest(configVersion=value):
                data = base_config()
                data["configVersion"] = value
                self.write_config(data)
                self.assertEqual(self.validate_config().returncode, 3)
        data = base_config()
        data["formatVersion"] = "daily-review-v2"
        self.write_config(data)
        self.assertEqual(self.validate_config().returncode, 0)
        data["formatVersion"] = "daily-review-v9"
        self.write_config(data)
        self.assertEqual(self.validate_config().returncode, 3)

    def test_invalid_paths_are_rejected(self):
        invalid = ["../outside", "/absolute", "C:/windows", r"\\server\share",
                   "a/../b", "a//b", "./rel", "", "doc/"]
        for value in invalid:
            with self.subTest(path=value):
                data = base_config()
                data["paths"]["memoryRoot"] = value
                self.write_config(data)
                self.assertEqual(self.validate_config().returncode, 3)
        data = base_config()
        data["paths"]["formalIndexes"] = ["../outside.md"]
        self.write_config(data)
        self.assertEqual(self.validate_config().returncode, 3)

    def test_config_path_must_stay_inside_repo(self):
        outside = Path(tempfile.mkdtemp(prefix="pm-outside-config-"))
        try:
            cfg = outside / "external.json"
            cfg.write_text(json.dumps(base_config()), encoding="utf-8")
            r = self.validate_config("--config", cfg)
            self.assertEqual(r.returncode, 3, r.stderr)
        finally:
            shutil.rmtree(outside, ignore_errors=True)

    def test_symlink_escape_is_rejected(self):
        outside = Path(tempfile.mkdtemp(prefix="pm-outside-link-"))
        try:
            link = self.root / "knowledge" / "escape"
            link.parent.mkdir(parents=True, exist_ok=True)
            try:
                link.symlink_to(outside, target_is_directory=True)
            except OSError as exc:
                self.skipTest("symlink unavailable: %s" % exc)
            data = base_config()
            data["paths"]["memoryRoot"] = "knowledge/escape"
            self.write_config(data)
            self.assertEqual(self.validate_config().returncode, 3)
        finally:
            shutil.rmtree(outside, ignore_errors=True)

    def test_review_and_schedule_validation(self):
        cases = [
            lambda d: d.update({"review": {"mode": "auto"}}),
            lambda d: d.update({"review": {"noLogBehavior": "ignore"}}),
            lambda d: d.update({"review": {"allowGitCommit": 1}}),
            lambda d: d.update({"review": {"allowFirmwareChanges": "yes"}}),
            lambda d: d.update({"schedule": {"time": "25:00"}}),
            lambda d: d.update({"schedule": {"timezone": ""}}),
            lambda d: d["paths"].update({"formalIndexes": "knowledge/INDEX.md"}),
        ]
        for mutate in cases:
            with self.subTest(mutate=mutate):
                data = base_config()
                mutate(data)
                self.write_config(data)
                self.assertEqual(self.validate_config().returncode, 3)

    def test_missing_config_is_reported_not_silently_legacy(self):
        self.assertEqual(self.validate_config().returncode, 2)
        self.assertEqual(self.validate_config("--config", "missing.json").returncode, 2)
        r = self.run_cli("prepare", "--repo-root", self.root, "--date", DATE,
                         "--config", "missing.json")
        self.assertEqual(r.returncode, 2)

    def test_broken_json_is_reported(self):
        self.write(CONFIG_NAME, "{not json")
        self.assertEqual(self.validate_config().returncode, 3)


class LegacyCompatibilityTests(Base):
    def test_root_config_is_byte_identical_to_builtin_legacy(self):
        self.legacy_fixture()
        legacy = self.run_cli("prepare", "--repo-root", self.root, "--date", DATE)
        self.assertEqual(legacy.returncode, 0, legacy.stderr)
        self.assertIn("[deprecated]", legacy.stderr)

        data = {
            "configVersion": 1, "formatVersion": "daily-review-v1",
            "paths": {
                "memoryRoot": "doc/memory", "worklogRoot": "doc/worklog",
                "worklogIndex": "doc/worklog/INDEX.md",
                "formalIndexes": ["doc/INDEX.md"],
                "projectRules": "doc/memory/RULES.md",
                "candidateTemplate": "doc/memory/templates/daily-review.md",
            },
        }
        self.write_config(data)
        configured = self.run_cli("prepare", "--repo-root", self.root, "--date", DATE)
        self.assertEqual(configured.returncode, 0, configured.stderr)
        self.assertEqual(configured.stdout, legacy.stdout)
        self.assertNotIn("[deprecated]", configured.stderr)

    def test_legacy_mode_status_still_works(self):
        self.legacy_fixture()
        r = self.run_cli("status", "--repo-root", self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIsNone(json.loads(r.stdout)["active"])
        self.assertIn("[deprecated]", r.stderr)

    def test_explicit_config_overrides_root_config(self):
        self.legacy_fixture()
        self.write_config({"configVersion": 1, "formatVersion": "daily-review-v1",
                           "paths": {"memoryRoot": "doc/memory",
                                     "worklogRoot": "doc/worklog",
                                     "worklogIndex": "doc/worklog/INDEX.md",
                                     "formalIndexes": ["doc/INDEX.md"]}})
        self.write("knowledge/INDEX.md", "# 另一布局\n")
        self.write("knowledge/memory/RULES.md", "# 另一规则\n")
        self.write("knowledge/memory/templates/daily-review.md", "# 另一模板\n")
        self.write("notes/logs/INDEX.md", "# 另一日志索引\n")
        self.write(FOREIGN_SOURCE, "## 09:50 - foreign\n")
        self.write_config(base_config(), "configs/alt.json")
        r = self.run_cli("prepare", "--repo-root", self.root, "--date", DATE,
                         "--config", "configs/alt.json")
        self.assertEqual(r.returncode, 0, r.stderr)
        raw, paths, _ = pm.parse_context(r.stdout)
        self.assertIn("knowledge/memory/rules.md", paths)
        self.assertNotIn("doc/memory/RULES.md", paths)


class PortableLayoutTests(Base):
    def setUp(self):
        super().setUp()
        self.cfg_rel = "configs/memory.json"
        self.cfg = self.foreign_fixture()

    def prepare(self, *extra):
        work = self.root / "knowledge/memory/.runtime/work"
        work.mkdir(parents=True, exist_ok=True)
        ctx = work / (DATE + ".context.md")
        if ctx.exists():
            ctx.unlink()
        r = self.run_cli("prepare", "--repo-root", self.root, "--config", self.cfg_rel,
                         "--date", DATE, "--output", ctx, *extra)
        self.assertEqual(r.returncode, 0, r.stderr)
        raw, paths, _ = pm.parse_context(ctx.read_text(encoding="utf-8"))
        return ctx, pm.sha(raw), paths

    def pair(self, ctx_path, ctx_hash, note=None, directory=None):
        work = Path(directory) if directory else self.root / "knowledge/memory/.runtime/work"
        work.mkdir(parents=True, exist_ok=True)
        cand = work / (DATE + ".md")
        text, cand_hash = candidate_text(DATE, ctx_hash, FOREIGN_SOURCE,
                                         note or "不同目录布局下的候选格式互操作。")
        with open(cand, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        ctx = work / (DATE + ".context.md")
        if ctx.resolve() != Path(ctx_path).resolve():
            shutil.copy2(ctx_path, ctx)
        confirm = pm.expected_confirm(DATE, 1, ctx_hash, cand_hash)
        return cand, ctx, confirm

    def check(self, cand, ctx):
        return self.run_cli("check", "--repo-root", self.root, "--config", self.cfg_rel,
                            "--context", ctx, cand)

    def test_full_flow_in_foreign_layout(self):
        r = self.validate_config("--config", self.cfg_rel)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["configSource"], self.cfg_rel)

        ctx_path, ctx_hash, paths = self.prepare()
        self.assertEqual(set(paths), {
            "knowledge/INDEX.md", "knowledge/memory/rules.md",
            "knowledge/memory/templates/daily-review.md",
            "notes/logs/INDEX.md", FOREIGN_SOURCE,
        })
        self.assertFalse(any(p.startswith("doc/") for p in paths))

        cand, ctx, confirm = self.pair(ctx_path, ctx_hash)
        self.assertEqual(self.check(cand, ctx).returncode, 0)
        other, other_ctx, _ = self.pair(
            ctx_path, ctx_hash, note="第二个 harness 生成的独立候选正文。",
            directory=self.root / "knowledge/memory/.runtime/work2")
        self.assertEqual(self.check(other, other_ctx).returncode, 0)

        published = self.run_cli("publish", "--repo-root", self.root,
                                 "--config", self.cfg_rel,
                                 "--candidate", cand, "--context", ctx)
        self.assertEqual(published.returncode, 0, published.stderr)
        status = json.loads(self.run_cli("status", "--repo-root", self.root,
                                         "--config", self.cfg_rel).stdout)
        self.assertTrue(status["active"]["path"].startswith("knowledge/memory/pending/"))
        self.assertEqual(status["journals"], [])
        active_cand = self.root / status["active"]["path"]
        self.assertEqual(self.check(active_cand,
                                    active_cand.parent / (DATE + ".context.md")).returncode, 0)

        pointer = self.root / "knowledge/memory/.runtime/active.json"
        pointer.unlink()
        recovered = self.run_cli("recover", "--repo-root", self.root,
                                 "--config", self.cfg_rel)
        self.assertEqual(recovered.returncode, 0, recovered.stderr)
        self.assertEqual(self.check(active_cand,
                                    active_cand.parent / (DATE + ".context.md")).returncode, 0)

        text = active_cand.read_text(encoding="utf-8")
        text = (text.replace("- 条目状态：proposed", "- 条目状态：accepted")
                    .replace("- 决定：pending", "- 决定：accepted")
                    .replace("- 确认人：-", "- 确认人：tester")
                    .replace("- 确认时间：-", "- 确认时间：2026-12-10T10:00:00+08:00")
                    .replace("- 确认字符串：-", "- 确认字符串：" + confirm)
                    .replace("- 正式落点：-", "- 正式落点：knowledge/notes.md §1")
                    .replace("- 处置说明：-", "- 处置说明：证据复核通过"))
        with open(active_cand, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)

        archived = self.run_cli("archive", "--repo-root", self.root,
                                "--config", self.cfg_rel)
        self.assertEqual(archived.returncode, 0, archived.stderr)
        reviewed = self.root / "knowledge/memory/reviewed" / (DATE + ".md")
        self.assertEqual(self.check(reviewed,
                                    reviewed.parent / (DATE + ".context.md")).returncode, 0)
        final = json.loads(self.run_cli("status", "--repo-root", self.root,
                                        "--config", self.cfg_rel).stdout)
        self.assertIsNone(final["active"])
        self.assertEqual(final["journals"], [])
        self.assertFalse((self.root / "doc/memory/pending").exists())

    def test_root_autoload_config_without_explicit_flag(self):
        self.write_config(base_config())
        r = self.run_cli("prepare", "--repo-root", self.root, "--date", DATE)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("[deprecated]", r.stderr)
        _, paths, _ = pm.parse_context(r.stdout)
        self.assertIn("knowledge/memory/rules.md", paths)

    def test_include_is_config_relative_and_deterministic(self):
        self.write("knowledge/extra.md", "# 额外证据\n")
        ctx_path, _, paths = self.prepare("--include", "knowledge/extra.md")
        self.assertIn("knowledge/extra.md", paths)
        second = self.run_cli("prepare", "--repo-root", self.root,
                              "--config", self.cfg_rel, "--date", DATE,
                              "--include", "knowledge/extra.md")
        first = self.run_cli("prepare", "--repo-root", self.root,
                             "--config", self.cfg_rel, "--date", DATE,
                             "--include", "knowledge/extra.md")
        self.assertEqual(first.stdout, second.stdout)


if __name__ == "__main__":
    unittest.main()
