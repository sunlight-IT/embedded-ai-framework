# -*- coding: utf-8 -*-
"""project_memory.py 离线单元测试（临时仓库夹具，不读写用户现有 pending/日志）。"""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
import re
from pathlib import Path

HERE = Path(__file__).resolve()
SCRIPT = HERE.parents[1] / "project_memory.py"
sys.path.insert(0, str(SCRIPT.parent))
import project_memory as pm  # noqa: E402

DATE = "2026-12-08"
ZERO = "sha256:" + "0" * 64


def render(date, rev, ctx, **over):
    d = dict(date=date, rev=rev, ctx=ctx, cand=ZERO, state="pending", rstate="pending",
             replaces="-", confirmer="-", ctime="-", cstr="-", reason="-", prev="-",
             entry_state="proposed", decision="pending", official="-", disp_note="-",
             entry_confirmer="-", entry_ctime="-", entry_cstr="-",
             no_candidate=False, nc_disp="pending", nc_confirmer="-", nc_ctime="-",
             nc_cstr="-", entry_id="MEM-%s-01" % date,
             source="doc/worklog/2026-12-08.md")
    d.update(over)
    header = "\n".join([
        "# 每日记忆整理：%s" % d["date"],
        "- 格式版本：daily-review-v1",
        "- 候选 ID：daily-%s" % d["date"],
        "- 修订号：%s" % d["rev"],
        "- 前一版本：%s" % d["prev"],
        "- 取代候选：%s" % d["replaces"],
        "- 来源日期：%s" % d["date"],
        "- 上下文摘要：%s" % d["ctx"],
        "- 候选内容摘要：%s" % d["cand"],
        "- 文件状态：%s" % d["state"],
        "- 替换确认：%s" % d["rstate"],
        "- 替换确认人：%s" % d["confirmer"],
        "- 替换确认时间：%s" % d["ctime"],
        "- 替换确认字符串：%s" % d["cstr"],
        "- 替换拒绝原因：%s" % d["reason"],
        "",
    ])
    if d["no_candidate"]:
        body = "\n".join([
            "## 无候选结果",
            "- 结果：none",
            "- 说明：当日记录没有值得进入长期知识的新增/修正内容",
            "- 文件级处置：%s" % d["nc_disp"],
            "- 确认人：%s" % d["nc_confirmer"],
            "- 确认时间：%s" % d["nc_ctime"],
            "- 确认字符串：%s" % d["nc_cstr"],
            "",
        ])
    else:
        body = "\n".join([
            "## 条目 %s" % d["entry_id"],
            "- 条目状态：%s" % d["entry_state"],
            "- 分类：问题经验",
            "- 适用范围：当前工程（STM32H743XIH6，含中文与空格路径）",
            "- 证据状态：目标硬件实测",
            "- 来源：[`%s`](../../%s)" % (d["source"], d["source"].split("/", 1)[-1]),
            "- 建议正式落点：`doc/2026-12-03-rtt-tlm-protocol.md` §11",
            "- 与现有知识关系：新增",
            "",
            "### 候选总结",
            "测试用原子结论：中文、空格与 Unicode 均正常参与摘要。",
            "",
            "### 注意事项",
            "无。",
            "",
            "### 处置记录",
            "- 决定：%s" % d["decision"],
            "- 确认人：%s" % d["entry_confirmer"],
            "- 确认时间：%s" % d["entry_ctime"],
            "- 确认字符串：%s" % d["entry_cstr"],
            "- 正式落点：%s" % d["official"],
            "- 处置说明：%s" % d["disp_note"],
            "",
        ])
    return header + body


def finalize(text, date, rev, ctx_hash, accept_replace=False, confirm_override=None):
    ch = pm.content_hash(text)
    confirm = pm.expected_confirm(date, rev, ctx_hash, ch)
    text = text.replace("- 候选内容摘要：" + ZERO, "- 候选内容摘要：" + ch)
    if accept_replace:
        text = text.replace("- 替换确认字符串：-", "- 替换确认字符串：" + confirm)
    if confirm_override is not None:
        text = text.replace("- 替换确认字符串：" + confirm,
                            "- 替换确认字符串：" + confirm_override)
    return text, ch, confirm


class Fixture:
    def __init__(self, root):
        self.root = Path(root)
        for d in ("doc/worklog", "doc/memory/templates", "doc/memory/pending",
                  "doc/memory/staging", "doc/memory/reviewed", "doc/memory/.runtime/work"):
            (self.root / d).mkdir(parents=True, exist_ok=True)
        (self.root / "doc/INDEX.md").write_text("# 索引\n", encoding="utf-8")
        (self.root / "doc/worklog/INDEX.md").write_text("# 工作日志索引\n", encoding="utf-8")
        (self.root / ("doc/worklog/%s.md" % DATE)).write_text(
            "## 09:50 - 测试条目\n- 内容：中文与空格仓库测试。\n", encoding="utf-8")
        (self.root / "doc/memory/RULES.md").write_text("# 规则\n", encoding="utf-8")
        (self.root / "doc/memory/templates/daily-review.md").write_text("# 模板\n", encoding="utf-8")

    @property
    def work(self):
        return self.root / "doc/memory/.runtime/work"

    def run(self, *args, crash=None):
        env = os.environ.copy()
        env.pop("PROJECT_MEMORY_RECOVERING", None)
        if crash:
            env["PROJECT_MEMORY_CRASH_AT"] = crash
        else:
            env.pop("PROJECT_MEMORY_CRASH_AT", None)
        return subprocess.run(
            [sys.executable, str(SCRIPT), *map(str, args)], env=env,
            capture_output=True, text=True, encoding="utf-8", errors="replace")

    def write(self, path, text):
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        return Path(path)

    def context(self, suffix="", date=DATE, includes=()):
        name = date + suffix + ".context.md"
        p = self.work / name
        if p.exists():
            p.unlink()
        args = ["prepare", "--repo-root", self.root, "--date", date, "--output", p]
        for inc in includes:
            args += ["--include", inc]
        r = self.run(*args)
        assert r.returncode == 0, r.stderr
        raw, paths, _ = pm.parse_context(p.read_text(encoding="utf-8"))
        return p, pm.sha(raw), paths

    def pair(self, text, ctx_path, suffix="", date=DATE, directory=None):
        d = Path(directory) if directory else self.work
        cand = d / (date + suffix + ".md")
        self.write(cand, text)
        ctx = d / (date + suffix + ".context.md")
        if Path(ctx_path).resolve() != ctx.resolve():
            shutil.copy2(ctx_path, ctx)
        return cand, ctx

    def check(self, cand, ctx):
        return self.run("check", "--repo-root", self.root, "--context", ctx, cand)

    def publish(self, cand, ctx, crash=None):
        return self.run("publish", "--repo-root", self.root, "--candidate", cand,
                        "--context", ctx, crash=crash)

    def recover(self):
        return self.run("recover", "--repo-root", self.root)

    def status(self):
        r = self.run("status", "--repo-root", self.root)
        return json.loads(r.stdout)

    def valid_pair(self, **over):
        ctx, ctx_hash, _ = self.context()
        text, ch, confirm = finalize(render(DATE, 1, ctx_hash, **over), DATE, 1, ctx_hash)
        cand, ctx = self.pair(text, ctx)
        return cand, ctx, ch, confirm

    def publish_initial(self):
        cand, ctx, ch, confirm = self.valid_pair()
        r = self.publish(cand, ctx)
        assert r.returncode == 0, r.stderr
        return cand, ctx, ch, confirm

    def staged_pair(self, rstate="accepted", replaces="daily-2026-12-08@1", **over):
        ctx, ctx_hash, _ = self.context(suffix=".r2")
        base = render(DATE, 2, ctx_hash, state="staged", rstate=rstate, replaces=replaces,
                      confirmer="tester", ctime="2026-12-08T20:00:00+08:00", **over)
        text, ch, confirm = finalize(base, DATE, 2, ctx_hash, accept_replace=(rstate != "pending"))
        cand, ctx = self.pair(text, ctx, suffix=".r2",
                              directory=self.root / "doc/memory/staging")
        return cand, ctx, ch, confirm

    def assert_layout(self, expect_active=True, revision=None):
        st = self.status()
        assert st["journals"] == [], "仍有未完成 journal：%s" % st["journals"]
        cands = [p for p in (self.root / "doc/memory/pending").glob("*.md")
                 if not p.name.endswith(".context.md")]
        if not expect_active:
            assert st["active"] is None
            assert cands == [], "回滚后 pending/ 应为空：%s" % cands
            return
        assert st["active"] is not None
        if revision is not None:
            assert st["active"]["revision"] == revision, st["active"]
        p = self.root / st["active"]["path"]
        assert p.is_file(), "active 候选不存在：%s" % p
        assert (p.parent / (p.stem + ".context.md")).is_file(), "配对 context 缺失"
        assert len(cands) == 1, "pending/ 必须只有一个 active 候选：%s" % cands
        assert self.check(p, p.parent / (p.stem + ".context.md")).returncode == 0


class PrepareTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pm-prepare-")
        self.fx = Fixture(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_deterministic_and_sorted_manifest(self):
        p1, h1, paths1 = self.fx.context()
        t1 = p1.read_text(encoding="utf-8")
        p2, h2, paths2 = self.fx.context()
        self.assertEqual(t1, p2.read_text(encoding="utf-8"))
        self.assertEqual(h1, h2)
        self.assertEqual(paths1, sorted(paths1, key=lambda x: x.encode("utf-8")))

    def test_include_order_and_unicode_path(self):
        extra = self.fx.root / "doc/memory/STATUS.md"
        self.fx.write(extra, "# 状态\n")
        _, _, paths = self.fx.context(includes=["doc/memory/STATUS.md"])
        self.assertIn("doc/memory/STATUS.md", paths)
        self.assertEqual(paths, sorted(paths, key=lambda x: x.encode("utf-8")))

    def test_no_log_exits_2(self):
        r = self.fx.run("prepare", "--repo-root", self.fx.root, "--date", "2026-12-09")
        self.assertEqual(r.returncode, 2)

    def test_bad_date_exits_2(self):
        r = self.fx.run("prepare", "--repo-root", self.fx.root, "--date", "2026-1-1")
        self.assertEqual(r.returncode, 2)

    def test_output_exists_exits_4(self):
        p, _, _ = self.fx.context()
        r = self.fx.run("prepare", "--repo-root", self.fx.root, "--date", DATE, "--output", p)
        self.assertEqual(r.returncode, 4)

    def test_absolute_include_rejected(self):
        r = self.fx.run("prepare", "--repo-root", self.fx.root, "--date", DATE,
                        "--include", "/etc/passwd")
        self.assertEqual(r.returncode, 3)

    def test_traversal_include_rejected(self):
        r = self.fx.run("prepare", "--repo-root", self.fx.root, "--date", DATE,
                        "--include", "doc/../../etc/passwd")
        self.assertEqual(r.returncode, 3)

    def test_parse_context_uses_final_manifest_after_embedded_example(self):
        text = "\n".join([
            "# Context",
            "Example embedded in source:",
            pm.BEGIN,
            "memory-context-v1",
            "source-date=2000-01-01",
            "format-version=daily-review-v1",
            "example.md\t" + ZERO,
            pm.END,
            pm.BEGIN,
            "memory-context-v1",
            "source-date=" + DATE,
            "format-version=daily-review-v1",
            "doc/worklog/" + DATE + ".md\t" + ZERO,
            pm.END,
            "",
        ])
        raw, paths, date = pm.parse_context(text)
        self.assertEqual(date, DATE)
        self.assertEqual(paths, ["doc/worklog/" + DATE + ".md"])
        self.assertEqual(raw, pm.manifest_bytes(DATE, [(paths[0], ZERO)]))


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pm-check-")
        self.fx = Fixture(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_valid_candidate(self):
        cand, ctx, _, _ = self.fx.valid_pair()
        self.assertEqual(self.fx.check(cand, ctx).returncode, 0)

    def test_evidence_enum_with_slash_and_multi_value(self):
        # 枚举值「用户/日志报告」本身含 '/'；多项并列用 '、'，不得把 '/' 当分隔符。
        ctx, ctx_hash, _ = self.fx.context()
        text = render(DATE, 1, ctx_hash).replace(
            "- 证据状态：目标硬件实测", "- 证据状态：用户/日志报告、主机测试、烧录验证")
        text, _, _ = finalize(text, DATE, 1, ctx_hash)
        cand, ctx = self.fx.pair(text, ctx)
        self.assertEqual(self.fx.check(cand, ctx).returncode, 0)

    def test_evidence_enum_single_slash_value(self):
        ctx, ctx_hash, _ = self.fx.context()
        text = render(DATE, 1, ctx_hash).replace(
            "- 证据状态：目标硬件实测", "- 证据状态：用户/日志报告")
        text, _, _ = finalize(text, DATE, 1, ctx_hash)
        cand, ctx = self.fx.pair(text, ctx)
        self.assertEqual(self.fx.check(cand, ctx).returncode, 0)

    def test_valid_no_candidate(self):
        ctx, ctx_hash, _ = self.fx.context()
        text, _, _ = finalize(render(DATE, 1, ctx_hash, no_candidate=True), DATE, 1, ctx_hash)
        cand, ctx = self.fx.pair(text, ctx)
        self.assertEqual(self.fx.check(cand, ctx).returncode, 0)

    def test_no_candidate_reviewed(self):
        ctx, ctx_hash, _ = self.fx.context()
        text, _, confirm = finalize(
            render(DATE, 1, ctx_hash, no_candidate=True, state="reviewed", nc_disp="reviewed",
                   nc_confirmer="tester", nc_ctime="2026-12-08T20:00:00+08:00"),
            DATE, 1, ctx_hash)
        text = text.replace("- 确认字符串：-", "- 确认字符串：" + confirm)
        cand, ctx = self.fx.pair(text, ctx)
        self.assertEqual(self.fx.check(cand, ctx).returncode, 0)

    def test_missing_required_field(self):
        cand, ctx, _, _ = self.fx.valid_pair()
        text = cand.read_text(encoding="utf-8").replace("- 适用范围：当前工程（STM32H743XIH6，含中文与空格路径）", "- 适用范围：-")
        self.fx.write(cand, text)
        self.assertEqual(self.fx.check(cand, ctx).returncode, 3)

    def test_duplicate_entry_id(self):
        cand, ctx, ch, confirm = self.fx.valid_pair()
        text = cand.read_text(encoding="utf-8")
        block = text[text.index("## 条目 "):]
        text2 = text + "\n" + block
        text2 = text2.replace("- 候选内容摘要：" + ch, "- 候选内容摘要：" + pm.content_hash(text2))
        self.fx.write(cand, text2)
        self.assertEqual(self.fx.check(cand, ctx).returncode, 3)

    def test_bad_candidate_hash(self):
        cand, ctx, ch, _ = self.fx.valid_pair()
        self.fx.write(cand, cand.read_text(encoding="utf-8").replace(ch, ZERO))
        self.assertEqual(self.fx.check(cand, ctx).returncode, 3)

    def test_context_hash_mismatch(self):
        cand, ctx, _, _ = self.fx.valid_pair()
        import re
        text = cand.read_text(encoding="utf-8")
        text = re.sub(r"- 上下文摘要：sha256:[0-9a-f]{64}", "- 上下文摘要：" + ZERO, text)
        self.fx.write(cand, text)
        self.assertEqual(self.fx.check(cand, ctx).returncode, 3)

    def test_pairing_error(self):
        cand, ctx, _, _ = self.fx.valid_pair()
        wrong = self.fx.work / "wrong.context.md"
        shutil.copy2(ctx, wrong)
        r = self.fx.run("check", "--repo-root", self.fx.root, "--context", wrong, cand)
        self.assertEqual(r.returncode, 3)

    def test_template_path_rejected(self):
        cand, ctx, _, _ = self.fx.valid_pair()
        d = self.fx.root / "doc/memory/templates/examples"
        d.mkdir(parents=True, exist_ok=True)
        c2, x2 = self.fx.pair(cand.read_text(encoding="utf-8"), ctx, directory=d)
        self.assertEqual(self.fx.check(c2, x2).returncode, 3)

    def test_outside_manifest_reference(self):
        cand, ctx, _, _ = self.fx.valid_pair(source="doc/worklog/2026-12-07.md")
        self.assertEqual(self.fx.check(cand, ctx).returncode, 3)

    def test_file_url_rejected(self):
        cand, ctx, _, _ = self.fx.valid_pair()
        self.fx.write(cand, cand.read_text(encoding="utf-8") + "\n见 file://C:/secret\n")
        self.assertEqual(self.fx.check(cand, ctx).returncode, 3)

    def test_summary_stable_across_lifecycle_edits(self):
        cand, ctx, ch, confirm = self.fx.valid_pair()
        text = cand.read_text(encoding="utf-8")
        edited = (text.replace("- 文件状态：pending", "- 文件状态：reviewed")
                      .replace("- 条目状态：proposed", "- 条目状态：accepted")
                      .replace("- 替换确认字符串：-", "- 替换确认字符串：" + confirm)
                      .replace("- 决定：pending", "- 决定：accepted")
                      .replace("- 确认人：-", "- 确认人：tester")
                      .replace("- 确认时间：-", "- 确认时间：2026-12-08T20:00:00+08:00"))
        self.assertEqual(pm.content_hash(text), pm.content_hash(edited))
        self.assertEqual(pm.content_hash(text), ch)

    def test_reviewed_rejects_proposed(self):
        cand, ctx, _, _ = self.fx.valid_pair(state="reviewed")
        self.assertEqual(self.fx.check(cand, ctx).returncode, 3)

    def test_pending_rejects_nonpending_replace(self):
        cand, ctx, _, _ = self.fx.valid_pair(rstate="accepted")
        self.assertEqual(self.fx.check(cand, ctx).returncode, 3)

    def test_reviewed_requires_complete_disposition(self):
        cand, ctx, _, _ = self.fx.valid_pair(state="reviewed", entry_state="accepted",
                                             decision="accepted", official="doc/x.md",
                                             disp_note="已确认")
        self.assertEqual(self.fx.check(cand, ctx).returncode, 3)  # 缺确认人/时间/确认字符串

    def test_reviewed_rejects_confirmation_for_another_candidate(self):
        ctx, ctx_hash, _ = self.fx.context()
        text = render(DATE, 1, ctx_hash, state="reviewed", entry_state="accepted",
                      decision="accepted", entry_confirmer="tester",
                      entry_ctime="2026-12-08T20:00:00+08:00",
                      entry_cstr="daily-2026-12-08@1; context=" + ZERO + "; candidate=" + ZERO,
                      official="doc/example.md", disp_note="approved")
        text, _, _ = finalize(text, DATE, 1, ctx_hash)
        cand, ctx = self.fx.pair(text, ctx)
        self.assertEqual(self.fx.check(cand, ctx).returncode, 3)

    def test_pending_hash_stale(self):
        cand, ctx, ch, confirm = self.fx.valid_pair()
        self.assertEqual(self.fx.publish(cand, ctx).returncode, 0)
        self.fx.write(self.fx.root / "doc/INDEX.md", "# 索引（已变化）\n")
        p = self.fx.root / "doc/memory/pending/2026-12-08.md"
        self.assertEqual(self.fx.check(p, p.parent / "2026-12-08.context.md").returncode, 3)


class ReplaceConfirmTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pm-confirm-")
        self.fx = Fixture(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_staged_accepted_ok(self):
        self.fx.publish_initial()
        cand, ctx, _, _ = self.fx.staged_pair()
        self.assertEqual(self.fx.check(cand, ctx).returncode, 0)

    def test_staged_pending_ok(self):
        self.fx.publish_initial()
        cand, ctx, _, _ = self.fx.staged_pair(rstate="pending")
        self.assertEqual(self.fx.check(cand, ctx).returncode, 0)

    def test_staged_accepted_missing_confirmer(self):
        self.fx.publish_initial()
        cand, ctx, ch, confirm = self.fx.staged_pair()
        self.fx.write(cand, cand.read_text(encoding="utf-8").replace(
            "- 替换确认人：tester", "- 替换确认人：-"))
        self.assertEqual(self.fx.check(cand, ctx).returncode, 3)

    def test_staged_accepted_bad_confirm_string(self):
        self.fx.publish_initial()
        cand, ctx, _, _ = self.fx.staged_pair()
        self.fx.write(cand, cand.read_text(encoding="utf-8").replace(
            "candidate=sha256:", "candidate=sha256:0", 1))
        self.assertEqual(self.fx.check(cand, ctx).returncode, 3)

    def test_staged_rejected_missing_reason(self):
        self.fx.publish_initial()
        cand, ctx, _, _ = self.fx.staged_pair(rstate="rejected")
        self.assertEqual(self.fx.check(cand, ctx).returncode, 3)

    def test_staged_wrong_active_ref(self):
        self.fx.publish_initial()
        cand, ctx, _, _ = self.fx.staged_pair(replaces="daily-2026-12-08@9")
        self.assertEqual(self.fx.check(cand, ctx).returncode, 3)

    def test_staged_requires_active(self):
        cand, ctx, _, _ = self.fx.staged_pair()
        self.assertEqual(self.fx.check(cand, ctx).returncode, 4)  # 指针缺失 -> 失败关闭

    def test_replace_rejects_pending_candidate_confirmation(self):
        self.fx.publish_initial()
        cand, ctx, _, _ = self.fx.staged_pair(rstate="pending")
        result = self.fx.run("replace", "--repo-root", self.fx.root,
                             "--candidate", cand, "--context", ctx)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.fx.status()["active"]["revision"], 1)
        self.assertTrue(cand.exists())


class TransactionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pm-txn-")
        self.fx = Fixture(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_publish_success(self):
        cand, ctx, _, _ = self.fx.valid_pair()
        self.assertEqual(self.fx.publish(cand, ctx).returncode, 0)
        self.fx.assert_layout(revision=1)

    def test_publish_requires_pending_state(self):
        cand, ctx, _, _ = self.fx.valid_pair(state="staged")
        self.assertEqual(self.fx.publish(cand, ctx).returncode, 3)

    def test_publish_crash_points(self):
        points = ["initial.journal", "initial.pointer", "initial.candidate",
                  "initial.context", "initial.cleanup"]
        for cp in points:
            with self.subTest(cp=cp):
                fx = Fixture(tempfile.mkdtemp(prefix="pm-crash-"))
                try:
                    cand, ctx, _, _ = fx.valid_pair()
                    r = fx.publish(cand, ctx, crash=cp)
                    if cp != "initial.cleanup":
                        self.assertNotEqual(r.returncode, 0)
                    self.assertEqual(fx.recover().returncode, 0, "recover 失败 @%s" % cp)
                    fx.assert_layout(expect_active=(cp != "initial.journal"),
                                     revision=1 if cp != "initial.journal" else None)
                finally:
                    shutil.rmtree(fx.root, ignore_errors=True)

    def test_replace_crash_points(self):
        points = ["replace.prepared", "replace.commit_recorded", "replace.committed", "replace.old_candidate_moved",
                  "replace.old_context_moved", "replace.archive_old", "replace.publish_new",
                  "replace.publish_context", "replace.cleanup"]
        for cp in points:
            with self.subTest(cp=cp):
                fx = Fixture(tempfile.mkdtemp(prefix="pm-repl-"))
                try:
                    fx.publish_initial()
                    cand, ctx, _, _ = fx.staged_pair()
                    r = fx.run("replace", "--repo-root", fx.root, "--candidate", cand,
                               "--context", ctx, crash=cp)
                    if cp != "replace.cleanup":
                        self.assertNotEqual(r.returncode, 0)
                    self.assertEqual(fx.recover().returncode, 0, "recover 失败 @%s" % cp)
                    if cp == "replace.prepared":
                        fx.assert_layout(revision=1)  # 提交点前回滚，旧版不变
                        self.assertTrue((fx.root / "doc/memory/staging/2026-12-08.r2.md").is_file())
                    else:
                        fx.assert_layout(revision=2)
                        arch = fx.root / "doc/memory/reviewed/2026-12-08.r1.md"
                        self.assertTrue(arch.is_file())
                        self.assertEqual(fx.check(arch, arch.parent / "2026-12-08.r1.context.md").returncode, 0)
                        self.assertEqual(list((fx.root / "doc/memory/staging").glob("*.md")), [])
                finally:
                    shutil.rmtree(fx.root, ignore_errors=True)

    def test_reject_crash_points(self):
        points = ["reject.journal", "reject.prepared", "reject.candidate_moved",
                  "reject.context_moved", "reject.move", "reject.done", "reject.cleanup"]
        for cp in points:
            with self.subTest(cp=cp):
                fx = Fixture(tempfile.mkdtemp(prefix="pm-rej-"))
                try:
                    fx.publish_initial()
                    cand, ctx, _, _ = fx.staged_pair(rstate="pending")
                    r = fx.run("reject", "--repo-root", fx.root, "--candidate", cand,
                               "--context", ctx, "--reason", "用户拒绝替换",
                               "--confirmer", "tester", "--confirm-time",
                               "2026-12-08T20:00:00+08:00", crash=cp)
                    if cp != "reject.cleanup":
                        self.assertNotEqual(r.returncode, 0)
                    self.assertEqual(fx.recover().returncode, 0, "recover 失败 @%s" % cp)
                    fx.assert_layout(revision=1)  # 旧 active 不变
                    arch = fx.root / "doc/memory/reviewed/2026-12-08.r2.md"
                    if cp != "reject.journal":
                        self.assertTrue(arch.is_file())
                        self.assertEqual(fx.check(arch, arch.parent / "2026-12-08.r2.context.md").returncode, 0)
                finally:
                    shutil.rmtree(fx.root, ignore_errors=True)

    def test_rebuild_active_from_versioned_pending(self):
        fx = self.fx
        fx.publish_initial()
        active = fx.root / "doc/memory/.runtime/active.json"
        active.unlink()
        p = fx.root / "doc/memory/pending/2026-12-08.md"
        self.assertEqual(fx.check(p, p.parent / "2026-12-08.context.md").returncode, 4)
        self.assertEqual(fx.recover().returncode, 0)
        fx.assert_layout(revision=1)

    def test_corrupt_journal_fails_closed(self):
        fx = self.fx
        cand, ctx, _, _ = fx.valid_pair()
        txn = fx.root / "doc/memory/.runtime/txn/bad"
        txn.mkdir(parents=True)
        fx.write(txn / "journal.json", "{ not json")
        self.assertEqual(fx.recover().returncode, 4)
        self.assertEqual(fx.check(cand, ctx).returncode, 4)

    def test_archive_after_full_review(self):
        fx = self.fx
        cand, ctx, ch, confirm = fx.valid_pair()
        self.assertEqual(fx.publish(cand, ctx).returncode, 0)
        p = fx.root / "doc/memory/pending/2026-12-08.md"
        text = p.read_text(encoding="utf-8")
        text = (text.replace("- 条目状态：proposed", "- 条目状态：accepted")
                    .replace("- 决定：pending", "- 决定：accepted")
                    .replace("- 确认人：-", "- 确认人：tester")
                    .replace("- 确认时间：-", "- 确认时间：2026-12-08T20:00:00+08:00")
                    .replace("- 确认字符串：-", "- 确认字符串：" + confirm)
                    .replace("- 正式落点：-", "- 正式落点：doc/2026-12-03-rtt-tlm-protocol.md §11")
                    .replace("- 处置说明：-", "- 处置说明：用户逐条确认采纳"))
        fx.write(p, text)
        r = fx.run("archive", "--repo-root", fx.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIsNone(fx.status()["active"])
        arch = fx.root / "doc/memory/reviewed/2026-12-08.md"
        self.assertTrue(arch.is_file())
        self.assertEqual(fx.check(arch, arch.parent / "2026-12-08.context.md").returncode, 0)

    def test_archive_rejects_confirmation_for_another_candidate(self):
        fx = self.fx
        cand, ctx, _, confirm = fx.valid_pair()
        self.assertEqual(fx.publish(cand, ctx).returncode, 0)
        p = fx.root / "doc/memory/pending/2026-12-08.md"
        wrong = "daily-2026-12-08@1; context=" + ZERO + "; candidate=" + ZERO
        text = (p.read_text(encoding="utf-8").replace("- 条目状态：proposed", "- 条目状态：accepted")
                .replace("- 决定：pending", "- 决定：accepted")
                .replace("- 确认人：-", "- 确认人：tester")
                .replace("- 确认时间：-", "- 确认时间：2026-12-08T20:00:00+08:00")
                .replace("- 确认字符串：-", "- 确认字符串：" + wrong)
                .replace("- 正式落点：-", "- 正式落点：doc/example.md")
                .replace("- 处置说明：-", "- 处置说明：approved"))
        fx.write(p, text)
        result = fx.run("archive", "--repo-root", fx.root)
        self.assertEqual(result.returncode, 3)
        self.assertTrue(p.exists())
        self.assertIsNotNone(fx.status()["active"])

    def test_archive_rejects_wrong_confirmation_for_no_candidate_result(self):
        fx = self.fx
        cand, ctx, _, _ = fx.valid_pair(no_candidate=True)
        self.assertEqual(fx.publish(cand, ctx).returncode, 0)
        p = fx.root / "doc/memory/pending/2026-12-08.md"
        text = p.read_text(encoding="utf-8")
        text = (text.replace("- 文件状态：pending", "- 文件状态：reviewed")
                    .replace("- 文件级处置：pending", "- 文件级处置：reviewed")
                    .replace("- 确认人：-", "- 确认人：tester")
                    .replace("- 确认时间：-", "- 确认时间：2026-12-08T20:00:00+08:00")
                    .replace("- 确认字符串：-", "- 确认字符串：daily-2026-12-08@1; context="
                            + ZERO + "; candidate=" + ZERO))
        fx.write(p, text)
        result = fx.run("archive", "--repo-root", fx.root)
        self.assertEqual(result.returncode, 3)
        self.assertTrue(p.exists())
        self.assertIsNotNone(fx.status()["active"])

    def test_archive_accepts_confirmed_no_candidate_result(self):
        fx = self.fx
        cand, ctx, _, confirm = fx.valid_pair(no_candidate=True)
        self.assertEqual(fx.publish(cand, ctx).returncode, 0)
        p = fx.root / "doc/memory/pending/2026-12-08.md"
        text = (p.read_text(encoding="utf-8")
                .replace("- 文件级处置：pending", "- 文件级处置：reviewed")
                .replace("- 确认人：-", "- 确认人：tester")
                .replace("- 确认时间：-", "- 确认时间：2026-12-08T20:00:00+08:00")
                .replace("- 确认字符串：-", "- 确认字符串：" + confirm))
        fx.write(p, text)
        result = fx.run("archive", "--repo-root", fx.root)
        self.assertEqual(result.returncode, 0, result.stderr)
        archived = fx.root / "doc/memory/reviewed/2026-12-08.md"
        self.assertIn("- 文件状态：reviewed", archived.read_text(encoding="utf-8"))
        self.assertIn("- 文件级处置：reviewed", archived.read_text(encoding="utf-8"))
        self.assertEqual(fx.check(archived, archived.parent / "2026-12-08.context.md").returncode, 0)

    def test_archive_collision_does_not_overwrite_existing_reviewed_record(self):
        fx = self.fx
        cand, ctx, _, confirm = fx.valid_pair()
        self.assertEqual(fx.publish(cand, ctx).returncode, 0)
        p = fx.root / "doc/memory/pending/2026-12-08.md"
        text = (p.read_text(encoding="utf-8").replace("- 条目状态：proposed", "- 条目状态：accepted")
                .replace("- 决定：pending", "- 决定：accepted")
                .replace("- 确认人：-", "- 确认人：tester")
                .replace("- 确认时间：-", "- 确认时间：2026-12-08T20:00:00+08:00")
                .replace("- 确认字符串：-", "- 确认字符串：" + confirm)
                .replace("- 正式落点：-", "- 正式落点：doc/example.md")
                .replace("- 处置说明：-", "- 处置说明：approved"))
        fx.write(p, text)
        reviewed = fx.root / "doc/memory/reviewed/2026-12-08.md"
        reviewed.write_text("sentinel archive\n", encoding="utf-8")
        result = fx.run("archive", "--repo-root", fx.root)
        self.assertEqual(result.returncode, 4)
        self.assertEqual(reviewed.read_text(encoding="utf-8"), "sentinel archive\n")
        self.assertTrue(p.exists())
        self.assertTrue((p.parent / "2026-12-08.context.md").exists())

    def test_archive_recovery_finishes_interrupted_pair_move(self):
        fx = self.fx
        cand, ctx, _, confirm = fx.valid_pair()
        self.assertEqual(fx.publish(cand, ctx).returncode, 0)
        p = fx.root / "doc/memory/pending/2026-12-08.md"
        text = (p.read_text(encoding="utf-8").replace("- 条目状态：proposed", "- 条目状态：accepted")
                .replace("- 决定：pending", "- 决定：accepted")
                .replace("- 确认人：-", "- 确认人：tester")
                .replace("- 确认时间：-", "- 确认时间：2026-12-08T20:00:00+08:00")
                .replace("- 确认字符串：-", "- 确认字符串：" + confirm)
                .replace("- 正式落点：-", "- 正式落点：doc/example.md")
                .replace("- 处置说明：-", "- 处置说明：approved"))
        fx.write(p, text)
        result = fx.run("archive", "--repo-root", fx.root, crash="archive.context_moved")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(fx.recover().returncode, 0)
        self.assertIsNone(fx.status()["active"])
        self.assertFalse(p.exists())
        self.assertFalse((p.parent / "2026-12-08.context.md").exists())
        reviewed = fx.root / "doc/memory/reviewed/2026-12-08.md"
        self.assertTrue(reviewed.exists())
        self.assertTrue((reviewed.parent / "2026-12-08.context.md").exists())
        self.assertEqual(fx.check(reviewed, reviewed.parent / "2026-12-08.context.md").returncode, 0)

    def test_archive_recovery_refuses_unrelated_existing_destination(self):
        fx = self.fx
        cand, ctx, _, confirm = fx.valid_pair()
        self.assertEqual(fx.publish(cand, ctx).returncode, 0)
        p = fx.root / "doc/memory/pending/2026-12-08.md"
        text = (p.read_text(encoding="utf-8").replace("- 条目状态：proposed", "- 条目状态：accepted")
                .replace("- 决定：pending", "- 决定：accepted")
                .replace("- 确认人：-", "- 确认人：tester")
                .replace("- 确认时间：-", "- 确认时间：2026-12-08T20:00:00+08:00")
                .replace("- 确认字符串：-", "- 确认字符串：" + confirm)
                .replace("- 正式落点：-", "- 正式落点：doc/example.md")
                .replace("- 处置说明：-", "- 处置说明：approved"))
        fx.write(p, text)
        result = fx.run("archive", "--repo-root", fx.root, crash="archive.committed")
        self.assertNotEqual(result.returncode, 0)
        reviewed = fx.root / "doc/memory/reviewed/2026-12-08.md"
        reviewed.write_text("unrelated record\n", encoding="utf-8")
        recovery = fx.recover()
        self.assertEqual(recovery.returncode, 4)
        self.assertEqual(reviewed.read_text(encoding="utf-8"), "unrelated record\n")
        self.assertIsNotNone(fx.status()["active"])

    def test_archive_recovers_at_each_transaction_boundary(self):
        for crash_point in ("archive.journal", "archive.committed", "archive.candidate_moved",
                            "archive.context_moved", "archive.sources_removed",
                            "archive.pointer_cleared"):
            with self.subTest(crash_point=crash_point):
                fx = Fixture(tempfile.mkdtemp(prefix="pm-archive-crash-"))
                try:
                    fx.publish_initial()
                    p = fx.root / "doc/memory/pending/2026-12-08.md"
                    text = p.read_text(encoding="utf-8")
                    ch = pm.content_hash(text)
                    confirm = pm.expected_confirm(DATE, 1,
                        fx.status()["active"]["ctxHash"], ch)
                    text = (text.replace("- 条目状态：proposed", "- 条目状态：accepted")
                            .replace("- 决定：pending", "- 决定：accepted")
                            .replace("- 确认人：-", "- 确认人：tester")
                            .replace("- 确认时间：-", "- 确认时间：2026-12-08T20:00:00+08:00")
                            .replace("- 确认字符串：-", "- 确认字符串：" + confirm)
                            .replace("- 正式落点：-", "- 正式落点：doc/example.md")
                            .replace("- 处置说明：-", "- 处置说明：approved"))
                    fx.write(p, text)
                    result = fx.run("archive", "--repo-root", fx.root, crash=crash_point)
                    self.assertNotEqual(result.returncode, 0)
                    recovered = fx.recover()
                    self.assertEqual(recovered.returncode, 0, recovered.stderr)
                    if crash_point == "archive.journal":
                        self.assertIsNotNone(fx.status()["active"])
                        self.assertTrue(p.is_file())
                        self.assertTrue((p.parent / "2026-12-08.context.md").is_file())
                        self.assertEqual(fx.run("archive", "--repo-root", fx.root).returncode, 0)
                        self.assertIsNone(fx.status()["active"])
                    else:
                        self.assertIsNone(fx.status()["active"])
                        archived = fx.root / "doc/memory/reviewed/2026-12-08.md"
                        archived_context = archived.parent / "2026-12-08.context.md"
                        self.assertTrue(archived.is_file())
                        self.assertTrue(archived_context.is_file())
                        self.assertEqual(fx.check(archived, archived_context).returncode, 0)
                        self.assertEqual(fx.status()["journals"], [])
                finally:
                    shutil.rmtree(fx.root, ignore_errors=True)

    def test_publish_after_archive_can_start_next_daily_candidate(self):
        fx = self.fx
        cand, ctx, _, confirm = fx.valid_pair()
        self.assertEqual(fx.publish(cand, ctx).returncode, 0)
        p = fx.root / "doc/memory/pending/2026-12-08.md"
        text = (p.read_text(encoding="utf-8").replace("- 条目状态：proposed", "- 条目状态：accepted")
                .replace("- 决定：pending", "- 决定：accepted")
                .replace("- 确认人：-", "- 确认人：tester")
                .replace("- 确认时间：-", "- 确认时间：2026-12-08T20:00:00+08:00")
                .replace("- 确认字符串：-", "- 确认字符串：" + confirm)
                .replace("- 正式落点：-", "- 正式落点：doc/example.md")
                .replace("- 处置说明：-", "- 处置说明：approved"))
        fx.write(p, text)
        self.assertEqual(fx.run("archive", "--repo-root", fx.root).returncode, 0)

        next_date = "2026-12-09"
        (fx.root / ("doc/worklog/%s.md" % next_date)).write_text("## Next day\n", encoding="utf-8")
        next_ctx, next_hash, _ = fx.context(date=next_date)
        next_text, _, _ = finalize(
            render(next_date, 1, next_hash, source="doc/worklog/2026-12-09.md"),
            next_date, 1, next_hash)
        next_candidate, next_ctx = fx.pair(next_text, next_ctx, date=next_date)
        published = fx.publish(next_candidate, next_ctx)
        self.assertEqual(published.returncode, 0, published.stderr)
        self.assertEqual(fx.status()["active"]["candidateId"], "daily-2026-12-09")


class PathAndLifecycleSafetyTests(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="memory-safety-"))
        self.fx = Fixture(self.root)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_reject_refuses_external_candidate_without_moving_or_deleting_files(self):
        self.fx.publish_initial()
        staged, ctx, _, _ = self.fx.staged_pair(rstate="pending")
        outside = pathlib.Path(tempfile.mkdtemp(prefix="outside-candidate-"))
        try:
            candidate_copy = outside / staged.name
            context_copy = outside / ctx.name
            shutil.copy2(staged, candidate_copy)
            shutil.copy2(ctx, context_copy)
            result = self.fx.run("reject", "--repo-root", self.root,
                                 "--candidate", candidate_copy, "--context", context_copy,
                                 "--reason", "test", "--confirmer", "tester",
                                 "--confirm-time", "2026-12-08T20:00:00+08:00")
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue(candidate_copy.exists())
            self.assertTrue(context_copy.exists())
        finally:
            shutil.rmtree(outside, ignore_errors=True)

    def test_reject_refuses_symlink_escape_from_staging(self):
        self.fx.publish_initial()
        staged, ctx, _, _ = self.fx.staged_pair(rstate="pending")
        outside = pathlib.Path(tempfile.mkdtemp(prefix="outside-symlink-"))
        external = outside / staged.name
        shutil.copy2(staged, external)
        original = staged.with_name("candidate-original.md")
        staged.rename(original)
        try:
            try:
                staged.symlink_to(external)
            except OSError as exc:
                self.skipTest("symlink unavailable: %s" % exc)
            result = self.fx.run("reject", "--repo-root", self.root,
                                 "--candidate", staged, "--context", ctx,
                                 "--reason", "test", "--confirmer", "tester",
                                 "--confirm-time", "2026-12-08T20:00:00+08:00")
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue(external.exists())
        finally:
            shutil.rmtree(outside, ignore_errors=True)

    def test_check_rejects_relative_markdown_link_resolving_outside_repo(self):
        self.fx.publish_initial()
        candidate = self.root / "doc/memory/pending/2026-12-08.md"
        context = candidate.parent / "2026-12-08.context.md"
        text = candidate.read_text(encoding="utf-8")
        text = re.sub(r"\]\([^)]*2026-12-08\.md\)",
                      "](../../../../doc/worklog/2026-12-08.md)", text, count=1)
        digest = pm.content_hash(text)
        old = re.search(r"- 候选内容摘要：sha256:[0-9a-f]{64}", text).group(0)
        text = text.replace(old, "- 候选内容摘要：" + digest)
        self.fx.write(candidate, text)

        result = self.fx.check(candidate, context)
        self.assertEqual(result.returncode, 3)

    def test_replace_refuses_reviewed_archive_collision_without_overwrite(self):
        self.fx.publish_initial()
        staged, ctx, _, _ = self.fx.staged_pair()
        reviewed = self.root / "doc/memory/reviewed/2026-12-08.r1.md"
        reviewed_context = reviewed.parent / "2026-12-08.r1.context.md"
        reviewed.write_text("sentinel reviewed candidate\n", encoding="utf-8")
        reviewed_context.write_text("sentinel reviewed context\n", encoding="utf-8")
        result = self.fx.run("replace", "--repo-root", self.root, "--candidate", staged,
                             "--context", ctx)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(reviewed.read_text(encoding="utf-8"), "sentinel reviewed candidate\n")
        self.assertEqual(reviewed_context.read_text(encoding="utf-8"), "sentinel reviewed context\n")

    def test_prepare_rejects_calendar_invalid_iso_date(self):
        result = self.fx.run("prepare", "--repo-root", self.root, "--date", "2026-99-99")
        self.assertEqual(result.returncode, 2)

    def test_archive_after_index_sync_changes_worktree(self):
        # 采纳后人工同步 doc/INDEX.md / worklog/INDEX.md 会改变清单内文件；
        # archive 须依配对 context 快照校验，不能因工作树来源变化而阻塞归档闭环。
        fx = self.fx
        cand, ctx, _, confirm = fx.valid_pair()
        self.assertEqual(fx.publish(cand, ctx).returncode, 0)
        p = fx.root / "doc/memory/pending/2026-12-08.md"
        text = p.read_text(encoding="utf-8")
        text = (text.replace("- 条目状态：proposed", "- 条目状态：accepted")
                    .replace("- 决定：pending", "- 决定：accepted")
                    .replace("- 确认人：-", "- 确认人：tester")
                    .replace("- 确认时间：-", "- 确认时间：2026-12-08T20:00:00+08:00")
                    .replace("- 确认字符串：-", "- 确认字符串：" + confirm)
                    .replace("- 正式落点：-", "- 正式落点：doc/2026-12-03-rtt-tlm-protocol.md §11")
                    .replace("- 处置说明：-", "- 处置说明：用户逐条确认采纳"))
        fx.write(p, text)
        fx.write(fx.root / "doc/INDEX.md", "# 索引（采纳后已同步）\n")
        fx.write(fx.root / "doc/worklog/INDEX.md", "# 工作日志索引（采纳后已同步）\n")
        r = fx.run("archive", "--repo-root", fx.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIsNone(fx.status()["active"])

    def test_archive_rejects_unreviewed(self):
        fx = self.fx
        fx.publish_initial()
        r = fx.run("archive", "--repo-root", fx.root)
        self.assertEqual(r.returncode, 3)


class SpacedRepoTests(unittest.TestCase):
    def test_unicode_and_spaced_path_end_to_end(self):
        tmp = tempfile.mkdtemp(prefix="pm spaced ")
        fx = Fixture(tmp)
        try:
            cand, ctx, _, _ = fx.valid_pair()
            self.assertEqual(fx.check(cand, ctx).returncode, 0)
            self.assertEqual(fx.publish(cand, ctx).returncode, 0)
            fx.assert_layout(revision=1)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
