#!/usr/bin/env python3
"""Consistency checker for hardware-description/v1 documents.

Validates structural and referential integrity of a hardware-description.json
produced by the hardware-intake skill. It does NOT verify that an excerpt really
appears on the cited page: that requires looking at the source.

Usage:
    python check_description.py <description.json> [--root <source-dir>]
                               [--questions <review-questions.json>]
                               [--layout <source-dir>]
                               [--strict] [--json]

    python check_description.py --layout <source-dir>     # layout check only

The source directory is expected to follow the fixed intake layout:

    <source-dir>/
      input/
        sche/        schematics
        datasheet/   device manuals
        descript/    written notes and descriptions
      output/        hardware-description.json, review-questions.json

Exit codes:
    0  no errors (warnings allowed unless --strict)
    1  errors found
    2  usage error
    3  file missing / not valid JSON
"""

import argparse
import json
import os
import re
import sys

ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]*$")
SHA_RE = re.compile(r"^[A-Fa-f0-9]{64}$")

DOC_STATUS = {"completed", "needs_review", "conflict"}
FACT_STATUS = {"confirmed", "inferred", "needs_review", "conflict"}
SOURCE_TYPE = {"pdf", "image", "text", "other"}
IFACE_KIND = {"spi", "i2c", "uart", "can", "gpio", "adc", "pwm", "other"}
MCU_CATEGORIES = {"mcu", "microcontroller", "microcontroller unit", "mcu / soc", "soc"}
SEVERITY = {"info", "warning", "blocking"}
ISSUE_STATUS = {"open", "resolved"}
QUESTION_STATUS = {"open", "answered"}
QUESTION_KEYS = {"id", "question", "affected_fields", "candidates",
                 "recommendation", "impact", "status", "issue_id"}
CANDIDATE_KEYS = {"value", "evidence"}

TOP_KEYS = {
    "schema_version", "document_id", "status", "sources", "target",
    "components", "nets", "interfaces", "power_domains", "constraints", "issues",
}
TOP_REQUIRED = sorted(TOP_KEYS)

TARGET_KEYS = {"part_number", "family", "package", "mcu", "status", "source_refs", "evidence"}
MCU_KEYS = {"vendor", "core", "fpu", "float_abi", "toolchain_family", "endianness", "memory"}
MCU_TEXT_FACTS = ("vendor", "core", "fpu", "float_abi", "toolchain_family", "endianness")
MEMORY_KEYS = {"flash", "ram"}
MEMORY_REGION_KEYS = {"base_address", "size_bytes"}
COMPONENT_KEYS = {"id", "reference", "category", "manufacturer", "part_number",
                  "status", "source_refs", "evidence"}
MEMBER_KEYS = {"component_id", "pin", "signal", "role", "status", "source_refs", "evidence"}
NET_KEYS = {"id", "name", "members", "status", "source_refs", "evidence"}
IFACE_KEYS = {"id", "kind", "device_id", "controller", "signals", "configuration",
              "status", "source_refs", "evidence"}
POWER_KEYS = {"id", "name", "voltage_v", "status", "source_refs", "evidence"}
CONSTRAINT_KEYS = {"id", "description", "status", "source_refs", "evidence"}
ISSUE_KEYS = {"id", "severity", "description", "affected_fields", "source_refs",
              "evidence", "status"}
FACT_KEYS = {"value", "status", "source_refs", "evidence", "reason"}
EVIDENCE_KEYS = {"source_id", "locator", "excerpt"}
LOCATOR_KEYS = {"page", "region", "line_start", "line_end"}


class Report:
    def __init__(self):
        self.errors = []
        self.warnings = []

    def error(self, path, message):
        self.errors.append({"path": path, "message": message})

    def warn(self, path, message):
        self.warnings.append({"path": path, "message": message})

    def unknown(self, path, obj, allowed):
        if not isinstance(obj, dict):
            return
        for key in obj:
            if key not in allowed:
                self.error(path, "unexpected key %r" % key)


def is_fact(obj):
    return isinstance(obj, dict) and "value" in obj


def check_id(report, path, value, known_ids=None):
    if not isinstance(value, str) or not ID_RE.match(value):
        report.error(path, "id must match ^[A-Za-z][A-Za-z0-9_.-]*$, got %r" % (value,))
        return False
    if known_ids is not None and value not in known_ids:
        report.error(path, "id %r is not declared in sources" % value)
        return False
    return True


def check_locator(report, path, loc):
    if not isinstance(loc, dict):
        report.error(path, "locator must be an object")
        return
    report.unknown(path, loc, LOCATOR_KEYS)
    has_anchor = False

    if "page" in loc:
        has_anchor = True
        page = loc["page"]
        if not isinstance(page, int) or isinstance(page, bool) or page < 1:
            report.error(path + ".page", "page must be an integer >= 1 (1-based)")
    if "region" in loc:
        has_anchor = True
        region = loc["region"]
        if not isinstance(region, list) or len(region) != 4:
            report.error(path + ".region", "region must be [left, top, right, bottom]")
        elif any(isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0 for v in region):
            report.error(path + ".region", "region values must be numbers >= 0")
        elif region[2] <= region[0] or region[3] <= region[1]:
            report.error(path + ".region", "region requires right > left and bottom > top")
    for key in ("line_start", "line_end"):
        if key in loc:
            has_anchor = True
            value = loc[key]
            if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                report.error(path + "." + key, "%s must be an integer >= 1 (1-based)" % key)
    if "line_start" in loc and "line_end" in loc:
        if isinstance(loc["line_start"], int) and isinstance(loc["line_end"], int):
            if loc["line_end"] < loc["line_start"]:
                report.error(path, "line_end must be >= line_start")
    if not has_anchor:
        report.error(path, "locator needs at least one of page, region, line_start, line_end")


def check_evidence(report, path, ev, source_ids):
    if not isinstance(ev, dict):
        report.error(path, "evidence entry must be an object")
        return
    report.unknown(path, ev, EVIDENCE_KEYS)
    if "source_id" not in ev:
        report.error(path, "missing source_id")
    else:
        check_id(report, path + ".source_id", ev["source_id"], source_ids)
    if "locator" not in ev:
        report.error(path, "missing locator")
    else:
        check_locator(report, path + ".locator", ev["locator"])
    excerpt = ev.get("excerpt")
    if excerpt is not None and not isinstance(excerpt, str):
        report.error(path + ".excerpt", "excerpt must be a string or null")


def check_evidence_list(report, path, items, source_ids, required=True):
    if not isinstance(items, list):
        report.error(path, "evidence must be an array")
        return []
    if required and not items:
        report.error(path, "evidence must not be empty")
    for index, ev in enumerate(items):
        check_evidence(report, "%s[%d]" % (path, index), ev, source_ids)
    return items


def check_source_refs(report, path, refs, source_ids):
    if not isinstance(refs, list):
        report.error(path, "source_refs must be an array")
        return []
    if not refs:
        report.error(path, "source_refs must not be empty")
    seen = set()
    for index, ref in enumerate(refs):
        sub = "%s[%d]" % (path, index)
        if check_id(report, sub, ref, source_ids):
            if ref in seen:
                report.error(sub, "duplicate source_ref %r" % ref)
            seen.add(ref)
    return list(seen)


def check_status(report, path, value):
    if value not in FACT_STATUS:
        report.error(path, "status must be one of %s, got %r"
                     % (sorted(FACT_STATUS), value))


def check_evidence_backed(report, path, obj, source_ids):
    """Validate status/source_refs/evidence triple shared by most nodes."""
    check_status(report, path + ".status", obj.get("status"))
    refs = check_source_refs(report, path + ".source_refs", obj.get("source_refs"), source_ids)
    ev_list = check_evidence_list(report, path + ".evidence", obj.get("evidence"), source_ids)
    ev_sources = {ev.get("source_id") for ev in ev_list if isinstance(ev, dict)}
    for ref in refs:
        if ref not in ev_sources:
            report.error(path + ".source_refs",
                         "source_ref %r has no matching evidence entry" % ref)
    return ev_list


def collect_mcu_ids(components):
    """Component ids categorised as the MCU.

    The device-to-MCU link is the whole point of this layer: a driver cannot be
    written unless every device signal resolves to a controller pin, so the
    checker has to know which component plays that role.
    """
    ids = set()
    for comp in components:
        if not isinstance(comp, dict):
            continue
        category = comp.get("category")
        if not isinstance(category, dict):
            continue
        value = category.get("value")
        cid = comp.get("id")
        if (isinstance(value, str) and value.strip().lower() in MCU_CATEGORIES
                and isinstance(cid, str)):
            ids.add(cid)
    return ids


def check_pin_links(report, interfaces, net_members, mcu_ids):
    """Every device signal that claims a controller must land on an MCU pin.

    Two cases are deliberately different:

    - `controller` names a peripheral (I2C1, USART2, ...): the description says
      the MCU drives this bus, so a signal net without an MCU member is a
      contradiction — the driver has no pin to configure. Error.
    - `controller` is null: the link may be peer-to-peer (CH340 USB pair, a
      connector wired to a device) and legitimately bypass the MCU. Only a bus
      kind that cannot work without a controller gets a warning.
    """
    bus_kinds = {"spi", "i2c", "uart", "can", "pwm", "adc", "gpio"}
    for index, iface in enumerate(interfaces):
        if not isinstance(iface, dict):
            continue
        signals = iface.get("signals")
        if not isinstance(signals, dict):
            continue
        controller = iface.get("controller")
        ctrl = controller.get("value") if isinstance(controller, dict) else controller
        claims_mcu = (isinstance(ctrl, str)
                      and ctrl.strip().lower() not in ("", "none", "n/a", "null"))
        if not claims_mcu:
            if iface.get("kind") in bus_kinds:
                report.warn("$.interfaces[%d]" % index,
                            "kind is %r but no controller is recorded; the device-to-MCU "
                            "link cannot be verified" % iface.get("kind"))
            continue
        for role, nid in signals.items():
            if not isinstance(nid, str) or nid not in net_members:
                continue                      # unknown/unchecked net: reported already
            members = net_members[nid]
            mcu_members = [m for m in members if m[0] in mcu_ids]
            path = "$.interfaces[%d].signals.%s" % (index, role)
            if not mcu_members:
                report.error(path,
                             "net %r reaches no MCU pin, but the interface claims controller "
                             "%r; the driver cannot be generated without the controller side"
                             % (nid, ctrl))
                continue
            pin = mcu_members[0][1]
            if not isinstance(pin, dict) or pin.get("value") in (None, ""):
                report.error(path, "MCU member on net %r has no pin value" % nid)


def check_fact(report, path, fact, source_ids, required=True):
    if fact is None:
        if required:
            report.error(path, "fact must not be null")
        return None
    if not isinstance(fact, dict):
        report.error(path, "fact must be an object")
        return None
    report.unknown(path, fact, FACT_KEYS)
    for key in ("value", "status", "source_refs", "evidence"):
        if key not in fact:
            report.error(path, "missing required key %r" % key)
    if fact.get("value") is None or fact.get("value") == "":
        report.error(path + ".value", "value must not be null or empty")
    check_status(report, path + ".status", fact.get("status"))
    check_evidence_backed(report, path, fact, source_ids)
    reason = fact.get("reason")
    if fact.get("status") == "inferred" and not (isinstance(reason, str) and reason.strip()):
        report.error(path + ".reason", "inferred fact needs a non-empty reason")
    if fact.get("status") == "conflict":
        evidence = fact.get("evidence")
        if isinstance(evidence, list) and len(evidence) < 2:
            report.error(path + ".evidence",
                         "conflict fact needs at least two evidence entries")
    if reason is not None and not isinstance(reason, str):
        report.error(path + ".reason", "reason must be a string or null")
    return fact.get("value")


def check_mcu_capabilities(report, path, mcu, source_ids):
    """Validate the optional target.mcu MCU capability block (all fields required once present)."""
    if not isinstance(mcu, dict):
        report.error(path, "mcu must be an object or null")
        return
    report.unknown(path, mcu, MCU_KEYS)
    for key in sorted(MCU_KEYS):
        if key not in mcu:
            report.error(path, "missing required key %r" % key)
    for key in MCU_TEXT_FACTS:
        value = check_fact(report, path + "." + key, mcu.get(key), source_ids, required=False)
        if value is not None and (not isinstance(value, str) or not value.strip()):
            report.error(path + "." + key + ".value", "must be a non-empty string")
    endianness = check_fact(report, path + ".endianness", mcu.get("endianness"),
                            source_ids, required=False)
    if endianness is not None and endianness not in {"little", "big"}:
        report.error(path + ".endianness.value", "must be 'little' or 'big'")
    memory = mcu.get("memory")
    if memory is None:
        return
    if not isinstance(memory, dict):
        report.error(path + ".memory", "memory must be an object")
        return
    report.unknown(path + ".memory", memory, MEMORY_KEYS)
    for kind in sorted(MEMORY_KEYS):
        kind_path = path + ".memory." + kind
        if kind not in memory:
            report.error(path + ".memory", "missing required key %r" % kind)
            continue
        regions = memory.get(kind)
        if not isinstance(regions, list) or not regions:
            report.error(kind_path, "must be a non-empty array of memory regions")
            continue
        for index, region in enumerate(regions):
            region_path = "%s[%d]" % (kind_path, index)
            if not isinstance(region, dict):
                report.error(region_path, "memory region must be an object")
                continue
            report.unknown(region_path, region, MEMORY_REGION_KEYS)
            for key in sorted(MEMORY_REGION_KEYS):
                if key not in region:
                    report.error(region_path, "missing required key %r" % key)
            for key in ("base_address", "size_bytes"):
                value = check_fact(report, region_path + "." + key, region.get(key),
                                   source_ids, required=False)
                if value is None:
                    continue
                if not isinstance(value, int) or isinstance(value, bool):
                    report.error(region_path + "." + key + ".value",
                                 "must be a non-negative integer number of bytes")
                elif key == "base_address" and value < 0:
                    report.error(region_path + "." + key + ".value",
                                 "must be a non-negative integer number of bytes")
                elif key == "size_bytes" and value <= 0:
                    report.error(region_path + "." + key + ".value",
                                 "must be a positive integer number of bytes")


def check_questions(report, questions, source_ids, issue_ids, blocking_open):
    """Cross-check review-questions.json against the description."""
    if not isinstance(questions, list):
        report.error("review-questions", "top-level value must be an array")
        return
    seen = set()
    covered_issues = set()
    answered_issues = set()
    for index, item in enumerate(questions):
        path = "$questions[%d]" % index
        if not isinstance(item, dict):
            report.error(path, "question must be an object")
            continue
        report.unknown(path, item, QUESTION_KEYS)
        for key in ("id", "question", "affected_fields", "candidates",
                    "recommendation", "impact", "status"):
            if key not in item:
                report.error(path, "missing required key %r" % key)
        qid = item.get("id")
        if check_id(report, path + ".id", qid):
            if qid in seen:
                report.error(path + ".id", "duplicate question id %r" % qid)
            seen.add(qid)
        text = item.get("question")
        if not isinstance(text, str) or not text.strip():
            report.error(path + ".question", "question must be a non-empty string")
        fields = item.get("affected_fields")
        if not isinstance(fields, list) or not all(isinstance(f, str) for f in fields):
            report.error(path + ".affected_fields", "must be an array of strings")
        if item.get("status") not in QUESTION_STATUS:
            report.error(path + ".status",
                         "status must be one of %s" % sorted(QUESTION_STATUS))
        impact = item.get("impact")
        if not isinstance(impact, str) or not impact.strip():
            report.error(path + ".impact", "impact must state why the answer matters")
        candidates = item.get("candidates")
        if not isinstance(candidates, list):
            report.error(path + ".candidates", "must be an array (use [] when none)")
            candidates = []
        for cindex, candidate in enumerate(candidates):
            cpath = "%s.candidates[%d]" % (path, cindex)
            if not isinstance(candidate, dict):
                report.error(cpath, "candidate must be an object")
                continue
            report.unknown(cpath, candidate, CANDIDATE_KEYS)
            if "value" not in candidate:
                report.error(cpath, "missing required key 'value'")
            if "evidence" not in candidate:
                report.error(cpath, "missing required key 'evidence'")
            else:
                check_evidence_list(report, cpath + ".evidence",
                                    candidate["evidence"], source_ids, required=False)
        issue_id = item.get("issue_id")
        if issue_id is not None:
            if check_id(report, path + ".issue_id", issue_id):
                if issue_id not in issue_ids:
                    report.error(path + ".issue_id", "unknown issue id %r" % issue_id)
                else:
                    covered_issues.add(issue_id)
                    if item.get("status") == "answered":
                        answered_issues.add(issue_id)
    for issue_id in blocking_open:
        if issue_id not in covered_issues:
            report.warn("$issues",
                        "blocking issue %r has no review question; add one or state "
                        "the assumption in the report" % issue_id)
        elif issue_id in answered_issues:
            report.error("$issues",
                         "blocking issue %r is still open but its review question is "
                         "marked answered; apply the answer first" % issue_id)


INPUT_ROOT = "input"
INPUT_DIRS = ["sche", "datasheet", "descript"]
OUTPUT_DIR = "output"
SOURCE_PREFIXES = tuple("input/%s/" % name for name in INPUT_DIRS)


def check_layout(report, root):
    """Verify the fixed intake layout and return the files found under input/."""
    found = []
    if not os.path.isdir(root):
        report.error("layout", "source directory does not exist: %s" % root)
        return found

    input_root = os.path.join(root, INPUT_ROOT)
    if not os.path.isdir(input_root):
        report.error("layout", "missing input/ directory under %s" % root)
    else:
        for name in INPUT_DIRS:
            path = os.path.join(input_root, name)
            if not os.path.isdir(path):
                report.warn("layout", "missing expected subdirectory input/%s/" % name)
            elif not os.listdir(path):
                report.warn("layout.input.%s" % name, "subdirectory is empty")
            else:
                for dirpath, _dirnames, filenames in os.walk(path):
                    for filename in sorted(filenames):
                        rel = os.path.relpath(os.path.join(dirpath, filename), root)
                        found.append(rel.replace(os.sep, "/"))

    if not os.path.isdir(os.path.join(root, OUTPUT_DIR)):
        report.warn("layout", "missing output/ directory; results belong here, not in input/")

    for entry in sorted(os.listdir(root)):
        full = os.path.join(root, entry)
        if os.path.isfile(full):
            report.warn("layout", "loose file at the source root: %s" % entry)
        elif os.path.isdir(full) and entry not in (INPUT_ROOT, OUTPUT_DIR):
            report.warn("layout", "unexpected directory at the source root: %s" % entry)
    return found


def check_source_paths(report, sources, layout_files):
    """Every source path must sit under input/sche, input/datasheet or input/descript."""
    declared = set()
    for index, src in enumerate(sources):
        if not isinstance(src, dict):
            continue
        rel = src.get("path")
        if not isinstance(rel, str) or not rel.strip():
            continue
        norm = rel.replace("\\", "/").lstrip("./")
        declared.add(norm)
        if not norm.startswith(SOURCE_PREFIXES):
            report.warn("$.sources[%d].path" % index,
                        "path is not under input/sche/, input/datasheet/ or "
                        "input/descript/: %s" % rel)
        if layout_files is not None and norm not in layout_files:
            report.error("$.sources[%d].path" % index,
                         "file is not present under the fixed layout: %s" % rel)
    if layout_files is not None:
        unused = [f for f in layout_files if f not in declared]
        for rel in unused:
            report.warn("layout", "input file not referenced as a source: %s" % rel)


def finish(report, args, extra=None):
    if args.json:
        payload = {"errors": report.errors, "warnings": report.warnings}
        if extra:
            payload.update(extra)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        for item in report.errors:
            print("ERROR %s: %s" % (item["path"], item["message"]))
        for item in report.warnings:
            print("WARN  %s: %s" % (item["path"], item["message"]))
        print("\n%d error(s), %d warning(s)" % (len(report.errors), len(report.warnings)))
    if report.errors or (args.strict and report.warnings):
        return 1
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("description", nargs="?",
                        help="path to hardware-description.json (omit for --layout only)")
    parser.add_argument("--root", help="source directory used to resolve source paths")
    parser.add_argument("--questions", help="path to review-questions.json to cross-check")
    parser.add_argument("--layout", help="source directory to check against the sche/datasheet/descript layout")
    parser.add_argument("--strict", action="store_true",
                        help="treat warnings as errors")
    parser.add_argument("--json", action="store_true", help="emit a JSON report")
    args = parser.parse_args(argv)
    if not args.description and not args.layout:
        parser.error("provide a description file, --layout, or both")
    if args.layout and not args.root:
        args.root = args.layout

    report = Report()
    layout_files = check_layout(report, args.layout) if args.layout else None
    if args.description is None:
        return finish(report, args)

    try:
        with open(args.description, "r", encoding="utf-8") as handle:
            doc = json.load(handle)
    except FileNotFoundError:
        print("error: file not found: %s" % args.description, file=sys.stderr)
        return 3
    except json.JSONDecodeError as exc:
        print("error: invalid JSON in %s: %s" % (args.description, exc), file=sys.stderr)
        return 3

    if not isinstance(doc, dict):
        print("error: top-level value must be an object", file=sys.stderr)
        return 3

    report.unknown("$", doc, TOP_KEYS)
    for key in TOP_REQUIRED:
        if key not in doc:
            report.error("$", "missing required key %r" % key)
    if doc.get("schema_version") != "hardware-description/v1":
        report.error("$.schema_version", "must be 'hardware-description/v1'")
    check_id(report, "$.document_id", doc.get("document_id"))
    if doc.get("status") not in DOC_STATUS:
        report.error("$.status", "status must be one of %s" % sorted(DOC_STATUS))

    # --- sources -----------------------------------------------------------
    source_ids = set()
    sources = doc.get("sources")
    if not isinstance(sources, list):
        report.error("$.sources", "must be an array")
        sources = []
    for index, src in enumerate(sources):
        path = "$.sources[%d]" % index
        if not isinstance(src, dict):
            report.error(path, "source must be an object")
            continue
        report.unknown(path, src, {"id", "path", "type", "sha256", "description"})
        for key in ("id", "path", "type"):
            if key not in src:
                report.error(path, "missing required key %r" % key)
        sid = src.get("id")
        if check_id(report, path + ".id", sid):
            if sid in source_ids:
                report.error(path + ".id", "duplicate source id %r" % sid)
            source_ids.add(sid)
        rel = src.get("path")
        if not isinstance(rel, str) or not rel.strip():
            report.error(path + ".path", "path must be a non-empty string")
        elif os.path.isabs(rel):
            report.warn(path + ".path", "path should be relative to the source directory")
        elif args.root:
            if not os.path.exists(os.path.join(args.root, rel)):
                report.error(path + ".path", "file not found under --root: %s" % rel)
        if src.get("type") not in SOURCE_TYPE:
            report.error(path + ".type", "type must be one of %s" % sorted(SOURCE_TYPE))
        sha = src.get("sha256")
        if sha is not None and not (isinstance(sha, str) and SHA_RE.match(sha)):
            report.error(path + ".sha256", "sha256 must be 64 hex chars or null")

    if args.layout:
        check_source_paths(report, sources, layout_files)

    # --- target ------------------------------------------------------------
    target = doc.get("target")
    if target is not None:
        if not isinstance(target, dict):
            report.error("$.target", "target must be an object or null")
        else:
            report.unknown("$.target", target, TARGET_KEYS)
            for key in ("part_number", "status", "source_refs", "evidence"):
                if key not in target:
                    report.error("$.target", "missing required key %r" % key)
            part = check_fact(report, "$.target.part_number", target.get("part_number"),
                              source_ids, required=False)
            if part is not None and not isinstance(part, str):
                report.error("$.target.part_number.value", "part_number must be a string")
            check_fact(report, "$.target.family", target.get("family"),
                       source_ids, required=False)
            check_fact(report, "$.target.package", target.get("package"),
                       source_ids, required=False)
            if target.get("mcu") is not None:
                check_mcu_capabilities(report, "$.target.mcu", target.get("mcu"), source_ids)
            check_evidence_backed(report, "$.target", target, source_ids)

    # --- components --------------------------------------------------------
    component_ids = set()
    components = doc.get("components")
    if not isinstance(components, list):
        report.error("$.components", "must be an array")
        components = []
    for index, comp in enumerate(components):
        path = "$.components[%d]" % index
        if not isinstance(comp, dict):
            report.error(path, "component must be an object")
            continue
        report.unknown(path, comp, COMPONENT_KEYS)
        for key in COMPONENT_KEYS - {"manufacturer", "part_number"}:
            if key not in comp:
                report.error(path, "missing required key %r" % key)
        cid = comp.get("id")
        if check_id(report, path + ".id", cid):
            if cid in component_ids:
                report.error(path + ".id", "duplicate component id %r" % cid)
            component_ids.add(cid)
        check_fact(report, path + ".reference", comp.get("reference"), source_ids)
        check_fact(report, path + ".category", comp.get("category"), source_ids)
        check_fact(report, path + ".manufacturer", comp.get("manufacturer"),
                   source_ids, required=False)
        check_fact(report, path + ".part_number", comp.get("part_number"),
                   source_ids, required=False)
        check_evidence_backed(report, path, comp, source_ids)

    mcu_ids = collect_mcu_ids(components)
    if not mcu_ids:
        report.warn("$.components",
                    "no component is categorised as mcu/microcontroller; the device-to-MCU "
                    "pin link cannot be checked")

    # --- nets --------------------------------------------------------------
    net_ids = set()
    net_members = {}
    nets = doc.get("nets")
    if not isinstance(nets, list):
        report.error("$.nets", "must be an array")
        nets = []
    for index, net in enumerate(nets):
        path = "$.nets[%d]" % index
        if not isinstance(net, dict):
            report.error(path, "net must be an object")
            continue
        report.unknown(path, net, NET_KEYS)
        for key in ("id", "members", "status", "source_refs", "evidence"):
            if key not in net:
                report.error(path, "missing required key %r" % key)
        nid = net.get("id")
        if check_id(report, path + ".id", nid):
            if nid in net_ids:
                report.error(path + ".id", "duplicate net id %r" % nid)
            net_ids.add(nid)
        check_fact(report, path + ".name", net.get("name"), source_ids, required=False)
        check_evidence_backed(report, path, net, source_ids)
        members = net.get("members")
        if not isinstance(members, list):
            report.error(path + ".members", "must be an array")
            members = []
        if not members:
            report.error(path + ".members", "net needs at least one member")
        for mindex, member in enumerate(members):
            mpath = "%s.members[%d]" % (path, mindex)
            if not isinstance(member, dict):
                report.error(mpath, "member must be an object")
                continue
            report.unknown(mpath, member, MEMBER_KEYS)
            for key in ("component_id", "pin", "status", "source_refs", "evidence"):
                if key not in member:
                    report.error(mpath, "missing required key %r" % key)
            cmp_id = member.get("component_id")
            if check_id(report, mpath + ".component_id", cmp_id):
                if cmp_id not in component_ids:
                    report.error(mpath + ".component_id",
                                 "unknown component id %r" % cmp_id)
            check_fact(report, mpath + ".pin", member.get("pin"), source_ids)
            check_fact(report, mpath + ".signal", member.get("signal"),
                       source_ids, required=False)
            check_fact(report, mpath + ".role", member.get("role"),
                       source_ids, required=False)
            check_evidence_backed(report, mpath, member, source_ids)
        if isinstance(nid, str):
            net_members[nid] = [(m.get("component_id"), m.get("pin"))
                                for m in members if isinstance(m, dict)]

    # --- interfaces --------------------------------------------------------
    interface_ids = set()
    interfaces = doc.get("interfaces")
    if not isinstance(interfaces, list):
        report.error("$.interfaces", "must be an array")
        interfaces = []
    for index, iface in enumerate(interfaces):
        path = "$.interfaces[%d]" % index
        if not isinstance(iface, dict):
            report.error(path, "interface must be an object")
            continue
        report.unknown(path, iface, IFACE_KEYS)
        for key in IFACE_KEYS - {"controller", "signals", "configuration"}:
            if key not in iface:
                report.error(path, "missing required key %r" % key)
        iid = iface.get("id")
        if check_id(report, path + ".id", iid):
            if iid in interface_ids:
                report.error(path + ".id", "duplicate interface id %r" % iid)
            interface_ids.add(iid)
        if iface.get("kind") not in IFACE_KIND:
            report.error(path + ".kind", "kind must be one of %s" % sorted(IFACE_KIND))
        dev = iface.get("device_id")
        if check_id(report, path + ".device_id", dev):
            if dev not in component_ids:
                report.error(path + ".device_id", "unknown component id %r" % dev)
        check_fact(report, path + ".controller", iface.get("controller"),
                   source_ids, required=False)
        signals = iface.get("signals")
        if signals is None:
            report.error(path + ".signals", "signals is required (use {} if unknown)")
        elif not isinstance(signals, dict):
            report.error(path + ".signals", "signals must be an object")
        else:
            for role, nid in signals.items():
                spath = "%s.signals.%s" % (path, role)
                if nid is None:
                    report.warn(spath, "signal is null; downstream must treat it as unknown")
                elif check_id(report, spath, nid):
                    if nid not in net_ids:
                        report.error(spath, "unknown net id %r" % nid)
        configuration = iface.get("configuration")
        if configuration is not None and not isinstance(configuration, dict):
            report.error(path + ".configuration", "configuration must be an object or null")
        if isinstance(configuration, dict):
            unknown_cfg = [k for k, v in configuration.items() if v is None]
            if unknown_cfg and iface.get("status") == "confirmed":
                report.warn(path,
                            "status is confirmed but configuration still has null values: %s"
                            % ", ".join(sorted(unknown_cfg)))
        check_evidence_backed(report, path, iface, source_ids)

    if mcu_ids:
        check_pin_links(report, interfaces, net_members, mcu_ids)

    # --- power domains -----------------------------------------------------
    power_ids = set()
    power_domains = doc.get("power_domains")
    if not isinstance(power_domains, list):
        report.error("$.power_domains", "must be an array")
        power_domains = []
    for index, domain in enumerate(power_domains):
        path = "$.power_domains[%d]" % index
        if not isinstance(domain, dict):
            report.error(path, "power domain must be an object")
            continue
        report.unknown(path, domain, POWER_KEYS)
        for key in POWER_KEYS - {"voltage_v"}:
            if key not in domain:
                report.error(path, "missing required key %r" % key)
        did = domain.get("id")
        if check_id(report, path + ".id", did):
            if did in power_ids:
                report.error(path + ".id", "duplicate power domain id %r" % did)
            power_ids.add(did)
        name = domain.get("name")
        if not isinstance(name, str) or not name.strip():
            report.error(path + ".name", "name must be a non-empty string")
        check_fact(report, path + ".voltage_v", domain.get("voltage_v"),
                   source_ids, required=False)
        check_evidence_backed(report, path, domain, source_ids)

    # --- constraints -------------------------------------------------------
    constraint_ids = set()
    constraints = doc.get("constraints")
    if not isinstance(constraints, list):
        report.error("$.constraints", "must be an array")
        constraints = []
    for index, item in enumerate(constraints):
        path = "$.constraints[%d]" % index
        if not isinstance(item, dict):
            report.error(path, "constraint must be an object")
            continue
        report.unknown(path, item, CONSTRAINT_KEYS)
        for key in CONSTRAINT_KEYS:
            if key not in item:
                report.error(path, "missing required key %r" % key)
        cid = item.get("id")
        if check_id(report, path + ".id", cid):
            if cid in constraint_ids:
                report.error(path + ".id", "duplicate constraint id %r" % cid)
            constraint_ids.add(cid)
        check_fact(report, path + ".description", item.get("description"), source_ids)
        check_evidence_backed(report, path, item, source_ids)

    # --- issues ------------------------------------------------------------
    issue_ids = set()
    blocking_open = []
    issues = doc.get("issues")
    if not isinstance(issues, list):
        report.error("$.issues", "must be an array")
        issues = []
    for index, issue in enumerate(issues):
        path = "$.issues[%d]" % index
        if not isinstance(issue, dict):
            report.error(path, "issue must be an object")
            continue
        report.unknown(path, issue, ISSUE_KEYS)
        for key in ISSUE_KEYS - {"source_refs", "evidence"}:
            if key not in issue:
                report.error(path, "missing required key %r" % key)
        iid = issue.get("id")
        if check_id(report, path + ".id", iid):
            if iid in issue_ids:
                report.error(path + ".id", "duplicate issue id %r" % iid)
            issue_ids.add(iid)
        if issue.get("severity") not in SEVERITY:
            report.error(path + ".severity", "severity must be one of %s" % sorted(SEVERITY))
        if issue.get("status") not in ISSUE_STATUS:
            report.error(path + ".status", "status must be one of %s" % sorted(ISSUE_STATUS))
        description = issue.get("description")
        if not isinstance(description, str) or not description.strip():
            report.error(path + ".description", "description must be a non-empty string")
        fields = issue.get("affected_fields")
        if not isinstance(fields, list) or not all(isinstance(f, str) for f in fields):
            report.error(path + ".affected_fields", "must be an array of strings")
        if "source_refs" in issue:
            check_source_refs(report, path + ".source_refs", issue["source_refs"], source_ids)
        if "evidence" in issue:
            check_evidence_list(report, path + ".evidence", issue["evidence"],
                                source_ids, required=False)
        if issue.get("severity") == "blocking" and issue.get("status") == "open":
            blocking_open.append(iid)

    # --- readiness ---------------------------------------------------------
    doc_status = doc.get("status")
    if blocking_open and doc_status == "completed":
        report.error("$.status",
                     "status is 'completed' but blocking issues are still open: %s"
                     % ", ".join(str(i) for i in blocking_open))
    if doc_status == "completed":
        risky = []
        for index, comp in enumerate(components):
            if isinstance(comp, dict) and comp.get("status") in {"needs_review", "conflict"}:
                risky.append("$.components[%d]" % index)
        for index, net in enumerate(nets):
            if isinstance(net, dict) and net.get("status") in {"needs_review", "conflict"}:
                risky.append("$.nets[%d]" % index)
        for index, iface in enumerate(interfaces):
            if isinstance(iface, dict) and iface.get("status") in {"needs_review", "conflict"}:
                risky.append("$.interfaces[%d]" % index)
        if risky:
            report.warn("$.status",
                        "status is 'completed' but these nodes are not confirmed: %s"
                        % ", ".join(risky))
    if doc_status == "conflict" and not any(
            isinstance(n, dict) and n.get("status") == "conflict"
            for n in list(components) + list(nets) + list(interfaces)):
        report.warn("$.status", "document status is 'conflict' but no node is marked conflict")

    # --- review questions (optional) ---------------------------------------
    if args.questions:
        try:
            with open(args.questions, "r", encoding="utf-8") as handle:
                questions = json.load(handle)
        except FileNotFoundError:
            print("error: file not found: %s" % args.questions, file=sys.stderr)
            return 3
        except json.JSONDecodeError as exc:
            print("error: invalid JSON in %s: %s" % (args.questions, exc), file=sys.stderr)
            return 3
        check_questions(report, questions, source_ids, issue_ids, blocking_open)
    elif blocking_open:
        report.warn("$issues",
                    "blocking issues are open but no --questions file was given: %s"
                    % ", ".join(str(i) for i in blocking_open))

    # --- output ------------------------------------------------------------
    return finish(report, args, {"file": args.description})


if __name__ == "__main__":
    sys.exit(main())
