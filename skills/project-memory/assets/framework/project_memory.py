#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""工程记忆系统通用工具（daily-review-v1）。

只使用 Python 3 标准库。确定性职责：
  prepare  收集上下文包（输入清单 + 摘要），不写候选
  check    校验候选/context 的结构、字段、状态、摘要与路径引用，不执行迁移
  publish  首次发布事务（INITIAL_PUBLISH）
  replace  替换授权后的两阶段事务（PREPARED / COMMITTED）
  reject   拒绝 staged 草稿事务（REJECT_STAGED）
  archive  知识审核完成后归档 active pending 到 reviewed/
  recover  崩溃恢复 / 从版本化候选重建 active 指针
  status   打印当前 active 指针与目录状态
  validate-config  校验项目配置并输出规范化结果
  verify-package   校验固定版本框架副本（VERSION + MANIFEST.sha256）
  init     幂等初始化项目配置与目录骨架（只创建不覆盖，支持 --dry-run）

项目路径与审核策略由仓库根的 project-memory.json（或 --config）提供；
不再从当前工程目录布局隐式推断。未找到配置时仅在显式弃用期内回退内置 legacy 路径。

退出码（prepare/check 共用）：0 通过；2 参数/输入不存在/无日志；
3 格式/引用/摘要/状态/配置无效；4 目标存在/受保护/指针缺失/事务未恢复（失败关闭）；
5 内部错误（含测试注入的崩溃）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import uuid
from pathlib import Path

OK, E_INPUT, E_INVALID, E_PROTECTED, E_INTERNAL = 0, 2, 3, 4, 5

FORMAT = "daily-review-v1"
FORMAT_V1 = "daily-review-v1"
FORMAT_V2 = "daily-review-v2"
FORMATS = (FORMAT_V1, FORMAT_V2)
BEGIN = "----- BEGIN MEMORY CONTEXT MANIFEST -----"
END = "----- END MEMORY CONTEXT MANIFEST -----"

DEFAULT_INPUTS = [
    "doc/memory/RULES.md",
    "doc/memory/templates/daily-review.md",
    "doc/INDEX.md",
    "doc/worklog/INDEX.md",
]

CONFIG_FILENAME = "project-memory.json"
CONFIG_VERSION = 1
FRAMEWORK_VERSION = "1.1.0"
COMPATIBLE_FRAMEWORK_VERSIONS = {"1.0.0", "1.1.0"}
PACKAGE_DIR = Path(__file__).resolve().parent
VERSION_NAME = "VERSION"
MANIFEST_NAME = "MANIFEST.sha256"
TEMPLATE_REL = "templates/daily-review.md"
LEGACY_DEPRECATION = (
    "[deprecated] 未找到项目配置 %s，回退内置 legacy 路径（仅当前 STM32 布局）；"
    "弃用周期：阶段 A~C（2026-12-10 起），阶段 D 起须显式提供配置。"
    % CONFIG_FILENAME
)

ALLOWED_TOP_FIELDS = {
    "configVersion", "frameworkVersion", "formatVersion", "paths", "review", "schedule",
}
ALLOWED_PATH_FIELDS = {
    "memoryRoot", "worklogRoot", "worklogIndex", "formalIndexes",
    "projectRules", "candidateTemplate", "aiPolicy", "memoryIndex", "status",
}
ALLOWED_REVIEW_FIELDS = {
    "mode", "noLogBehavior", "allowFormalKnowledgeUpdate",
    "allowFirmwareChanges", "allowGitCommit",
}
ALLOWED_SCHEDULE_FIELDS = {"timezone", "time", "owner"}
REVIEW_MODES = {"ai_authorized", "human_required", "ai_then_human"}
NO_LOG_BEHAVIORS = {"silent", "report"}
ALLOW_FLAGS = ("allowFormalKnowledgeUpdate", "allowFirmwareChanges", "allowGitCommit")

# 无配置时的内置 legacy 布局；与 DEFAULT_INPUTS 等价，仅用于弃用期兼容。
LEGACY_PATHS = {
    "memoryRoot": "doc/memory",
    "worklogRoot": "doc/worklog",
    "worklogIndex": "doc/worklog/INDEX.md",
    "formalIndexes": ["doc/INDEX.md"],
    "projectRules": "doc/memory/RULES.md",
    "candidateTemplate": "doc/memory/templates/daily-review.md",
    "aiPolicy": "doc/memory/AI_REVIEW.md",
    "memoryIndex": "doc/memory/INDEX.md",
    "status": "doc/memory/STATUS.md",
}
LEGACY_REVIEW = {
    "mode": "ai_authorized", "noLogBehavior": "silent",
    "allowFormalKnowledgeUpdate": True, "allowFirmwareChanges": False,
    "allowGitCommit": False,
}
LEGACY_SCHEDULE = {"timezone": "Asia/Shanghai", "time": "21:00", "owner": "harness"}

HEADER_FIELDS = [
    "格式版本", "候选 ID", "修订号", "前一版本", "取代候选", "来源日期",
    "上下文摘要", "候选内容摘要", "文件状态", "替换确认", "替换确认人",
    "替换确认时间", "替换确认字符串", "替换拒绝原因",
]
ENTRY_FIELDS = [
    "条目状态", "分类", "适用范围", "证据状态", "来源", "建议正式落点", "与现有知识关系",
]
ENTRY_FIELDS_V2 = [
    "条目状态", "分类", "适用范围", "证据状态", "来源",
    "关系", "目标", "目标快照", "新建",
]
DISPOSITION_FIELDS = ["决定", "确认人", "确认时间", "确认字符串", "正式落点", "处置说明"]
NOCAND_FIELDS = ["结果", "说明", "文件级处置", "确认人", "确认时间", "确认字符串"]

FILE_STATES = {"staged", "pending", "reviewed", "rejected"}
ENTRY_STATES = {"proposed", "accepted", "rejected", "needs-evidence", "superseded"}
REPLACE_STATES = {"pending", "accepted", "rejected"}
CATEGORIES = {"工程背景", "技术知识", "设计决策", "问题经验", "当前状态", "变更历史"}
RELATIONS = {"新增", "修正", "重复", "待证"}
RELATIONS_V2 = {"新增", "修正", "重复", "取代"}
EVIDENCE = {"用户/日志报告", "源码分析", "主机测试", "编译验证", "烧录验证", "目标硬件实测"}
DECISIONS = {"pending", "accepted", "rejected", "needs-evidence", "superseded"}

# 生命周期字段：整行替换为固定占位符后计算候选内容摘要。
LIFECYCLE_PREFIXES = tuple("- " + f + "：" for f in [
    "上下文摘要", "候选内容摘要", "文件状态", "替换确认", "替换确认人", "替换确认时间",
    "替换确认字符串", "替换拒绝原因", "条目状态", "决定", "确认人", "确认时间",
    "确认字符串", "正式落点", "处置说明", "文件级处置",
])

HEX64 = re.compile(r"^sha256:[0-9a-f]{64}$")
CONFIRM_RE = re.compile(
    r"^daily-(\d{4}-\d{2}-\d{2})@(\d+); context=(sha256:[0-9a-f]{64}); candidate=(sha256:[0-9a-f]{64})$"
)


class MemError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


class CrashInjected(Exception):
    pass


def maybe_crash(name):
    if os.environ.get("PROJECT_MEMORY_RECOVERING") == "1":
        return
    if os.environ.get("PROJECT_MEMORY_CRASH_AT") == name:
        raise CrashInjected(name)


def normalize(text):
    if text.startswith("\ufeff"):
        text = text[1:]
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text.rstrip("\n") + "\n"


def sha(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def read_text(path):
    try:
        return Path(path).read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise MemError(E_INVALID, "文件非 UTF-8：%s" % path)
    except OSError:
        raise MemError(E_INPUT, "无法读取：%s" % path)


def check_rel(rel):
    if (not rel or "\\" in rel or rel.startswith("/") or re.match(r"^[A-Za-z]:", rel)
            or rel.startswith("//") or rel.lower().startswith("file://")
            or ".." in rel.split("/")):
        raise MemError(E_INVALID, "非法仓库相对路径：%r" % rel)
    return rel


def safe_path(root, rel):
    """把仓库相对 posix 路径解析为仓库内路径，拒绝符号链接/联结越界。"""
    check_rel(rel)
    root_r = Path(root).resolve()
    target = root_r / rel
    try:
        target.resolve().relative_to(root_r)
    except (ValueError, OSError) as e:
        raise MemError(E_INVALID, "路径经符号链接越出仓库根：%s（%s）" % (rel, e))
    return target


class Config:
    """项目级路径与策略配置；只保存仓库相对 POSIX 路径，root 由命令提供。

    CLI 是单命令进程：main() 装载一次并 set_config()，运行期只读，
    不读取 shell 当前目录或主机时区。
    """

    def __init__(self, paths, review, schedule, source, legacy=False,
                 format_version=FORMAT_V1):
        self.paths = paths
        self.review = review
        self.schedule = schedule
        self.source = source
        self.legacy = legacy
        self.format_version = format_version
        self.memory_root = paths["memoryRoot"].rstrip("/")
        self.worklog_root = paths["worklogRoot"].rstrip("/")

    def mem_dir(self, root, kind):
        return safe_path(root, self.memory_root) / kind

    def mem_rel(self, kind, name=None):
        base = self.memory_root + "/" + kind
        return base + "/" + name if name is not None else base + "/"

    def default_inputs(self, date):
        rels = [self.paths["projectRules"], self.paths["candidateTemplate"]]
        rels += list(self.paths["formalIndexes"])
        rels += [self.paths["worklogIndex"],
                 self.worklog_root + "/" + date + ".md"]
        out = []
        for rel in rels:
            if rel not in out:
                out.append(rel)
        return out

    def normalized(self):
        return {
            "configVersion": CONFIG_VERSION,
            "formatVersion": self.format_version,
            "paths": dict(self.paths, formalIndexes=list(self.paths["formalIndexes"])),
            "review": dict(self.review),
            "schedule": dict(self.schedule),
            "configSource": self.source,
            "legacyMode": self.legacy,
        }


def _reject_unknown(obj, allowed, where):
    unknown = sorted(set(obj) - allowed)
    if unknown:
        raise MemError(E_INVALID, "%s 含未知字段：%s" % (where, ", ".join(unknown)))


def _config_path(root, value, where):
    if not isinstance(value, str) or not value:
        raise MemError(E_INVALID, "%s 须为非空仓库相对 POSIX 路径" % where)
    check_rel(value)
    if any(seg in ("", ".", "..") for seg in value.split("/")):
        raise MemError(E_INVALID, "%s 路径段非法：%s" % (where, value))
    safe_path(root, value)
    return value


def parse_config(root, data):
    """严格校验 configVersion=1 的项目配置，返回补全默认值后的 Config。"""
    if not isinstance(data, dict):
        raise MemError(E_INVALID, "配置根节点须为 JSON 对象")
    _reject_unknown(data, ALLOWED_TOP_FIELDS, "配置")
    version = data.get("configVersion")
    if isinstance(version, bool) or version != CONFIG_VERSION:
        raise MemError(E_INVALID, "configVersion 须为 %d" % CONFIG_VERSION)
    fmt = data.get("formatVersion", FORMAT_V1)
    if fmt not in FORMATS:
        raise MemError(E_INVALID, "formatVersion 须为 %s" % " / ".join(FORMATS))
    framework_version = data.get("frameworkVersion")
    if framework_version is not None:
        if not isinstance(framework_version, str) or not framework_version:
            raise MemError(E_INVALID, "frameworkVersion 须为非空字符串")
        if framework_version not in COMPATIBLE_FRAMEWORK_VERSIONS:
            raise MemError(E_INVALID, "frameworkVersion 与框架副本不兼容：%s（支持 %s）"
                           % (framework_version,
                              ", ".join(sorted(COMPATIBLE_FRAMEWORK_VERSIONS))))

    p = data.get("paths")
    if not isinstance(p, dict):
        raise MemError(E_INVALID, "paths 须为对象")
    _reject_unknown(p, ALLOWED_PATH_FIELDS, "paths")

    def path(key, required=False, default=None):
        value = p[key] if key in p else default
        if value is None:
            if required:
                raise MemError(E_INVALID, "paths.%s 必填" % key)
            return None
        return _config_path(root, value, "paths." + key)

    memory_root = path("memoryRoot", required=True)
    worklog_root = path("worklogRoot", required=True)
    worklog_index = path("worklogIndex", required=True)
    formal = p.get("formalIndexes")
    if not isinstance(formal, list):
        raise MemError(E_INVALID, "paths.formalIndexes 须为路径数组")
    formal_indexes = [_config_path(root, v, "paths.formalIndexes[]") for v in formal]
    paths = {
        "memoryRoot": memory_root,
        "worklogRoot": worklog_root,
        "worklogIndex": worklog_index,
        "formalIndexes": formal_indexes,
        "projectRules": path("projectRules", default=memory_root + "/RULES.md"),
        "candidateTemplate": path("candidateTemplate",
                                  default=memory_root + "/templates/daily-review.md"),
        "aiPolicy": path("aiPolicy", default=memory_root + "/AI_POLICY.md"),
        "memoryIndex": path("memoryIndex", default=memory_root + "/INDEX.md"),
        "status": path("status", default=memory_root + "/STATUS.md"),
    }

    r = data.get("review", {})
    if not isinstance(r, dict):
        raise MemError(E_INVALID, "review 须为对象")
    _reject_unknown(r, ALLOWED_REVIEW_FIELDS, "review")
    mode, no_log = r.get("mode", "human_required"), r.get("noLogBehavior", "silent")
    if not isinstance(mode, str) or mode not in REVIEW_MODES:
        raise MemError(E_INVALID, "review.mode 枚举无效：%r" % (mode,))
    if not isinstance(no_log, str) or no_log not in NO_LOG_BEHAVIORS:
        raise MemError(E_INVALID, "review.noLogBehavior 枚举无效：%r" % (no_log,))
    review = {"mode": mode, "noLogBehavior": no_log}
    for key in ALLOW_FLAGS:
        value = r.get(key, False)
        if not isinstance(value, bool):
            raise MemError(E_INVALID, "review.%s 须为布尔值" % key)
        review[key] = value

    s = data.get("schedule", {})
    if not isinstance(s, dict):
        raise MemError(E_INVALID, "schedule 须为对象")
    _reject_unknown(s, ALLOWED_SCHEDULE_FIELDS, "schedule")
    timezone, time, owner = (s.get("timezone", "UTC"), s.get("time", "21:00"),
                             s.get("owner", "harness"))
    if not isinstance(timezone, str) or not timezone or not isinstance(owner, str) or not owner:
        raise MemError(E_INVALID, "schedule.timezone / owner 须为非空字符串")
    if not isinstance(time, str) or not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", time):
        raise MemError(E_INVALID, "schedule.time 须为 HH:MM（24 小时制）")
    schedule = {"timezone": timezone, "time": time, "owner": owner}
    return Config(paths, review, schedule, "unknown", format_version=fmt)


def load_config(root_arg, config_arg, allow_legacy=True):
    """按 --config 或仓库根 project-memory.json 装载配置；缺失时按弃用期规则处理。"""
    root = Path(root_arg).resolve()
    if not root.is_dir():
        raise MemError(E_INPUT, "repo-root 不是目录：%s" % root)
    if config_arg:
        rel = str(config_arg).replace("\\", "/")
        cfg_path = Path(config_arg) if Path(config_arg).is_absolute() else safe_path(root, rel)
    elif (root / CONFIG_FILENAME).is_file():
        cfg_path = root / CONFIG_FILENAME
    elif allow_legacy:
        return LEGACY_CONFIG
    else:
        raise MemError(E_INPUT, "未找到项目配置 %s；请提供 --config" % CONFIG_FILENAME)
    source = rel_to_root(root, cfg_path)
    if source is None:
        raise MemError(E_INVALID, "配置文件须位于仓库根之内：%s" % cfg_path)
    if not cfg_path.is_file():
        raise MemError(E_INPUT, "配置文件不存在：%s" % cfg_path)
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise MemError(E_INVALID, "配置文件 JSON 解析失败：%s" % e)
    except OSError as e:
        raise MemError(E_INTERNAL, "配置文件读取失败：%s" % e)
    cfg = parse_config(root, data)
    cfg.source = source
    return cfg


LEGACY_CONFIG = Config(
    dict(LEGACY_PATHS, formalIndexes=list(LEGACY_PATHS["formalIndexes"])),
    dict(LEGACY_REVIEW), dict(LEGACY_SCHEDULE), "builtin-legacy", legacy=True)
_ACTIVE_CONFIG = LEGACY_CONFIG


def current_config():
    return _ACTIVE_CONFIG


def set_config(cfg):
    global _ACTIVE_CONFIG
    _ACTIVE_CONFIG = cfg


# --------------------------------------------------------------------------
# 固定版本框架副本：完整性校验与项目初始化
# --------------------------------------------------------------------------

INIT_CONFIG_TEMPLATE = {
    "configVersion": 1,
    "frameworkVersion": FRAMEWORK_VERSION,
    "formatVersion": FORMAT_V2,
    "paths": {
        "memoryRoot": "memory", "worklogRoot": "logs",
        "worklogIndex": "logs/INDEX.md", "formalIndexes": [],
    },
    "review": {
        "mode": "human_required", "noLogBehavior": "silent",
        "allowFormalKnowledgeUpdate": False, "allowFirmwareChanges": False,
        "allowGitCommit": False,
    },
    "schedule": {"timezone": "UTC", "time": "21:00", "owner": "harness"},
}

INIT_PLACEHOLDERS = {
    "projectRules": "# 项目记忆规则\n\n（init 生成的占位文件。请填写知识分类、适用范围、"
                    "证据口径、唯一正式落点与索引职责。）\n",
    "aiPolicy": "# AI 审核策略\n\n（init 生成的占位文件。请明确审核主体、是否要求人工确认、"
                "可修改/禁止修改的目录与授权边界。）\n",
    "memoryIndex": "# 记忆分类导航\n\n（只放链接与适用范围/证据状态标签，不复制结论正文。）\n",
    "status": "# 当前状态视图\n\n只保留仍有效的待办/待验证/阻塞事项；每行只写事项、状态与链接。\n",
    "worklogIndex": "# 工作日志索引\n\n按日期倒序，每行一个日期日志链接；本索引不重复归纳知识。\n",
    "formalIndex": "# 正式知识索引\n\n（init 生成的占位文件。请按项目规则维护主题与症状导航。）\n",
}


def read_package_version(package_dir):
    p = Path(package_dir) / VERSION_NAME
    if not p.is_file():
        raise MemError(E_PROTECTED, "框架包缺 %s" % VERSION_NAME)
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError, OSError) as e:
        raise MemError(E_PROTECTED, "框架包 VERSION 解析失败：%s" % e)
    if not isinstance(obj, dict) or obj.get("frameworkVersion") != FRAMEWORK_VERSION:
        raise MemError(E_PROTECTED, "VERSION 与 CLI 框架版本不一致")
    compatible = obj.get("compatibleFrameworkVersions")
    if not isinstance(compatible, list) or FRAMEWORK_VERSION not in compatible:
        raise MemError(E_PROTECTED, "VERSION 兼容范围不含当前框架版本")
    return obj


def verify_package(package_dir):
    """校验 MANIFEST.sha256 与包内发布文件；任何不一致都失败关闭。"""
    pdir = Path(package_dir).resolve()
    if not pdir.is_dir():
        raise MemError(E_PROTECTED, "框架包目录不存在：%s" % pdir)
    version = read_package_version(pdir)
    manifest = pdir / MANIFEST_NAME
    if not manifest.is_file():
        raise MemError(E_PROTECTED, "框架包缺 %s" % MANIFEST_NAME)
    try:
        lines = manifest.read_text(encoding="utf-8").splitlines()
    except (UnicodeDecodeError, OSError) as e:
        raise MemError(E_PROTECTED, "MANIFEST 读取失败：%s" % e)
    entries = []
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.fullmatch(r"(sha256:[0-9a-f]{64})\s{2}(\S+)", line)
        if not m:
            raise MemError(E_PROTECTED, "MANIFEST 行格式错误：%r" % line[:80])
        entries.append((m.group(2), m.group(1)))
    if not entries:
        raise MemError(E_PROTECTED, "MANIFEST 为空")
    rels = [r for r, _ in entries]
    if len(set(rels)) != len(rels) or rels != sorted(rels, key=lambda x: x.encode("utf-8")):
        raise MemError(E_PROTECTED, "MANIFEST 路径重复或未排序")
    for rel, declared in entries:
        check_rel(rel)
        fp = safe_path(pdir, rel)
        if not fp.is_file():
            raise MemError(E_PROTECTED, "MANIFEST 文件缺失：%s" % rel)
        if sha(fp.read_bytes()) != declared:
            raise MemError(E_PROTECTED, "MANIFEST 摘要不匹配：%s" % rel)
    published = set(rels)
    for fp in sorted(pdir.rglob("*")):
        if not fp.is_file():
            continue
        rel = fp.relative_to(pdir).as_posix()
        if (rel == MANIFEST_NAME or rel.startswith(".") or "__pycache__" in rel
                or rel.endswith(".pyc") or ".tmp-" in fp.name):
            continue
        if rel not in published:
            raise MemError(E_PROTECTED, "包内存在未登记发布文件：%s" % rel)
    return {"ok": True, "frameworkVersion": version["frameworkVersion"],
            "files": len(entries), "packageDir": pdir.name}


def rel_to_root(root, path):
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return None


def runtime(root):
    return current_config().mem_dir(root, ".runtime")


def active_path(root):
    return runtime(root) / "active.json"


def txn_root(root):
    return runtime(root) / "txn"


def pending_dir(root):
    return current_config().mem_dir(root, "pending")


def reviewed_dir(root):
    return current_config().mem_dir(root, "reviewed")


def staging_dir(root):
    return current_config().mem_dir(root, "staging")


def atomic_write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-%s" % uuid.uuid4().hex)
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def atomic_json(path, obj):
    atomic_write(path, json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2) + "\n")


def load_active(root, required):
    p = active_path(root)
    if not p.is_file():
        if required:
            raise MemError(E_PROTECTED, "active 指针缺失；请先运行 recover")
        return None
    try:
        obj = json.loads(read_text(p))
    except (ValueError, MemError) as e:
        raise MemError(E_PROTECTED, "active 指针损坏：%s" % e)
    if not isinstance(obj, dict):
        raise MemError(E_PROTECTED, "active 指针损坏：非对象")
    if obj.get("active") is None and not obj.get("path"):
        if required:
            raise MemError(E_PROTECTED, "当前没有 active pending")
        return None  # 零 active：归档完成后的显式状态
    if not obj.get("path"):
        raise MemError(E_PROTECTED, "active 指针损坏：缺 path")
    return obj


def active_ref(active):
    return "%s@%s" % (active["candidateId"], active["revision"])


# --------------------------------------------------------------------------
# 上下文清单与摘要
# --------------------------------------------------------------------------

def manifest_bytes(date, inputs, fmt=FORMAT_V1):
    lines = ["memory-context-v1", "source-date=%s" % date, "format-version=%s" % fmt]
    for rel, h in inputs:
        lines.append("%s\t%s" % (rel, h))
    return ("\n".join(lines) + "\n").encode("utf-8")


def parse_context(text):
    lines = text.split("\n")
    b = next((i for i in range(len(lines) - 1, -1, -1) if lines[i].strip() == END), None)
    a = next((i for i in range(b - 1, -1, -1) if lines[i].strip() == BEGIN), None) if b is not None else None
    if a is None or b is None:
        raise MemError(E_INVALID, "context 缺哨兵区块")
    body = "\n".join(lines[a + 1:b]).rstrip("\n") + "\n"
    ls = body.split("\n")
    if len(ls) < 4 or ls[0] != "memory-context-v1" or not ls[1].startswith("source-date=") \
            or (ls[2] != "format-version=" + FORMAT_V1
                and ls[2] != "format-version=" + FORMAT_V2):
        raise MemError(E_INVALID, "context 清单头格式错误")
    date = ls[1].split("=", 1)[1]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        raise MemError(E_INVALID, "context 清单日期格式错误")
    paths = []
    for line in ls[3:]:
        if not line:
            continue
        if "\t" not in line:
            raise MemError(E_INVALID, "context 清单行缺制表符：%r" % line[:60])
        rel, h = line.split("\t", 1)
        check_rel(rel)
        if not HEX64.match(h):
            raise MemError(E_INVALID, "context 清单哈希格式错误：%s" % rel)
        paths.append(rel)
    return body.encode("utf-8"), paths, date


def context_format(manifest_raw):
    try:
        ls = manifest_raw.decode("utf-8").split("\n")
    except UnicodeDecodeError:
        return None
    if len(ls) >= 3 and ls[2].startswith("format-version="):
        return ls[2].split("=", 1)[1]
    return None


def content_hash(text):
    """按 <LIFECYCLE> 占位规则计算候选内容摘要。"""
    lines = normalize(text).split("\n")
    out, in_disp = [], False
    for line in lines:
        if line.startswith("### 处置记录"):
            out.append("<LIFECYCLE>")
            in_disp = True
            continue
        if in_disp:
            if line.startswith("#"):
                in_disp = False
            else:
                continue
        if line.startswith(LIFECYCLE_PREFIXES):
            out.append("<LIFECYCLE>")
        else:
            out.append(line)
    return sha(("\n".join(out).rstrip("\n") + "\n").encode("utf-8"))


# --------------------------------------------------------------------------
# 候选解析与校验
# --------------------------------------------------------------------------

def parse_fields(lines, i, fields, where):
    vals = {}
    for f in fields:
        if i >= len(lines):
            raise MemError(E_INVALID, "%s 缺字段 - %s：" % (where, f))
        prefix = "- " + f + "："
        if not lines[i].startswith(prefix):
            raise MemError(E_INVALID, "%s 字段顺序/格式错误，期望 - %s：，实际 %r"
                           % (where, f, lines[i][:60]))
        vals[f] = lines[i][len(prefix):]
        i += 1
    return vals, i


def parse_candidate(text):
    lines = normalize(text).split("\n")
    m = re.fullmatch(r"# 每日记忆整理：(\d{4}-\d{2}-\d{2})", lines[0] if lines else "")
    if not m:
        raise MemError(E_INVALID, "候选首行标题格式错误")
    title_date = m.group(1)
    header, i = parse_fields(lines, 1, HEADER_FIELDS, "文件头")
    fmt = header.get("格式版本")
    if fmt not in FORMATS:
        raise MemError(E_INVALID, "格式版本无效：%s" % fmt)
    entries, nocand = [], None
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        if line.startswith("## 条目 "):
            eid = line[len("## 条目 "):].strip()
            if fmt == FORMAT_V1:
                vals, i = parse_fields(lines, i + 1, ENTRY_FIELDS, "条目 " + eid)
                for want in ("### 候选总结", "### 注意事项", "### 处置记录"):
                    while i < len(lines) and not lines[i].startswith("### ") and not lines[i].startswith("## "):
                        i += 1
                    if i >= len(lines) or lines[i].strip() != want:
                        raise MemError(E_INVALID, "条目 %s 缺 %s" % (eid, want))
                    i += 1
                    if want != "### 处置记录":
                        while i < len(lines) and not lines[i].startswith("### ") and not lines[i].startswith("## "):
                            i += 1
                disp, i = parse_fields(lines, i, DISPOSITION_FIELDS, "处置记录 " + eid)
                entries.append({"id": eid, "fields": vals, "disposition": disp})
            else:
                vals, i = parse_fields(lines, i + 1, ENTRY_FIELDS_V2, "条目 " + eid)
                while i < len(lines) and not lines[i].startswith("### ") and not lines[i].startswith("## "):
                    i += 1
                if i >= len(lines) or lines[i].strip() != "### 正文块":
                    raise MemError(E_INVALID, "条目 %s 缺 ### 正文块" % eid)
                i += 1
                body_lines = []
                while i < len(lines) and not lines[i].startswith("### ") and not lines[i].startswith("## "):
                    body_lines.append(lines[i])
                    i += 1
                if i >= len(lines) or lines[i].strip() != "### 处置记录":
                    raise MemError(E_INVALID, "条目 %s 缺 ### 处置记录" % eid)
                i += 1
                disp, i = parse_fields(lines, i, DISPOSITION_FIELDS, "处置记录 " + eid)
                entries.append({"id": eid, "fields": vals,
                                "body": "\n".join(body_lines).strip("\n"),
                                "disposition": disp})
        elif line.strip() == "## 无候选结果":
            nocand, i = parse_fields(lines, i + 1, NOCAND_FIELDS, "无候选结果")
        else:
            raise MemError(E_INVALID, "候选出现意外行：%r" % line[:60])
    return {"titleDate": title_date, "header": header, "entries": entries, "noCandidate": nocand}


TARGET_RE = re.compile(r"^([A-Za-z0-9._/-]+\.md)#([A-Za-z0-9_-]+)$")


def parse_target_spec(value):
    raw = (value or "").strip()
    if len(raw) >= 2 and raw.startswith("`") and raw.endswith("`"):
        raw = raw[1:-1].strip()
    m = TARGET_RE.fullmatch(raw)
    if not m:
        raise MemError(E_INVALID, "目标须为 <path>.md#<anchor>：%r" % value)
    check_rel(m.group(1))
    return m.group(1), m.group(2)


def extract_section(text, anchor):
    lines = normalize(text).split("\n")
    start = level = None
    for idx, line in enumerate(lines):
        m = re.match(r"^(#{1,6})\s+", line)
        if m and re.search(r"\{#%s\}\s*$" % re.escape(anchor), line):
            start, level = idx, len(m.group(1))
            break
    if start is None:
        return None
    end = len(lines)
    for j in range(start + 1, len(lines)):
        m = re.match(r"^(#{1,6})\s+", lines[j])
        if m and len(m.group(1)) <= level:
            end = j
            break
    return "\n".join(lines[start:end]).rstrip("\n") + "\n"


def registry_paths(root):
    fp = safe_path(root, current_config().paths["memoryIndex"])
    if not fp.is_file():
        return set()
    out, active = set(), False
    for line in normalize(read_text(fp)).split("\n"):
        if line.startswith("#") and "主题路由注册表" in line:
            active = True
            continue
        if active and line.startswith("## "):
            break
        if active:
            for m in re.finditer(r"`([^`]+\.md)`", line):
                out.add(m.group(1))
    return out


def targets_from_worklog(text):
    out = []
    for line in normalize(text).split("\n"):
        if not re.match(r"^\s*-\s*知识：", line):
            continue
        val = re.sub(r"^\s*-\s*知识：\s*", "", line).strip()
        m = re.match(r"`([^`]+)`", val)
        if m:
            val = m.group(1).strip()
        else:
            m = re.match(r"([^\s（(]+)", val)
            if m:
                val = m.group(1)
        if val in ("", "-", "无"):
            continue
        out.append(val)
    return out


def split_enum(value, allowed, label):
    # 枚举值「用户/日志报告」本身含 '/'，故 '/' 不能作并列分隔符；
    # 多项并列统一用 '、' / ',' / ';'，与 RULES.md 及候选模板的写法一致。
    parts = [p.strip() for p in re.split(r"[、,;]", value) if p.strip()]
    if not parts or any(p not in allowed for p in parts):
        raise MemError(E_INVALID, "%s 枚举无效：%r" % (label, value))
    return parts


def expected_confirm(date, rev, ctx_hash, cand_hash):
    return "daily-%s@%s; context=%s; candidate=%s" % (date, rev, ctx_hash, cand_hash)


def require_confirm(value, expected, label):
    if value.strip() != expected:
        raise MemError(E_INVALID, "%s 与当前候选摘要不匹配" % label)


def validate(root, cand_path, ctx_path, mode="external", finalizing=False, snapshot_only=False):
    """返回候选校验结果。

    finalizing  : archive 前置校验，放宽「pending 至少一个 proposed」与替换确认限制
    snapshot_only: 归档视角，跳过工作树来源哈希对照
    """
    cand_path, ctx_path = Path(cand_path), Path(ctx_path)
    if not cand_path.is_file() or not ctx_path.is_file():
        raise MemError(E_INPUT, "candidate/context 文件不存在")
    if cand_path.parent.resolve() != ctx_path.parent.resolve():
        raise MemError(E_INVALID, "candidate/context 须同目录")

    stem = cand_path.name[:-3] if cand_path.name.endswith(".md") else None
    if not stem or ctx_path.name != stem + ".context.md":
        raise MemError(E_INVALID, "candidate/context basename 未配对：%s / %s"
                       % (cand_path.name, ctx_path.name))
    m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})(?:\.r(\d+))?", stem)
    if not m:
        raise MemError(E_INVALID, "候选文件名日期/修订号格式错误：%s" % stem)
    date, path_revision = m.group(1), int(m.group(2) or 1)

    rel_cand = rel_to_root(root, cand_path)
    if rel_cand and "templates" in Path(rel_cand).parts:
        raise MemError(E_INVALID, "不接受 templates/ 路径：%s" % rel_cand)
    rel = rel_cand or cand_path.name
    cfg = current_config()
    in_pending = rel.startswith(cfg.mem_rel("pending"))
    in_staging = rel.startswith(cfg.mem_rel("staging"))
    in_reviewed = rel.startswith(cfg.mem_rel("reviewed"))

    if mode == "external":
        unfinished = [p for p in txn_root(root).glob("*/journal.json")]
        if unfinished:
            raise MemError(E_PROTECTED, "存在未完成事务，请先运行 recover")
        active = load_active(root, required=False)
        if active is None:
            if any(p.suffix == ".md" and not p.name.endswith(".context.md")
                   for p in pending_dir(root).glob("*.md")):
                raise MemError(E_PROTECTED, "active 指针丢失但 pending/ 有候选，请先运行 recover")
        else:
            ap = Path(root) / active["path"]
            if not ap.is_file() or not (ap.parent / (ap.stem + ".context.md")).is_file():
                raise MemError(E_PROTECTED, "active 指针指向的候选/context 不完整")
    else:
        active = load_active(root, required=False)

    cand_text, ctx_text = read_text(cand_path), read_text(ctx_path)
    if cand_text.startswith("\ufeff") or "\r" in cand_text:
        raise MemError(E_INVALID, "候选文件须为无 BOM、LF 换行的 UTF-8")
    if ctx_text.startswith("\ufeff") or "\r" in ctx_text:
        raise MemError(E_INVALID, "context 文件须为无 BOM、LF 换行的 UTF-8")
    if "file://" in cand_text.lower():
        raise MemError(E_INVALID, "候选正文含 file:// 引用")

    manifest_raw, manifest_paths, ctx_date = parse_context(ctx_text)
    ctx_fmt = context_format(manifest_raw)
    if ctx_fmt not in FORMATS:
        raise MemError(E_INVALID, "context 清单格式版本无效：%r" % ctx_fmt)
    ctx_hash = sha(manifest_raw)
    cand_hash = content_hash(cand_text)
    if ctx_date != date:
        raise MemError(E_INVALID, "context 清单日期与候选文件名日期不一致")
    parsed = parse_candidate(cand_text)
    h = parsed["header"]

    if h["格式版本"] not in FORMATS:
        raise MemError(E_INVALID, "格式版本须为 " + " / ".join(FORMATS))
    if h["格式版本"] != ctx_fmt:
        raise MemError(E_INVALID, "候选格式版本与 context 清单不一致：%s / %s"
                       % (h["格式版本"], ctx_fmt))
    if parsed["titleDate"] != date or h["来源日期"] != date:
        raise MemError(E_INVALID, "来源日期/标题日期与文件名不一致")
    if h["候选 ID"] != "daily-" + date:
        raise MemError(E_INVALID, "候选 ID 与来源日期不一致")
    if not re.fullmatch(r"\d+", h["修订号"]):
        raise MemError(E_INVALID, "修订号格式错误")
    revision = int(h["修订号"])  # 逻辑修订号（确认字符串与归档 basename 依据）
    # canonical pending 路径不带 .rN（替换后复用该路径），此时允许逻辑修订号 > 1；
    # 带 .rN 的 staged/reviewed 文件则必须与文件头一致。
    if ".r" in stem and revision != path_revision:
        raise MemError(E_INVALID, "文件头修订号 %s 与文件名修订号 %s 不一致"
                       % (revision, path_revision))
    if not HEX64.match(h["上下文摘要"]) or not HEX64.match(h["候选内容摘要"]):
        raise MemError(E_INVALID, "摘要字段格式错误（须 sha256:<64 lowercase hex>）")
    if h["上下文摘要"] != ctx_hash:
        raise MemError(E_INVALID, "上下文摘要不匹配：声明 %s，计算 %s" % (h["上下文摘要"], ctx_hash))
    if h["候选内容摘要"] != cand_hash:
        raise MemError(E_INVALID, "候选内容摘要不匹配：声明 %s，计算 %s" % (h["候选内容摘要"], cand_hash))
    if h["文件状态"] not in FILE_STATES:
        raise MemError(E_INVALID, "文件状态枚举无效：%s" % h["文件状态"])
    if h["替换确认"] not in REPLACE_STATES:
        raise MemError(E_INVALID, "替换确认枚举无效：%s" % h["替换确认"])

    seen = set()
    for e in parsed["entries"]:
        if e["id"] in seen:
            raise MemError(E_INVALID, "条目 ID 重复：%s" % e["id"])
        seen.add(e["id"])
        if not re.fullmatch(r"MEM-\d{4}-\d{2}-\d{2}-\d{2}", e["id"]):
            raise MemError(E_INVALID, "条目 ID 格式错误：%s" % e["id"])
        f, d = e["fields"], e["disposition"]
        if f["条目状态"] not in ENTRY_STATES or d["决定"] not in DECISIONS:
            raise MemError(E_INVALID, "%s 条目状态/决定枚举无效" % e["id"])
        split_enum(f["分类"], CATEGORIES, "分类")
        split_enum(f["证据状态"], EVIDENCE, "证据状态")
        for key in ("适用范围", "来源"):
            if f[key].strip() in ("", "-"):
                raise MemError(E_INVALID, "%s 必填字段 %s 为空" % (e["id"], key))
        if h["格式版本"] == FORMAT_V1:
            if f["与现有知识关系"] not in RELATIONS:
                raise MemError(E_INVALID, "%s 与现有知识关系无效" % e["id"])
            if f["建议正式落点"].strip() in ("", "-"):
                raise MemError(E_INVALID, "%s 必填字段 建议正式落点 为空" % e["id"])
            continue
        rel = f["关系"].strip()
        if rel not in RELATIONS_V2:
            raise MemError(E_INVALID, "%s 关系无效：%s" % (e["id"], rel))
        new_kind = f["新建"].strip()
        if new_kind not in ("无", "节", "文档"):
            raise MemError(E_INVALID, "%s 新建须为 无/节/文档：%r" % (e["id"], new_kind))
        target_path, anchor = parse_target_spec(f["目标"])
        if target_path in manifest_paths:
            raise MemError(E_INVALID, "%s 目标文档不得作为证据来源进入输入清单：%s"
                           % (e["id"], target_path))
        snap = f["目标快照"].strip()
        if new_kind == "无":
            if not HEX64.match(snap):
                raise MemError(E_INVALID, "%s 目标快照须为 sha256:<64 hex>" % e["id"])
            if not in_reviewed and not snapshot_only:
                tp = safe_path(root, target_path)
                if not tp.is_file():
                    raise MemError(E_INVALID, "%s 目标文档不存在：%s" % (e["id"], target_path))
                sec = extract_section(read_text(tp), anchor)
                if sec is None:
                    raise MemError(E_INVALID, "%s 目标锚不存在：%s#%s"
                                   % (e["id"], target_path, anchor))
                if sha(sec.encode("utf-8")) != snap:
                    raise MemError(E_INVALID, "%s 目标快照过期（目标节已变化，需重新 prepare）：%s#%s"
                                   % (e["id"], target_path, anchor))
                if target_path not in registry_paths(root):
                    raise MemError(E_INVALID, "%s 目标未在 %s 主题路由注册表登记：%s"
                                   % (e["id"], current_config().paths["memoryIndex"], target_path))
        else:
            if snap not in ("", "-") and not HEX64.match(snap):
                raise MemError(E_INVALID, "%s 新建目标的目标快照须为 - 或 sha256:<64 hex>" % e["id"])
        body = e.get("body", "").strip("\n")
        if rel == "重复":
            if body.strip() not in ("", "无"):
                raise MemError(E_INVALID, "%s 关系=重复 的正文块须为空或「无」" % e["id"])
        else:
            if body.strip() in ("", "无"):
                raise MemError(E_INVALID, "%s 关系=%s 必须填写正文块" % (e["id"], rel))
            marker = "<!-- mem:%s -->" % e["id"]
            if marker not in body:
                raise MemError(E_INVALID, "%s 正文块缺幂等标记 %s" % (e["id"], marker))

    # 来源引用必须在清单内
    for ref in re.findall(r"\]\(([^)]+)\)", cand_text):
        target = ref.split("#")[0].strip()
        if not target or target.lower().startswith(("http://", "https://")):
            continue
        if target.lower().startswith("file://"):
            raise MemError(E_INVALID, "候选正文含 file:// 引用")
        if target.startswith("/") or "\\" in target or re.match(r"^[A-Za-z]:", target):
            raise MemError(E_INVALID, "候选正文含绝对或非 POSIX 引用：%s" % target)
        if rel_cand:
            resolved_parts = list(Path(rel_cand).parent.parts)
            for part in target.split("/"):
                if part in ("", "."):
                    continue
                if part == "..":
                    if not resolved_parts:
                        raise MemError(E_INVALID, "相对引用越出仓库：%s" % target)
                    resolved_parts.pop()
                else:
                    resolved_parts.append(part)
        tail = "/".join(p for p in target.split("/") if p not in ("..", "."))
        if not any(mm == tail or mm.endswith("/" + tail) or mm.endswith(tail)
                   for mm in manifest_paths):
            raise MemError(E_INVALID, "清单外证据引用：%s" % target)

    # 来源哈希对照工作树（归档快照不对照）
    if not in_reviewed and not snapshot_only:
        for line in manifest_raw.decode("utf-8").split("\n")[3:]:
            if not line or "\t" not in line:
                continue
            rel_m, declared = line.split("\t", 1)
            fp = safe_path(root, rel_m)
            if not fp.is_file():
                raise MemError(E_INVALID, "清单内输入文件已不存在：%s" % rel_m)
            if sha(fp.read_bytes()) != declared:
                raise MemError(E_INVALID, "来源哈希过期（工作树已变化）：%s" % rel_m)

    confirm = expected_confirm(date, revision, ctx_hash, cand_hash)
    state = h["文件状态"]
    proposed = [e for e in parsed["entries"] if e["fields"]["条目状态"] == "proposed"]
    has_nocand = parsed["noCandidate"] is not None

    if has_nocand:
        nc = parsed["noCandidate"]
        if nc["结果"] != "none":
            raise MemError(E_INVALID, "无候选结果 结果 须为 none")
        if parsed["entries"]:
            raise MemError(E_INVALID, "无候选结果不得同时含条目")
        if state == "pending" and not finalizing and nc["文件级处置"] != "pending":
            raise MemError(E_INVALID, "无候选：文件状态与文件级处置须同为 pending")
        if state == "reviewed":
            if nc["文件级处置"] != "reviewed":
                raise MemError(E_INVALID, "无候选：文件级处置须为 reviewed")
            for key in ("确认人", "确认时间"):
                if nc[key].strip() in ("", "-"):
                    raise MemError(E_INVALID, "无候选：缺 %s" % key)
            require_confirm(nc["确认字符串"], confirm, "无候选确认字符串")
    else:
        if not parsed["entries"]:
            raise MemError(E_INVALID, "既无条目也无无候选结果")

    if state == "pending":
        if not finalizing:
            if not has_nocand and not proposed:
                raise MemError(E_INVALID, "pending 候选至少一个 proposed 条目")
            if h["替换确认"] != "pending":
                raise MemError(E_INVALID, "pending 候选的替换确认须为 pending")
    elif state == "staged":
        if not proposed:
            raise MemError(E_INVALID, "staged 候选至少一个 proposed 条目")
        if h["取代候选"].strip() in ("", "-"):
            raise MemError(E_INVALID, "staged 必须填写 取代候选")
        if mode == "external":
            if active is None:
                raise MemError(E_PROTECTED, "staged 需 active 指针才能校验取代目标")
            if h["取代候选"].strip() != active_ref(active):
                raise MemError(E_INVALID, "取代候选 与 active 指针不一致：%s" % h["取代候选"])
        if h["替换确认"] == "accepted":
            for key in ("替换确认人", "替换确认时间"):
                if h[key].strip() in ("", "-"):
                    raise MemError(E_INVALID, "替换确认 accepted 缺 %s" % key)
            if h["替换确认字符串"].strip() != confirm:
                raise MemError(E_INVALID, "替换确认字符串与 context/candidate 摘要不匹配")
        elif h["替换确认"] == "rejected":
            for key in ("替换确认人", "替换确认时间", "替换拒绝原因"):
                if h[key].strip() in ("", "-"):
                    raise MemError(E_INVALID, "替换确认 rejected 缺 %s" % key)
            if h["替换确认字符串"].strip() != confirm:
                raise MemError(E_INVALID, "替换确认字符串与 context/candidate 摘要不匹配")
    elif state == "reviewed":
        if proposed:
            raise MemError(E_INVALID, "reviewed 不得含 proposed 条目")
        for e in parsed["entries"]:
            d = e["disposition"]
            if d["决定"] == "pending":
                raise MemError(E_INVALID, "%s 处置记录未终态" % e["id"])
            for key in ("确认人", "确认时间"):
                if d[key].strip() in ("", "-"):
                    raise MemError(E_INVALID, "%s 处置记录缺 %s" % (e["id"], key))
            if d["决定"] == "superseded":
                if CONFIRM_RE.match(d["确认字符串"].strip()) is None:
                    raise MemError(E_INVALID, "%s 确认字符串不完整" % e["id"])
            else:
                require_confirm(d["确认字符串"], confirm, "%s 确认字符串" % e["id"])
            if d["决定"] == "accepted" and d["正式落点"].strip() in ("", "-"):
                raise MemError(E_INVALID, "%s accepted 须填正式落点" % e["id"])
            if d["决定"] != "accepted" and d["处置说明"].strip() in ("", "-"):
                raise MemError(E_INVALID, "%s 须说明原因/后续证据要求" % e["id"])
    elif state == "rejected":
        if h["替换确认"] != "rejected":
            raise MemError(E_INVALID, "文件级 rejected 的替换确认须为 rejected")
        for key in ("替换确认人", "替换确认时间", "替换拒绝原因"):
            if h[key].strip() in ("", "-"):
                raise MemError(E_INVALID, "文件级 rejected 缺 %s" % key)
        if h["替换确认字符串"].strip() != confirm:
            raise MemError(E_INVALID, "文件级 rejected 确认字符串不匹配")

    return {"parsed": parsed, "ctxHash": ctx_hash, "candHash": cand_hash,
            "date": date, "revision": revision, "confirm": confirm,
            "manifestPaths": manifest_paths, "active": active,
            "inPending": in_pending, "inStaging": in_staging, "inReviewed": in_reviewed,
            "candText": cand_text, "ctxText": ctx_text}


# --------------------------------------------------------------------------
# 命令
# --------------------------------------------------------------------------

def cmd_prepare(args):
    root = Path(args.repo_root).resolve()
    if not root.is_dir():
        raise MemError(E_INPUT, "repo-root 不是目录：%s" % root)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", args.date):
        raise MemError(E_INPUT, "日期格式错误：%s" % args.date)
    cfg = current_config()
    fmt = cfg.format_version
    rels = cfg.default_inputs(args.date)
    for inc in args.include or []:
        check_rel(inc)
        safe_path(root, inc)
        if inc not in rels:
            rels.append(inc)
    inputs = []
    for rel in rels:
        fp = safe_path(root, rel)
        if not fp.is_file():
            raise MemError(E_INPUT, "输入文件不存在：%s" % rel)
        data = fp.read_bytes()
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            raise MemError(E_INVALID, "输入文件非 UTF-8：%s" % rel)
        inputs.append((rel, sha(data)))
    inputs.sort(key=lambda x: x[0].encode("utf-8"))
    raw = manifest_bytes(args.date, inputs, fmt)
    ctx_hash = sha(raw)

    out = [
        "# 记忆整理上下文包",
        "",
        "- 来源日期：%s" % args.date,
        "- 格式版本：%s" % fmt,
        "- 上下文摘要：%s" % ctx_hash,
        "- 输入文件数：%d" % len(inputs),
        "",
        "## 输入清单（展示区，不参与摘要）",
        "",
    ]
    for rel, h in inputs:
        out.append("- %s\t%s" % (rel, h))
    out += ["", "## 输入内容", ""]
    suppress = set(cfg.paths["formalIndexes"]) | {cfg.paths["worklogIndex"]}
    for rel, _ in inputs:
        # 上下文包正文统一 LF（清单哈希仍基于输入文件原始字节）
        out += ["### 文件：%s" % rel, ""]
        if fmt == FORMAT_V2 and rel in suppress:
            out += ["（v2 仅列清单哈希；正文按需打开仓库文件，不参与本包摘要）", ""]
        else:
            out += [normalize(read_text(safe_path(root, rel))).rstrip("\n"), ""]
    if fmt == FORMAT_V2:
        targets = []
        for t in getattr(args, "target", None) or []:
            if t not in targets:
                targets.append(t)
        log_rel = cfg.worklog_root + "/" + args.date + ".md"
        logp = safe_path(root, log_rel)
        if logp.is_file():
            for t in targets_from_worklog(read_text(logp)):
                if t not in targets:
                    targets.append(t)
        if targets:
            out += ["## 目标快照（非证据）", ""]
            for t in targets:
                out += ["### 目标：%s" % t]
                try:
                    tp_rel, anchor = parse_target_spec(t)
                    tp = safe_path(root, tp_rel)
                    if not tp.is_file():
                        out += ["- 节哈希：-", "- 状态：目标文件不存在（需按 新建 声明）", ""]
                        continue
                    sec = extract_section(read_text(tp), anchor)
                    if sec is None:
                        out += ["- 节哈希：-", "- 状态：目标节不存在（需按 新建 声明）", ""]
                        continue
                    out += ["- 节哈希：%s" % sha(sec.encode("utf-8")), "- 状态：ok", ""]
                    out += [sec.rstrip("\n"), ""]
                except MemError as ex:
                    out += ["- 节哈希：-", "- 状态：非法目标（%s）" % ex.msg, ""]
    out += [BEGIN, raw.decode("utf-8").rstrip("\n"), END, ""]
    text = "\n".join(out)

    if args.output:
        op = Path(args.output)
        if op.exists():
            raise MemError(E_PROTECTED, "输出目标已存在：%s" % args.output)
        try:
            with open(op, "x", encoding="utf-8", newline="\n") as f:
                f.write(text)
        except FileExistsError:
            raise MemError(E_PROTECTED, "输出目标已存在：%s" % args.output)
    else:
        sys.stdout.write(text)
    return OK


def cmd_check(args):
    validate(Path(args.repo_root).resolve(), args.candidate, args.context, mode="external")
    return OK


def write_journal(txn, data):
    atomic_json(txn / "journal.json", data)


def list_journals(root):
    return sorted(txn_root(root).glob("*/journal.json"))


def cmd_publish(args):
    root = Path(args.repo_root).resolve()
    info = validate(root, args.candidate, args.context, mode="internal")
    if info["parsed"]["header"]["文件状态"] != "pending":
        raise MemError(E_INVALID, "首次发布要求文件状态 pending")
    if load_active(root, required=False) is not None:
        raise MemError(E_PROTECTED, "已有 active pending，请用 replace")
    if any(p.suffix == ".md" and not p.name.endswith(".context.md")
           for p in pending_dir(root).glob("*.md")):
        raise MemError(E_PROTECTED, "pending/ 有未登记候选，请先运行 recover")
    for d in (pending_dir(root), staging_dir(root), reviewed_dir(root), txn_root(root)):
        d.mkdir(parents=True, exist_ok=True)
    date = info["date"]
    canonical = pending_dir(root) / ("%s.md" % date)
    canonical_ctx = pending_dir(root) / ("%s.context.md" % date)
    if canonical.exists() or canonical_ctx.exists():
        raise MemError(E_PROTECTED, "canonical 目标已存在：%s" % canonical.name)

    txn = txn_root(root) / uuid.uuid4().hex
    newdir = txn / "new"
    newdir.mkdir(parents=True)
    shutil.copy2(args.candidate, newdir / canonical.name)
    shutil.copy2(args.context, newdir / canonical_ctx.name)
    j = {"id": txn.name, "phase": "INITIAL_PUBLISH", "step": "prepared", "date": date,
         "canonical": rel_to_root(root, canonical),
         "canonicalContext": rel_to_root(root, canonical_ctx),
         "candidateId": info["parsed"]["header"]["候选 ID"],
         "revision": info["revision"], "ctxHash": info["ctxHash"], "candHash": info["candHash"]}
    write_journal(txn, j)
    maybe_crash("initial.journal")

    atomic_json(active_path(root), {
        "path": j["canonical"], "candidateId": j["candidateId"], "revision": j["revision"],
        "ctxHash": j["ctxHash"], "candHash": j["candHash"],
    })
    j["step"] = "committed"
    write_journal(txn, j)
    maybe_crash("initial.pointer")

    move_no_replace(newdir / canonical.name, canonical)
    maybe_crash("initial.candidate")
    move_no_replace(newdir / canonical_ctx.name, canonical_ctx)
    j["step"] = "renamed"
    write_journal(txn, j)
    maybe_crash("initial.context")

    j["step"] = "done"
    write_journal(txn, j)
    shutil.rmtree(txn)
    maybe_crash("initial.cleanup")
    return OK


def replace_lifecycle(text, replacements, disposition_updates=None):
    """原位更新生命周期字段（不改变候选内容摘要）。"""
    lines = text.split("\n")
    out, in_disp, disp_idx = [], False, 0
    for line in lines:
        if line.startswith("### 处置记录"):
            in_disp, disp_idx = True, disp_idx + 1
            out.append(line)
            continue
        if in_disp and line.startswith("#"):
            in_disp = False
        matched = False
        for prefix, value in replacements.items():
            if line.startswith(prefix):
                out.append(prefix + value)
                matched = True
                break
        if matched:
            continue
        if in_disp and disposition_updates:
            upd = disposition_updates.get(disp_idx, {})
            for prefix, value in upd.items():
                if line.startswith(prefix):
                    out.append(prefix + value)
                    matched = True
                    break
            if matched:
                continue
        out.append(line)
    return "\n".join(out)


def mark_superseded(text, by_ref, confirmer, confirm_time, confirm_str):
    text = replace_lifecycle(text, {"- 文件状态：": "reviewed"})
    lines = text.split("\n")
    out, in_disp = [], False
    for line in lines:
        if line.startswith("### 处置记录"):
            in_disp = True
            out.append(line)
            continue
        if in_disp and line.startswith("#"):
            in_disp = False
        if line.startswith("- 条目状态："):
            out.append("- 条目状态：superseded")
        elif in_disp and line.startswith("- 决定："):
            out.append("- 决定：superseded")
        elif in_disp and line.startswith("- 确认人："):
            out.append("- 确认人：" + confirmer)
        elif in_disp and line.startswith("- 确认时间："):
            out.append("- 确认时间：" + confirm_time)
        elif in_disp and line.startswith("- 确认字符串："):
            out.append("- 确认字符串：" + confirm_str)
        elif in_disp and line.startswith("- 正式落点："):
            out.append("- 正式落点：-")
        elif in_disp and line.startswith("- 处置说明："):
            out.append("- 处置说明：被 %s 取代（替换事务归档，非知识采纳）" % by_ref)
        else:
            out.append(line)
    return "\n".join(out)


def mark_rejected_staged(text, reason, confirmer, confirm_time, confirm_str):
    text = replace_lifecycle(text, {"- 文件状态：": "rejected", "- 替换确认：": "rejected"})
    return replace_lifecycle(text, {
        "- 替换确认人：": confirmer,
        "- 替换确认时间：": confirm_time,
        "- 替换确认字符串：": confirm_str,
        "- 替换拒绝原因：": reason,
    })


def promote_staged(text):
    """替换事务提交后，把 staged 草稿转为 active pending。

    只改生命周期字段（文件状态、替换确认及确认信息），不改变候选内容摘要。
    """
    return replace_lifecycle(text, {
        "- 文件状态：": "pending",
        "- 替换确认：": "pending",
        "- 替换确认人：": "-",
        "- 替换确认时间：": "-",
        "- 替换确认字符串：": "-",
        "- 替换拒绝原因：": "-",
    })


def cmd_replace(args):
    root = Path(args.repo_root).resolve()
    staged_rel = rel_to_root(root, args.candidate)
    if staged_rel is None or not staged_rel.startswith(current_config().mem_rel("staging")):
        raise MemError(E_PROTECTED, "replace 只接受仓库内 staging/ 候选")
    info = validate(root, args.candidate, args.context, mode="internal")
    h = info["parsed"]["header"]
    if info["parsed"]["header"]["文件状态"] != "staged":
        raise MemError(E_INVALID, "replace 要求文件状态 staged")
    if h["替换确认"] != "accepted":
        raise MemError(E_INVALID, "replace 须先取得替换授权（替换确认 accepted）")
    if h["替换确认字符串"].strip() != info["confirm"]:
        raise MemError(E_INVALID, "替换确认字符串不匹配")
    active = load_active(root, required=True)
    if h["取代候选"].strip() != active_ref(active):
        raise MemError(E_INVALID, "取代候选 与 active 指针不一致")

    old_cand = Path(root) / active["path"]
    old_ctx = old_cand.parent / (old_cand.stem + ".context.md")
    if not old_cand.is_file() or not old_ctx.is_file():
        raise MemError(E_PROTECTED, "旧 active 候选/context 不完整")
    date = info["date"]
    reviewed_base = "%s.r%s" % (date, active["revision"])
    if ((reviewed_dir(root) / (reviewed_base + ".md")).exists()
            or (reviewed_dir(root) / (reviewed_base + ".context.md")).exists()):
        raise MemError(E_PROTECTED, "reviewed/ 旧版本归档目标已存在：%s" % reviewed_base)
    canonical = pending_dir(root) / ("%s.md" % date)
    canonical_ctx = pending_dir(root) / ("%s.context.md" % date)
    new_ref = "%s@%s" % (h["候选 ID"], h["修订号"])

    txn = txn_root(root) / uuid.uuid4().hex
    newdir = txn / "new"
    newdir.mkdir(parents=True)
    shutil.copy2(args.candidate, newdir / canonical.name)
    shutil.copy2(args.context, newdir / canonical_ctx.name)
    # 事务副本预先转为 active pending 形态，保证恢复器补完 rename 后即为合法 active 候选
    atomic_write(newdir / canonical.name, promote_staged(read_text(newdir / canonical.name)))
    j = {"id": txn.name, "phase": "REPLACE", "step": "prepared", "date": date,
         "canonical": rel_to_root(root, canonical),
         "canonicalContext": rel_to_root(root, canonical_ctx),
         "oldCandidate": rel_to_root(root, old_cand), "oldContext": rel_to_root(root, old_ctx),
         "oldRevision": active["revision"],
         "stagedCandidate": rel_to_root(root, args.candidate),
         "stagedContext": rel_to_root(root, args.context),
         "candidateId": h["候选 ID"], "revision": info["revision"],
         "ctxHash": info["ctxHash"], "candHash": info["candHash"],
         "confirmer": h["替换确认人"], "confirmTime": h["替换确认时间"],
         "confirmStr": h["替换确认字符串"]}
    write_journal(txn, j)
    maybe_crash("replace.prepared")

    j["step"] = "committed"
    write_journal(txn, j)
    maybe_crash("replace.commit_recorded")

    atomic_json(active_path(root), {
        "path": j["canonical"], "candidateId": j["candidateId"], "revision": j["revision"],
        "ctxHash": j["ctxHash"], "candHash": j["candHash"],
    })
    maybe_crash("replace.committed")

    archived_name = reviewed_base + ".md"
    archived_ctx = reviewed_base + ".context.md"
    archive_old_candidate(root, old_cand, old_ctx, reviewed_base, new_ref,
                          j["confirmer"], j["confirmTime"], j["confirmStr"],
                          inject_crash=True)
    j["step"] = "archived_old"
    write_journal(txn, j)
    maybe_crash("replace.archive_old")

    move_no_replace(newdir / canonical.name, canonical)
    j["step"] = "published_candidate"
    write_journal(txn, j)
    maybe_crash("replace.publish_new")
    move_no_replace(newdir / canonical_ctx.name, canonical_ctx)
    j["step"] = "published_context"
    write_journal(txn, j)
    maybe_crash("replace.publish_context")

    for p in (Path(root) / j["stagedCandidate"], Path(root) / j["stagedContext"]):
        if p.is_file():
            p.unlink()
    j["step"] = "done"
    write_journal(txn, j)
    shutil.rmtree(txn)
    maybe_crash("replace.cleanup")
    return OK


def archive_old_candidate(root, old_cand, old_ctx, base, by_ref, confirmer,
                          confirm_time, confirm_str, inject_crash=False):
    archived_candidate = reviewed_dir(root) / (base + ".md")
    archived_context = reviewed_dir(root) / (base + ".context.md")
    if old_cand.is_file():
        old_text = read_text(old_cand)
        archived_text = mark_superseded(old_text, by_ref, confirmer, confirm_time, confirm_str)
        write_bytes_no_replace(archived_candidate, archived_text.encode("utf-8"))
        if inject_crash:
            maybe_crash("replace.old_candidate_moved")
    elif not archived_candidate.is_file():
        raise MemError(E_PROTECTED, "REPLACE 旧候选与归档副本均缺失")
    if old_ctx.is_file():
        write_bytes_no_replace(archived_context, old_ctx.read_bytes())
        if inject_crash:
            maybe_crash("replace.old_context_moved")
    elif not archived_context.is_file():
        raise MemError(E_PROTECTED, "REPLACE 旧 context 与归档副本均缺失")
    validate(root, archived_candidate, archived_context,
             mode="internal", snapshot_only=True)
    if old_ctx.exists():
        old_ctx.unlink()
    if old_cand.exists():
        old_cand.unlink()


def cmd_reject(args):
    root = Path(args.repo_root).resolve()
    staged_rel = rel_to_root(root, args.candidate)
    if staged_rel is None or not staged_rel.startswith(current_config().mem_rel("staging")):
        raise MemError(E_PROTECTED, "reject 只接受仓库内 staging/ 候选")
    info = validate(root, args.candidate, args.context, mode="internal")
    if info["parsed"]["header"]["文件状态"] != "staged":
        raise MemError(E_INVALID, "reject 要求文件状态 staged")
    active = load_active(root, required=True)
    date, rev = info["date"], info["revision"]
    if info["parsed"]["header"]["取代候选"].strip() != active_ref(active):
        raise MemError(E_INVALID, "拒绝的 staged 候选未指向当前 active")
    base = "%s.r%s" % (date, rev)
    if ((reviewed_dir(root) / (base + ".md")).exists()
            or (reviewed_dir(root) / (base + ".context.md")).exists()):
        raise MemError(E_PROTECTED, "reviewed/ 拒绝归档目标已存在：%s" % base)
    reviewed_dir(root).mkdir(parents=True, exist_ok=True)
    txn_root(root).mkdir(parents=True, exist_ok=True)
    txn = txn_root(root) / uuid.uuid4().hex
    txn.mkdir(parents=True)
    j = {"id": txn.name, "phase": "REJECT_STAGED", "step": "prepared", "date": date,
         "stagedCandidate": rel_to_root(root, args.candidate),
         "stagedContext": rel_to_root(root, args.context),
         "reason": args.reason, "confirmer": args.confirmer,
         "confirmTime": args.confirm_time, "revision": rev}
    write_journal(txn, j)
    maybe_crash("reject.journal")

    cand_text = read_text(args.candidate)
    confirm = expected_confirm(date, rev, info["ctxHash"], info["candHash"])
    rejected = mark_rejected_staged(cand_text, args.reason, args.confirmer,
                                    args.confirm_time, confirm)
    rejected_path = reviewed_dir(root) / (base + ".md")
    rejected_context = reviewed_dir(root) / (base + ".context.md")
    atomic_write(txn / "new-candidate.md", rejected)
    shutil.copy2(args.context, txn / "new-context.md")
    j["candidateHash"] = sha((txn / "new-candidate.md").read_bytes())
    j["contextHash"] = sha((txn / "new-context.md").read_bytes())
    j["step"] = "committed"
    write_journal(txn, j)
    maybe_crash("reject.prepared")
    write_bytes_no_replace(rejected_path, rejected.encode("utf-8"))
    maybe_crash("reject.candidate_moved")
    write_bytes_no_replace(rejected_context, Path(args.context).read_bytes())
    validate(root, rejected_path, rejected_context, mode="internal", snapshot_only=True)
    j["step"] = "archived"
    write_journal(txn, j)
    maybe_crash("reject.context_moved")
    maybe_crash("reject.archive")
    Path(args.context).unlink()
    Path(args.candidate).unlink()
    maybe_crash("reject.move")

    j["step"] = "done"
    write_journal(txn, j)
    maybe_crash("reject.done")
    shutil.rmtree(txn)
    maybe_crash("reject.cleanup")
    return OK


def cmd_archive(args):
    root = Path(args.repo_root).resolve()
    active = load_active(root, required=True)
    cand = Path(root) / active["path"]
    ctx = cand.parent / (cand.stem + ".context.md")
    # 归档发生在知识审核完成后，人工步骤已同步正式索引；证据依据是配对 context 快照，
    # 不再对照工作树（计划 §4「归档依配对快照验证」）。日常 check 仍对照工作树。
    info = validate(root, cand, ctx, mode="internal", finalizing=True, snapshot_only=True)
    for e in info["parsed"]["entries"]:
        if e["fields"]["条目状态"] == "proposed":
            raise MemError(E_INVALID, "仍有 proposed 条目，未完成知识审核")
    base = cand.stem
    destination = reviewed_dir(root) / (base + ".md")
    destination_ctx = reviewed_dir(root) / (base + ".context.md")
    if destination.exists() or destination_ctx.exists():
        raise MemError(E_PROTECTED, "reviewed/ 归档目标已存在：%s" % base)

    reviewed_text = replace_lifecycle(info["candText"], {"- 文件状态：": "reviewed"})
    if info["parsed"]["noCandidate"] is not None:
        reviewed_text = replace_lifecycle(reviewed_text, {"- 文件级处置：": "reviewed"})
    reviewed_info = validate_candidate_snapshot(root, cand.name, reviewed_text,
                                                read_text(ctx))
    if reviewed_info["candHash"] != info["candHash"] or reviewed_info["ctxHash"] != info["ctxHash"]:
        raise MemError(E_PROTECTED, "归档快照摘要与 active 候选不一致")

    txn = txn_root(root) / uuid.uuid4().hex
    newdir = txn / "new"
    newdir.mkdir(parents=True)
    staged_candidate = newdir / destination.name
    staged_context = newdir / destination_ctx.name
    atomic_write(staged_candidate, reviewed_text)
    shutil.copy2(ctx, staged_context)
    j = {
        "id": txn.name,
        "phase": "ARCHIVE",
        "step": "prepared",
        "date": info["date"],
        "candidateHash": sha(staged_candidate.read_bytes()),
        "contextHash": sha(staged_context.read_bytes()),
        "sourceCandidateHash": sha(cand.read_bytes()),
        "sourceContextHash": sha(ctx.read_bytes()),
        "active": active,
    }
    write_journal(txn, j)
    maybe_crash("archive.journal")
    j["step"] = "committed"
    write_journal(txn, j)
    maybe_crash("archive.committed")
    finish_archive(root, j, txn, inject_crash=True)
    return OK


def validate_candidate_snapshot(root, name, candidate_text, context_text):
    """Validate an in-memory candidate/context pair using the normal contract."""
    temp = runtime(root) / ("validate-" + uuid.uuid4().hex)
    temp.mkdir(parents=True)
    try:
        candidate = temp / name
        context = temp / (candidate.stem + ".context.md")
        atomic_write(candidate, candidate_text)
        atomic_write(context, context_text)
        return validate(root, candidate, context, mode="internal", snapshot_only=True)
    finally:
        shutil.rmtree(temp, ignore_errors=True)


def write_bytes_no_replace(destination, payload):
    destination = Path(destination)
    expected_hash = sha(payload)
    if destination.exists():
        if not destination.is_file() or sha(destination.read_bytes()) != expected_hash:
            raise MemError(E_PROTECTED, "归档目标已存在且内容不匹配：%s" % destination.name)
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = destination.with_name(destination.name + ".tmp-" + uuid.uuid4().hex)
    try:
        with open(temp, "xb") as f:
            f.write(payload)
        os.link(temp, destination)
    except FileExistsError:
        if not destination.is_file() or sha(destination.read_bytes()) != expected_hash:
            raise MemError(E_PROTECTED, "归档目标已存在且内容不匹配：%s" % destination.name)
    except OSError as e:
        raise MemError(E_PROTECTED, "无法以不覆盖方式创建归档目标 %s：%s"
                       % (destination.name, e))
    finally:
        if temp.exists():
            temp.unlink()
    if sha(destination.read_bytes()) != expected_hash:
        raise MemError(E_PROTECTED, "归档目标校验失败：%s" % destination.name)


def move_no_replace(source, destination):
    source, destination = Path(source), Path(destination)
    if destination.exists():
        if (not destination.is_file() or not source.is_file()
                or sha(destination.read_bytes()) != sha(source.read_bytes())):
            raise MemError(E_PROTECTED, "事务目标已存在且内容不匹配：%s" % destination.name)
        source.unlink()
        return
    try:
        os.link(source, destination)
    except FileExistsError:
        if (not destination.is_file() or not source.is_file()
                or sha(destination.read_bytes()) != sha(source.read_bytes())):
            raise MemError(E_PROTECTED, "事务目标已存在且内容不匹配：%s" % destination.name)
    except OSError as e:
        raise MemError(E_PROTECTED, "无法以不覆盖方式迁移 %s：%s" % (destination.name, e))
    source.unlink()


def archive_move_no_replace(source, destination, expected_hash):
    if Path(destination).is_file():
        if sha(Path(destination).read_bytes()) == expected_hash:
            return
        raise MemError(E_PROTECTED, "归档目标已存在且内容不匹配：%s" % Path(destination).name)
    if not source.is_file() or sha(source.read_bytes()) != expected_hash:
        raise MemError(E_PROTECTED, "归档事务快照缺失或损坏：%s" % source.name)
    write_bytes_no_replace(destination, source.read_bytes())


def finish_archive(root, j, txn, inject_crash=False):
    if j.get("phase") != "ARCHIVE" or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", j.get("date", "")):
        raise MemError(E_PROTECTED, "ARCHIVE 事务日志格式错误")
    if j.get("step") == "prepared":
        shutil.rmtree(txn, ignore_errors=True)
        return
    if j.get("step") not in {"committed", "candidate_moved", "context_moved", "sources_removed", "pointer_cleared"}:
        raise MemError(E_PROTECTED, "ARCHIVE 事务步骤未知：%s" % j.get("step"))

    date = j["date"]
    active = j.get("active")
    if not isinstance(active, dict) or active.get("path") != current_config().mem_rel(
            "pending", date + ".md"):
        raise MemError(E_PROTECTED, "ARCHIVE active 指针记录格式错误")
    source = Path(root) / active["path"]
    source_ctx = source.parent / (source.stem + ".context.md")
    destination = reviewed_dir(root) / (date + ".md")
    destination_ctx = reviewed_dir(root) / (date + ".context.md")
    newdir = txn / "new"
    staged_candidate = newdir / destination.name
    staged_context = newdir / destination_ctx.name

    if not all(HEX64.match(j.get(k, "")) for k in
               ("candidateHash", "contextHash", "sourceCandidateHash", "sourceContextHash")):
        raise MemError(E_PROTECTED, "ARCHIVE 事务摘要缺失或损坏")
    archive_move_no_replace(staged_candidate, destination, j["candidateHash"])
    j["step"] = "candidate_moved"
    write_journal(txn, j)
    if inject_crash:
        maybe_crash("archive.candidate_moved")

    archive_move_no_replace(staged_context, destination_ctx, j["contextHash"])
    j["step"] = "context_moved"
    write_journal(txn, j)
    if inject_crash:
        maybe_crash("archive.context_moved")

    validate(root, destination, destination_ctx, mode="internal", snapshot_only=True)
    current_active = load_active(root, required=False)
    if current_active is not None and current_active != active:
        raise MemError(E_PROTECTED, "ARCHIVE active 指针与事务记录不一致")
    for path, expected in ((source, j["sourceCandidateHash"]),
                           (source_ctx, j["sourceContextHash"])):
        if path.exists():
            if not path.is_file() or sha(path.read_bytes()) != expected:
                raise MemError(E_PROTECTED, "ARCHIVE active 来源已变化：%s" % path.name)
            path.unlink()
    j["step"] = "sources_removed"
    write_journal(txn, j)
    if inject_crash:
        maybe_crash("archive.sources_removed")

    atomic_json(active_path(root), {"active": None})
    j["step"] = "pointer_cleared"
    write_journal(txn, j)
    if inject_crash:
        maybe_crash("archive.pointer_cleared")

    j["step"] = "done"
    write_journal(txn, j)
    shutil.rmtree(txn)


def recover_archive(root, j, txn):
    finish_archive(root, j, txn)


def rebuild_active(root):
    """从版本化 pending 候选重建 lost active 指针。"""
    cands = [p for p in pending_dir(root).glob("*.md")
             if not p.name.endswith(".context.md")]
    if not cands:
        return None
    if len(cands) > 1:
        raise MemError(E_PROTECTED, "pending/ 有多个候选，无法唯一重建 active 指针")
    cand = cands[0]
    ctx = cand.parent / (cand.stem + ".context.md")
    if not ctx.is_file():
        raise MemError(E_PROTECTED, "pending 候选缺配对 context：%s" % cand.name)
    info = validate(root, cand, ctx, mode="internal")
    h = info["parsed"]["header"]
    if h["文件状态"] != "pending":
        raise MemError(E_PROTECTED, "pending 候选状态非 pending，无法重建")
    return {"path": rel_to_root(root, cand), "candidateId": h["候选 ID"],
            "revision": info["revision"], "ctxHash": info["ctxHash"],
            "candHash": info["candHash"]}


def recover_initial(root, j, txn):
    step = j.get("step")
    canonical = Path(root) / j["canonical"]
    canonical_ctx = Path(root) / j["canonicalContext"]
    newdir = txn / "new"
    if j.get("step") == "prepared" and not active_path(root).is_file():
        # 提交点（active 指针原子创建）之前崩溃：回滚并保持无 active
        shutil.rmtree(txn, ignore_errors=True)
        return
    if not active_path(root).is_file():
        atomic_json(active_path(root), {
            "path": j["canonical"], "candidateId": j["candidateId"],
            "revision": j["revision"], "ctxHash": j["ctxHash"], "candHash": j["candHash"],
        })
    if not canonical.is_file() and (newdir / canonical.name).is_file():
        move_no_replace(newdir / canonical.name, canonical)
    if not canonical_ctx.is_file() and (newdir / canonical_ctx.name).is_file():
        move_no_replace(newdir / canonical_ctx.name, canonical_ctx)
    if not canonical.is_file() or not canonical_ctx.is_file():
        raise MemError(E_PROTECTED, "INITIAL_PUBLISH 恢复失败：canonical 文件不完整")
    shutil.rmtree(txn, ignore_errors=True)


def recover_replace(root, j, txn):
    step = j.get("step")
    if step == "prepared":
        # 提交点（COMMITTED）之前崩溃：回滚，旧版与 active 指针保持不变
        shutil.rmtree(txn, ignore_errors=True)
        return
    canonical = Path(root) / j["canonical"]
    canonical_ctx = Path(root) / j["canonicalContext"]
    newdir = txn / "new"
    old_cand = Path(root) / j["oldCandidate"]
    old_ctx = Path(root) / j["oldContext"]
    # 提交点已过：active 指针是唯一权威，幂等写回新版修订与摘要
    atomic_json(active_path(root), {
        "path": j["canonical"], "candidateId": j["candidateId"],
        "revision": j["revision"], "ctxHash": j["ctxHash"], "candHash": j["candHash"],
    })
    base = "%s.r%s" % (j["date"], j["oldRevision"])
    # 只有 step=committed（旧版尚未被新版覆盖）时才归档旧版；
    # published_* 阶段 pending/canonical 里已是新版，绝不能当旧版归档。
    if step == "committed":
        archive_old_candidate(root, old_cand, old_ctx, base,
                              "%s@%s" % (j["candidateId"], j["revision"]),
                              j["confirmer"], j["confirmTime"], j["confirmStr"])
    if not canonical.is_file() and (newdir / canonical.name).is_file():
        move_no_replace(newdir / canonical.name, canonical)
    if step == "committed":
        maybe_crash("replace.publish_new")
    if not canonical_ctx.is_file() and (newdir / canonical_ctx.name).is_file():
        move_no_replace(newdir / canonical_ctx.name, canonical_ctx)
    if step in {"committed", "published_candidate"}:
        maybe_crash("replace.publish_context")
    for key in ("stagedCandidate", "stagedContext"):
        p = Path(root) / j[key]
        if p.is_file():
            p.unlink()
    if not canonical.is_file() or not canonical_ctx.is_file():
        raise MemError(E_PROTECTED, "REPLACE 恢复失败：canonical 文件不完整")
    shutil.rmtree(txn, ignore_errors=True)


def recover_reject(root, j, txn):
    if j.get("step") == "prepared":
        shutil.rmtree(txn, ignore_errors=True)
        return
    base = "%s.r%s" % (j["date"], j["revision"])
    staged_cand = Path(root) / j["stagedCandidate"]
    staged_ctx = Path(root) / j["stagedContext"]
    archived_cand = reviewed_dir(root) / (base + ".md")
    archived_ctx = reviewed_dir(root) / (base + ".context.md")
    payload_cand = txn / "new-candidate.md"
    payload_ctx = txn / "new-context.md"
    if not all(HEX64.match(j.get(k, "")) for k in ("candidateHash", "contextHash")):
        raise MemError(E_PROTECTED, "REJECT_STAGED 事务摘要缺失或损坏")
    if payload_cand.is_file():
        write_bytes_no_replace(archived_cand, payload_cand.read_bytes())
    elif not archived_cand.is_file() or sha(archived_cand.read_bytes()) != j["candidateHash"]:
        raise MemError(E_PROTECTED, "REJECT_STAGED 候选快照缺失或损坏")
    if payload_ctx.is_file():
        write_bytes_no_replace(archived_ctx, payload_ctx.read_bytes())
    elif not archived_ctx.is_file() or sha(archived_ctx.read_bytes()) != j["contextHash"]:
        raise MemError(E_PROTECTED, "REJECT_STAGED context 快照缺失或损坏")
    validate(root, archived_cand, archived_ctx, mode="internal", snapshot_only=True)
    for path in (staged_ctx, staged_cand):
        if path.exists():
            path.unlink()
    shutil.rmtree(txn, ignore_errors=True)


def cmd_recover(args):
    root = Path(args.repo_root).resolve()
    os.environ["PROJECT_MEMORY_RECOVERING"] = "1"
    for jp in list_journals(root):
        txn = jp.parent
        try:
            j = json.loads(read_text(jp))
        except (ValueError, MemError) as e:
            raise MemError(E_PROTECTED, "事务日志损坏，失败关闭：%s" % e)
        phase = j.get("phase")
        if j.get("step") == "done":
            shutil.rmtree(txn, ignore_errors=True)
            continue
        if phase == "INITIAL_PUBLISH":
            recover_initial(root, j, txn)
        elif phase == "REPLACE":
            recover_replace(root, j, txn)
        elif phase == "ARCHIVE":
            recover_archive(root, j, txn)
        elif phase == "REJECT_STAGED":
            recover_reject(root, j, txn)
        else:
            raise MemError(E_PROTECTED, "未知事务阶段：%s" % phase)
    if not list_journals(root) and not active_path(root).is_file():
        rebuilt = rebuild_active(root)
        if rebuilt:
            atomic_json(active_path(root), rebuilt)
    return OK


def cmd_status(args):
    root = Path(args.repo_root).resolve()
    active = load_active(root, required=False)
    obj = {"active": active, "pending": sorted(p.name for p in pending_dir(root).glob("*.md")),
           "staging": sorted(p.name for p in staging_dir(root).glob("*.md")),
           "reviewed": sorted(p.name for p in reviewed_dir(root).glob("*.md")),
           "journals": [p.parent.name for p in list_journals(root)]}
    print(json.dumps(obj, ensure_ascii=False, indent=2))
    return OK


def cmd_validate_config(args):
    print(json.dumps(current_config().normalized(), ensure_ascii=False,
                     indent=2, sort_keys=True))
    return OK


def cmd_verify_package(args):
    print(json.dumps(verify_package(args.package_dir or PACKAGE_DIR),
                     ensure_ascii=False, indent=2, sort_keys=True))
    return OK


def cmd_init(args):
    """幂等初始化项目配置与目录骨架；只创建不覆盖，不写任何项目事实。"""
    root = Path(args.repo_root).resolve()
    if not root.is_dir():
        raise MemError(E_INPUT, "repo-root 不是目录：%s" % root)
    package_dir = Path(args.package_dir or PACKAGE_DIR).resolve()
    package = verify_package(package_dir)

    if args.config or (root / CONFIG_FILENAME).is_file():
        cfg = load_config(root, args.config, allow_legacy=False)
        set_config(cfg)
        config_source, config_content = cfg.source, None
    else:
        cfg = parse_config(root, json.loads(json.dumps(INIT_CONFIG_TEMPLATE)))
        cfg.source = CONFIG_FILENAME
        set_config(cfg)
        config_source = CONFIG_FILENAME
        config_content = json.dumps(INIT_CONFIG_TEMPLATE, ensure_ascii=False, indent=2) + "\n"

    template_path = package_dir / TEMPLATE_REL
    if not template_path.is_file():
        raise MemError(E_PROTECTED, "框架包缺通用候选模板：%s" % TEMPLATE_REL)
    template_text = template_path.read_text(encoding="utf-8")

    plans = []
    dirs = [cfg.memory_root, cfg.worklog_root]
    dirs += [cfg.memory_root + "/" + k for k in
             ("pending", "staging", "reviewed", "templates", ".runtime")]
    files = [
        (cfg.paths["projectRules"], INIT_PLACEHOLDERS["projectRules"]),
        (cfg.paths["candidateTemplate"], template_text),
        (cfg.paths["worklogIndex"], INIT_PLACEHOLDERS["worklogIndex"]),
        (cfg.paths["memoryIndex"], INIT_PLACEHOLDERS["memoryIndex"]),
        (cfg.paths["status"], INIT_PLACEHOLDERS["status"]),
        (cfg.paths["aiPolicy"], INIT_PLACEHOLDERS["aiPolicy"]),
    ]
    files += [(rel, INIT_PLACEHOLDERS["formalIndex"])
              for rel in cfg.paths["formalIndexes"]]
    for rel, _ in files:
        dirs.append(Path(rel).parent.as_posix())
    if config_content is not None:
        files.append((CONFIG_FILENAME, config_content))
    plans += [("dir", rel, None) for rel in dirs]
    plans += [("file", rel, content) for rel, content in files]

    seen, unique = set(), []
    for kind, rel, content in plans:
        rel = rel.rstrip("/")
        if rel in ("", ".") or (kind, rel) in seen:
            continue
        seen.add((kind, rel))
        check_rel(rel)
        safe_path(root, rel)
        unique.append((kind, rel, content))
    plans = unique

    ignore_line = cfg.memory_root + "/.runtime/"
    gi = root / ".gitignore"
    if gi.is_file():
        gi_text = gi.read_text(encoding="utf-8")
        gi_action = "unchanged" if ignore_line in gi_text.splitlines() else "append"
    else:
        gi_text, gi_action = "", "create"

    create, existing = [], []
    for kind, rel, _ in plans:
        (existing if safe_path(root, rel).exists() else create).append(rel)
    if gi_action != "unchanged":
        create.append(".gitignore (%s)" % gi_action)
    else:
        existing.append(".gitignore")

    result = {"ok": True, "dryRun": bool(args.dry_run), "configSource": config_source,
              "frameworkVersion": package["frameworkVersion"],
              "create": create, "existing": existing, "gitignore": gi_action}
    if args.dry_run:
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
        return OK

    for kind, rel, content in plans:
        target = safe_path(root, rel)
        if kind == "dir":
            target.mkdir(parents=True, exist_ok=True)
        elif not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                with open(target, "x", encoding="utf-8", newline="\n") as f:
                    f.write(content)
            except FileExistsError:
                pass
    if gi_action == "create":
        with open(gi, "x", encoding="utf-8", newline="\n") as f:
            f.write(ignore_line + "\n")
    elif gi_action == "append":
        with open(gi, "a", encoding="utf-8", newline="\n") as f:
            if gi_text and not gi_text.endswith("\n"):
                f.write("\n")
            f.write(ignore_line + "\n")
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return OK


def build_parser():
    p = argparse.ArgumentParser(description="工程记忆系统通用工具（daily-review-v1）")
    sub = p.add_subparsers(dest="cmd", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo-root", required=True)
    common.add_argument("--config", help="项目配置路径（相对 --repo-root 或绝对路径）")

    q = sub.add_parser("validate-config", parents=[common],
                       help="校验项目配置并输出规范化结果")
    q.set_defaults(func=cmd_validate_config)

    q = sub.add_parser("verify-package", help="校验框架副本完整性（VERSION + MANIFEST）")
    q.add_argument("--package-dir")
    q.set_defaults(func=cmd_verify_package)

    q = sub.add_parser("init", parents=[common],
                       help="幂等初始化项目配置与目录骨架（只创建不覆盖）")
    q.add_argument("--dry-run", action="store_true")
    q.add_argument("--package-dir")
    q.set_defaults(func=cmd_init)

    q = sub.add_parser("prepare", parents=[common])
    q.add_argument("--date", required=True)
    q.add_argument("--include", action="append", default=[])
    q.add_argument("--target", action="append", default=[])
    q.add_argument("--output")
    q.set_defaults(func=cmd_prepare)

    q = sub.add_parser("check", parents=[common])
    q.add_argument("--context", required=True)
    q.add_argument("candidate")
    q.set_defaults(func=cmd_check)

    q = sub.add_parser("publish", parents=[common])
    q.add_argument("--candidate", required=True)
    q.add_argument("--context", required=True)
    q.set_defaults(func=cmd_publish)

    q = sub.add_parser("replace", parents=[common])
    q.add_argument("--candidate", required=True)
    q.add_argument("--context", required=True)
    q.set_defaults(func=cmd_replace)

    q = sub.add_parser("reject", parents=[common])
    q.add_argument("--candidate", required=True)
    q.add_argument("--context", required=True)
    q.add_argument("--reason", required=True)
    q.add_argument("--confirmer", required=True)
    q.add_argument("--confirm-time", required=True)
    q.set_defaults(func=cmd_reject)

    q = sub.add_parser("archive", parents=[common])
    q.set_defaults(func=cmd_archive)

    q = sub.add_parser("recover", parents=[common])
    q.set_defaults(func=cmd_recover)

    q = sub.add_parser("status", parents=[common])
    q.set_defaults(func=cmd_status)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if args.cmd in ("verify-package", "init"):
            set_config(LEGACY_CONFIG)
        else:
            cfg = load_config(args.repo_root, args.config,
                              allow_legacy=(args.cmd != "validate-config"))
            set_config(cfg)
            if cfg.legacy:
                print(LEGACY_DEPRECATION, file=sys.stderr)
        return args.func(args)
    except MemError as e:
        print("[error] %s" % e.msg, file=sys.stderr)
        return e.code
    except CrashInjected as e:
        print("[crash-injected] %s" % e, file=sys.stderr)
        return E_INTERNAL
    except OSError as e:
        print("[internal] %s" % e, file=sys.stderr)
        return E_INTERNAL


if __name__ == "__main__":
    sys.exit(main())
