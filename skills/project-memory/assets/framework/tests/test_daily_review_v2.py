# -*- coding: utf-8 -*-
"""daily-review-v2: target snapshots, registry, body-block and prepare checks."""
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve()
SCRIPT = HERE.parents[1] / "project_memory.py"
DATE = "2026-12-17"
_spec = importlib.util.spec_from_file_location("pm_v2_under_test", str(SCRIPT))
pm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pm)


class DailyReviewV2Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pm-v2-")
        self.root = Path(self.tmp) / "repo"
        self.root.mkdir()
        cfg = {
            "configVersion": 1, "frameworkVersion": "1.1.0",
            "formatVersion": "daily-review-v2",
            "paths": {
                "memoryRoot": "doc/memory", "worklogRoot": "doc/worklog",
                "worklogIndex": "doc/worklog/INDEX.md",
                "formalIndexes": ["doc/INDEX.md"],
                "projectRules": "doc/memory/RULES.md",
                "candidateTemplate": "doc/memory/templates/daily-review.md",
                "memoryIndex": "doc/memory/INDEX.md",
                "status": "doc/memory/STATUS.md",
            },
            "review": {"mode": "ai_authorized", "noLogBehavior": "silent"},
        }
        self.write("project-memory.json", json.dumps(cfg, ensure_ascii=False))
        self.write("doc/INDEX.md", "# index\n\n大索引正文不应进入 v2 上下文。\n")
        self.write("doc/memory/RULES.md", "# rules\n")
        self.write("doc/memory/templates/daily-review.md", "# template\n")
        self.write("doc/memory/INDEX.md",
                   "# memory index\n\n## 主题路由注册表（常驻知识）\n\n"
                   "| 子系统 | 常驻文档 | 关键词 / 症状 | 适用范围 |\n"
                   "| --- | --- | --- | --- |\n"
                   "| uart | `doc/knowledge/uart.md` | 串口 | 当前工程 |\n\n"
                   "## 导航说明\n")
        self.knowledge = (
            "# UART 常驻知识\n\n"
            "## 当前结论 {#current}\n当前结论文字。\n\n"
            "## 陷阱与问题 {#pitfalls}\n### 子项\n陷阱正文。\n\n"
            "## 历史 {#history}\n- 历史链接\n")
        self.write("doc/knowledge/uart.md", self.knowledge)
        self.write("doc/worklog/INDEX.md", "# worklog index\n")
        self.write("doc/worklog/%s.md" % DATE,
                   "# 2026-12-17 工作日志\n\n## 10:00 - t\n- Goal: x\n"
                   "- 知识：`doc/knowledge/uart.md#pitfalls`\n")
        self.ctx = "doc/memory/.runtime/work/%s.context.md" % DATE
        self.cand = "doc/memory/.runtime/work/%s.md" % DATE

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, rel, text):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        return p

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *map(str, args)],
            capture_output=True, text=True, encoding="utf-8", errors="replace")

    def context_hash(self, ctx_text):
        lines = ctx_text.split("\n")
        end = next(i for i in range(len(lines) - 1, -1, -1) if lines[i].strip() == pm.END)
        start = next(i for i in range(end - 1, -1, -1) if lines[i].strip() == pm.BEGIN)
        raw = ("\n".join(lines[start + 1:end]).rstrip("\n") + "\n").encode("utf-8")
        return pm.sha(raw)

    def prepare(self, *extra):
        p = self.write(self.ctx, "") if not (self.root / self.ctx).exists() else (self.root / self.ctx)
        if p.exists():
            p.unlink()
        r = self.run_cli("prepare", "--repo-root", self.root, "--date", DATE,
                         "--output", self.root / self.ctx, *extra)
        self.assertEqual(r.returncode, 0, r.stderr)
        return (self.root / self.ctx).read_text(encoding="utf-8")

    def make_candidate(self, ctx_hash, *, target="doc/knowledge/uart.md#pitfalls",
                       snapshot=None, relation="修正", body=None, new_kind="无",
                       item_status="proposed", decision="pending"):
        if snapshot is None:
            snapshot = pm.sha(pm.extract_section(self.knowledge, "pitfalls").encode("utf-8"))
        if body is None:
            body = "<!-- mem:MEM-%s-01 -->\n新正文。" % DATE
        text = (
            "# 每日记忆整理：%s\n"
            "- 格式版本：daily-review-v2\n"
            "- 候选 ID：daily-%s\n"
            "- 修订号：1\n"
            "- 前一版本：-\n"
            "- 取代候选：-\n"
            "- 来源日期：%s\n"
            "- 上下文摘要：%s\n"
            "- 候选内容摘要：sha256:%s\n"
            "- 文件状态：pending\n"
            "- 替换确认：pending\n"
            "- 替换确认人：-\n"
            "- 替换确认时间：-\n"
            "- 替换确认字符串：-\n"
            "- 替换拒绝原因：-\n\n"
            "## 条目 MEM-%s-01\n"
            "- 条目状态：%s\n"
            "- 分类：技术知识\n"
            "- 适用范围：当前工程\n"
            "- 证据状态：源码分析\n"
            "- 来源：[`doc/worklog/%s.md`](../../../../worklog/%s.md)（10:00 条目）\n"
            "- 关系：%s\n"
            "- 目标：`%s`\n"
            "- 目标快照：%s\n"
            "- 新建：%s\n\n"
            "### 正文块\n%s\n\n"
            "### 处置记录\n"
            "- 决定：%s\n"
            "- 确认人：-\n"
            "- 确认时间：-\n"
            "- 确认字符串：-\n"
            "- 正式落点：-\n"
            "- 处置说明：-\n"
        ) % (DATE, DATE, DATE, ctx_hash, "0" * 64, DATE, item_status, DATE, DATE,
             relation, target, snapshot, new_kind, body, decision)
        h = pm.content_hash(text)
        text = text.replace("sha256:" + "0" * 64, h, 1)
        return text

    def write_candidate(self, text):
        p = self.root / self.cand
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")
        return p

    def check(self, ctx_hash):
        r = self.run_cli("check", "--repo-root", self.root,
                         "--context", self.root / self.ctx, self.root / self.cand)
        return r

    def test_prepare_v2_emits_target_snapshot_and_hides_indexes(self):
        ctx = self.prepare()
        self.assertIn("- 格式版本：daily-review-v2", ctx)
        self.assertIn("## 目标快照（非证据）", ctx)
        self.assertIn("### 目标：doc/knowledge/uart.md#pitfalls", ctx)
        expected = pm.sha(pm.extract_section(self.knowledge, "pitfalls").encode("utf-8"))
        self.assertIn("- 节哈希：%s" % expected, ctx)
        self.assertIn("v2 仅列清单哈希", ctx)
        self.assertNotIn("大索引正文不应进入 v2 上下文", ctx)
        self.assertIn("doc/INDEX.md", ctx)

    def test_v2_valid_candidate_passes(self):
        ctx = self.prepare()
        ctx_hash = self.context_hash(ctx)
        text = self.make_candidate(ctx_hash)
        self.write_candidate(text)
        r = self.check(ctx_hash)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_v2_duplicate_relation_with_no_body_passes(self):
        ctx = self.prepare()
        text = self.make_candidate(self.context_hash(ctx), relation="重复", body="无")
        self.write_candidate(text)
        r = self.check(self.context_hash(ctx))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_v2_rejects_stale_target_snapshot(self):
        ctx = self.prepare()
        text = self.make_candidate(self.context_hash(ctx), snapshot="sha256:" + "0" * 64)
        self.write_candidate(text)
        r = self.check(self.context_hash(ctx))
        self.assertEqual(r.returncode, 3)
        self.assertIn("MEM-2026-12-17-01", r.stderr)
        self.assertIn("doc/knowledge/uart.md#pitfalls", r.stderr)

    def test_v2_rejects_unregistered_target(self):
        ctx = self.prepare()
        text = self.make_candidate(self.context_hash(ctx))
        self.write_candidate(text)
        index = self.root / "doc/memory/INDEX.md"
        index.write_text("# memory index\n\n## 主题路由注册表（常驻知识）\n\n| 子系统 |\n| --- |\n",
                         encoding="utf-8", newline="\n")
        r = self.check(self.context_hash(ctx))
        self.assertEqual(r.returncode, 3)
        self.assertIn("doc/memory/INDEX.md", r.stderr)
        self.assertIn("doc/knowledge/uart.md", r.stderr)

    def test_v2_rejects_missing_mem_marker_and_duplicate_body(self):
        ctx = self.prepare()
        text = self.make_candidate(self.context_hash(ctx), body="没有标记的正文。")
        self.write_candidate(text)
        r = self.check(self.context_hash(ctx))
        self.assertEqual(r.returncode, 3)
        self.assertIn("MEM-2026-12-17-01", r.stderr)
        text2 = self.make_candidate(self.context_hash(ctx), relation="重复", body="有正文")
        self.write_candidate(text2)
        r2 = self.check(self.context_hash(ctx))
        self.assertEqual(r2.returncode, 3)
        self.assertIn("MEM-2026-12-17-01", r2.stderr)

    def test_v2_rejects_target_document_as_evidence_input(self):
        ctx = self.prepare("--include", "doc/knowledge/uart.md")
        ctx_hash = self.context_hash(ctx)
        text = self.make_candidate(ctx_hash)
        self.write_candidate(text)
        r = self.check(ctx_hash)
        self.assertEqual(r.returncode, 3)
        self.assertIn("doc/knowledge/uart.md", r.stderr)


if __name__ == "__main__":
    unittest.main()
