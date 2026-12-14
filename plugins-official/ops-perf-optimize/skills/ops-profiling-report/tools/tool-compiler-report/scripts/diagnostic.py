#!/usr/bin/env python3
# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Verify cited compiler evidence and render the specialist handoff from its JSON."""

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
import shlex
import sys
from tempfile import TemporaryDirectory

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL.parents[1] / "scripts"))
sys.path.insert(0, str(TOOL / "scripts"))
from compiler_evidence import ProtocolError, pointer_lookup
import report_contract
from report_common import check_receipt, read_json_with_receipt, receipt, require


ROUTES = {
    "compiled_only": "仅有编译记录",
    "source_reachable": "用例源码路径可达",
    "entry_sampled": "板上已确认内核入口，内部路径未采样定位",
    "pc_sampled": "板上 PC 已定位到指令",
    "sampled": "旧报告的设备采样，位置粒度未注明",
    "unknown": "用例路径待确认",
}


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def same_value(actual, expected):
    # JSON booleans and numbers compare equal in Python.
    return json.dumps(actual, sort_keys=True) == json.dumps(expected, sort_keys=True)


def address(value):
    if type(value) is int and value >= 0:
        return value
    require(
        isinstance(value, str) and re.fullmatch(r"0[xX][0-9a-fA-F]+|[0-9]+", value),
        "expected a numeric address",
    )
    return int(value, 16 if value.lower().startswith("0x") else 10)


def sampled_pc(cite, raw_line=None):
    if "pointer" in cite:
        field = cite["pointer"].rsplit("/", 1)[-1].lower().replace("_", "")
        require(
            field
            in {
                "pc",
                "pcaddr",
                "pcaddress",
                "rawpc",
                "currentpc",
                "pccurrent",
                "programcounter",
            },
            "device PC citation needs the sampled PC field",
        )
        return address(cite["value"])
    match = re.search(
        r"\b(?:current[ _]pc|pc(?:[ _](?:current|addr(?:ess)?))?|program_counter"
        r"|pc start:\s*0x[0-9a-f]+,\s*current)\s*[:=]\s*(0x[0-9a-f]+|[0-9]+)\b",
        cite["text"] if raw_line is None else raw_line,
        re.IGNORECASE,
    )
    require(match, "device PC citation needs a labelled sampled PC")
    return address(match[1])


def instruction_address(line):
    match = re.match(r"\s*(?:0[xX])?([0-9a-fA-F]+):\s*\S", line)
    require(match, "expected an addressed disassembly instruction")
    return int(match[1], 16)


def check_row(cite, row):
    require(isinstance(row, dict), "expected an agent-report record")
    for key in ("function", "exposure"):
        require(nonempty(cite.get(key)) and row.get(key) == cite[key], f"wrong {key}")
    for key in ("loc", "pass"):
        if key in cite:
            require(key in row and same_value(row[key], cite[key]), f"wrong {key}")
    args = cite.get("args")
    require(
        isinstance(args, list) and isinstance(row.get("args"), list), "expected args"
    )
    keys = {arg["key"] for arg in args}
    actual = [arg for arg in row["args"] if arg["key"] in keys]
    require(
        same_value(actual, args), "cited args differ from original fields or values"
    )


def check_device_command(cite, value):
    # A compile database can store argv or a quoted command. Build logs provide a line.
    if isinstance(value, dict):
        value = value.get("arguments", value.get("command"))
    argv = shlex.split(value) if isinstance(value, str) else value
    require(
        isinstance(argv, list) and all(isinstance(a, str) for a in argv),
        "expected device compiler argv",
    )
    driver, output = cite.get("driver"), cite.get("report_path")
    require(
        nonempty(driver) and nonempty(output),
        "device command needs driver and report_path",
    )
    require(
        re.fullmatch(
            r"(?:[\w.]+-)*(?:bisheng|clang(?:\+\+)?)(?:-[\d.]+)?", driver
        ),
        "expected a device compiler driver name",
    )
    # Ignore a build directory change and transparent launcher prefixes. Never run the line.
    segments = [[]]
    for word in argv:
        if word in ("&&", ";"):
            segments.append([])
        else:
            segments[-1].append(word)
    for args in segments:
        while args and (
            Path(args[0]).name in ("env", "ccache", "sccache")
            or re.fullmatch(r"\[\d+/\d+\]|[A-Za-z_]\w*=.*", args[0])
        ):
            args = args[1:]
        if not args or Path(args[0]).name != driver:
            continue
        option = "-agent-report=" + output
        if option in args[1:] or ("-agent-report", output) in zip(args, args[1:]):
            return
    raise ValueError(
        "cited command does not invoke the device driver with the report option"
    )


def check_entry(cite, value):
    entry = cite.get("kernel")
    quoted = cite.get("text", cite.get("value"))
    require(
        nonempty(entry) and isinstance(quoted, str) and isinstance(value, str),
        "entry sample needs the recorded kernel name",
    )
    entry_name = re.compile(r"(?<![\w.$])" + re.escape(entry) + r"(?![\w.$])")
    require(
        entry_name.search(quoted) and entry_name.search(value),
        "entry sample needs the recorded kernel name",
    )


def check_literal(cite, value, kind):
    if "pointer" in cite:
        require(
            "value" in cite and same_value(value, cite["value"]), "wrong JSON value"
        )
    else:
        require(
            nonempty(cite.get("text")) and cite["text"] in value,
            "quoted text missing",
        )
    if kind == "device_entry":
        check_entry(cite, value)
    if kind == "device_pc":
        require(
            sampled_pc(cite) == sampled_pc(cite, value),
            "sampled PC differs from raw event",
        )
    if kind == "load_base":
        address(cite.get("value", cite.get("text")))
        if "line" in cite:
            require(
                re.search(r"(?<!\w)" + re.escape(cite["text"]) + r"(?!\w)", value),
                "load base differs from raw address",
            )
    if kind == "instruction":
        require(
            "line" in cite
            and instruction_address(value) == instruction_address(cite["text"]),
            "cite the instruction at its original disassembly address",
        )


def check_citation(cite, value):
    kind = cite["kind"]
    if kind == "report_row":
        check_row(cite, json.loads(value))
    elif kind == "device_command":
        check_device_command(cite, value)
    elif kind in (
        "source",
        "device_sample",
        "device_entry",
        "device_pc",
        "instruction",
        "load_base",
        "text",
    ):
        check_literal(cite, value, kind)
    else:
        raise ValueError(f"unknown citation kind {kind}")


def split_file_citations(entries):
    lines, pointers = defaultdict(list), []
    for name, cite in entries:
        if "pointer" in cite:
            require(
                "line" not in cite
                and cite["kind"] != "report_row"
                and nonempty(cite["pointer"]),
                f"{name}: expected a JSON Pointer",
            )
            pointers.append((name, cite))
        else:
            number = cite.get("line")
            require(type(number) is int and number > 0, f"{name}: invalid line")
            lines[number].append((name, cite))
    return lines, pointers


def check_header(raw, path):
    header = json.loads(raw)
    require(
        isinstance(header, dict) and header.get("schema") == "agent-report",
        f"missing agent-report header in {path}",
    )


def check_line(raw, name, cite, path, number):
    try:
        check_citation(cite, raw.decode("utf-8").rstrip("\r\n"))
    except (ValueError, KeyError, TypeError) as error:
        raise ValueError(f"{name} at {path}:{number}: {error}") from error


def verify_lines(path, digest, entries, lines):
    checksum = hashlib.sha256()
    has_records = any(cite["kind"] == "report_row" for _, cite in entries)
    with Path(path).open("rb") as stream:
        for number, raw in enumerate(stream, 1):
            checksum.update(raw)
            if number == 1 and has_records:
                check_header(raw, path)
            for name, cite in lines.pop(number, []):
                check_line(raw, name, cite, path, number)
    require(not lines, f"missing cited line in {path}")
    require(checksum.hexdigest() == digest, f"evidence changed: {path}")


def verify_file(path, digest, entries):
    lines, pointers = split_file_citations(entries)
    if lines:
        verify_lines(path, digest, entries, lines)
    if pointers:
        document, bound = read_json_with_receipt(path)
        require(bound["sha256"] == digest, f"evidence changed: {path}")
        for name, cite in pointers:
            try:
                check_citation(cite, pointer_lookup(document, cite["pointer"]))
            except (ProtocolError, ValueError, KeyError, TypeError) as error:
                raise ValueError(
                    f"{name} at {path}{cite['pointer']}: {error}"
                ) from error


def cited(item, citations):
    refs = item.get("citations")
    require(
        isinstance(refs, list)
        and refs
        and all(nonempty(r) and r in citations for r in refs),
        "each finding or recommendation needs known citation IDs",
    )
    return refs


def check_pc_mapping(sample, refs, citations, sources):
    insn = sample.get("instruction")
    require(
        insn in refs and citations[insn]["kind"] == "instruction",
        "sampled PC needs a cited instruction from the matching image",
    )
    captured, disassembled = sample.get("image"), citations[insn].get("image")
    require(
        captured in sources
        and disassembled in sources
        and sources[captured] == sources[disassembled],
        "captured and disassembled images must have matching evidence receipts",
    )
    base = 0
    if "load_base" in sample:
        base_ref = sample["load_base"]
        require(
            base_ref in refs and citations[base_ref]["kind"] == "load_base",
            "load base needs a cited address",
        )
        base_cite = citations[base_ref]
        base = address(base_cite.get("value", base_cite.get("text")))
    require(
        sampled_pc(sample) == base + instruction_address(citations[insn]["text"]),
        "sampled PC differs from the mapped instruction address",
    )


def case_route_references(route, cases, proof):
    if route != "source_reachable" and len(cases) > 1:
        require(
            isinstance(proof, dict)
            and set(proof) == set(cases)
            and all(nonempty(r) for r in proof.values())
            and len(set(proof.values())) == len(cases),
            "sampled recommendations need a separate citation for each case",
        )
        return proof.items()
    return [(case, proof) for case in cases]


def check_route_samples(route, kind, case_refs, refs, citations, sources):
    sample_locations = set()
    for case, name in case_refs:
        require(
            nonempty(name) and name in refs and citations[name]["kind"] == kind,
            f"{route} needs a cited {kind} location",
        )
        sample = citations[name]
        if route in ("entry_sampled", "pc_sampled"):
            require(
                sample.get("case_id") == case, "route sample belongs to another case"
            )
            locator = (sample["path"], sample.get("line"), sample.get("pointer"))
            require(
                locator not in sample_locations,
                "each case needs its own recorded sample",
            )
            sample_locations.add(locator)
        if route == "pc_sampled":
            check_pc_mapping(sample, refs, citations, sources)


def check_route(item, citations, sources, version):
    cases, route = item.get("case_ids"), item.get("route")
    require(
        isinstance(cases, list)
        and all(nonempty(c) for c in cases)
        and nonempty(route)
        and route in ROUTES,
        "expected case_ids and an execution route",
    )
    if version == 3:
        require(
            route != "sampled",
            "distinguish entry_sampled, source_reachable and pc_sampled",
        )
    else:
        require(
            route not in ("entry_sampled", "pc_sampled"),
            "scoped sampling requires schema_version 3",
        )
    kinds = {
        "source_reachable": "source",
        "sampled": "device_sample",
        "entry_sampled": "device_entry",
        "pc_sampled": "device_pc",
    }
    if route not in kinds:
        return
    require(cases, f"{route} needs a case")
    case_refs = case_route_references(route, cases, item.get("route_citation"))
    check_route_samples(
        route, kinds[route], case_refs, item["citations"], citations, sources
    )


def verify_files(citations, sources):
    grouped = defaultdict(list)
    for name, cite in citations.items():
        require(
            nonempty(name)
            and isinstance(cite, dict)
            and nonempty(cite.get("path"))
            and cite["path"] in sources
            and nonempty(cite.get("kind")),
            f"{name}: citation needs an evidence receipt",
        )
        grouped[cite["path"]].append((name, cite))
    for path, entries in grouped.items():
        verify_file(path, sources[path], entries)


def check_findings_and_actions(report, citations, sources, version):
    findings, actions = report.get("observations"), report.get("recommendations")
    require(
        isinstance(findings, list) and isinstance(actions, list),
        "expected observations and recommendations",
    )
    limits = report.get("limitations", [])
    require(
        isinstance(limits, list) and all(nonempty(s) for s in limits),
        "expected limitations",
    )
    require(
        report.get("status") in ("diagnostic_valid", "incomplete"),
        "invalid diagnostic status",
    )
    if report["status"] == "diagnostic_valid":
        require(findings, "a valid diagnostic needs a cited finding")
    else:
        require(limits, "an incomplete diagnostic needs a limitation")
    for item in findings:
        require(
            isinstance(item, dict) and nonempty(item.get("statement")),
            "missing observation",
        )
        cited(item, citations)
        if version == 3 and "route" in item:
            check_route(item, citations, sources, version)
    for item in actions:
        require(isinstance(item, dict), "expected a recommendation object")
        cited(item, citations)
        require(
            all(nonempty(item.get(k)) for k in ("location", "action", "verify")),
            "recommendation needs location, action and verification",
        )
        check_route(item, citations, sources, version)


def check_faults(report, citations, version):
    faults = report.get("verified_root_causes", [])
    require(
        isinstance(faults, list) and (version == 3 or not faults),
        "verified_root_causes requires a schema_version 3 list",
    )
    for fault in faults:
        require(
            isinstance(fault, dict)
            and all(
                nonempty(fault.get(k))
                for k in ("symptom", "cause", "fix", "verification")
            ),
            "incomplete verified root cause",
        )
        refs = cited(fault, citations)
        audit, control = fault.get("audit_citation"), fault.get("control_citation")
        require(
            audit in refs
            and citations[audit]["kind"] == "text"
            and control in refs
            and citations[control]["kind"] in ("text", "device_sample", "report_row")
            and any(
                citations[audit].get(k) != citations[control].get(k)
                for k in ("path", "line", "pointer")
            ),
            "root cause needs a cited audit and separate verification evidence",
        )


def validate_citations(report):
    version = report.get("schema_version", 1)
    if (
        type(version) is int
        and version == 1
        and not {"citations", "verified_root_causes"}.intersection(report)
    ):
        return "receipts_only"
    require(
        type(version) is int and version in (2, 3),
        "unsupported compiler diagnostic schema",
    )
    citations = report.get("citations")
    require(isinstance(citations, dict), "expected citations object")
    sources = {item["path"]: item["sha256"] for item in report["evidence"]}
    verify_files(citations, sources)
    check_findings_and_actions(report, citations, sources, version)
    check_faults(report, citations, version)
    return "citations_verified" if citations else "no_citations"


def links(refs, citations):
    result = []
    for name in refs:
        cite = citations[name]
        suffix = f"#L{cite['line']}" if "line" in cite else ""
        position = f"L{cite['line']}" if "line" in cite else cite["pointer"]
        result.append(f"[{name} {position}](<{cite['path']}{suffix}>)")
        loc = cite.get("loc")
        if isinstance(loc, dict) and loc.get("file") and loc.get("line"):
            result[-1] += f"（{loc['file']}:{loc['line']}）"
    return " · ".join(result)


def route_label(item, citations, archived_v2=False):
    route = item["route"]
    label = "板上采样命中" if archived_v2 and route == "sampled" else ROUTES[route]
    if route == "pc_sampled":
        proof = item["route_citation"]
        samples = proof if isinstance(proof, dict) else {item["case_ids"][0]: proof}
        locations = []
        for case, ref in samples.items():
            sample = citations[ref]
            offset = instruction_address(citations[sample["instruction"]]["text"])
            locations.append(f"{case} PC {sampled_pc(sample):#x} → ELF {offset:#x}")
        return f"（{label}，{'、'.join(locations)}）"
    return f"（{'、'.join(item['case_ids']) or '未绑定用例'}，{label}）"


def recommendation_lines(report, archived_v2=False):
    lines = []
    for item in report["recommendations"]:
        lines += [
            f"- **{item['location']}**{route_label(item, report['citations'], archived_v2)}",
            f"  - 建议动作　{item['action']}",
            f"  - 验证方法　{item['verify']}",
        ]
        if item.get("gap"):
            lines.append(f"  - 待补证据　{item['gap']}")
        lines.append("  - " + links(item["citations"], report["citations"]))
    return lines


def fault_lines(report):
    lines = []
    for fault in report.get("verified_root_causes", []):
        audit = fault["audit_citation"]
        controls = [ref for ref in fault["citations"] if ref != audit]
        lines += [
            f"- **已验证故障**　{fault['symptom']}",
            f"  - 根因　{fault['cause']}",
            f"  - 修复　{fault['fix']}",
            f"  - 对照验证　{fault['verification']}",
            "  - 原始审计　" + links([audit], report["citations"]),
            "  - 验证依据　" + links(controls, report["citations"]),
        ]
    return lines


def fault_receipts(report):
    paths = {
        report["citations"][fault["audit_citation"]]["path"]
        for fault in report.get("verified_root_causes", [])
    }
    return [item for item in report.get("evidence", []) if item["path"] in paths]


def verify_declared_audits(context, children):
    require(isinstance(context, dict), "compiler-report context must be an object")
    expected = context.get("verified_fault_audits", [])
    require(
        isinstance(expected, list), "verified_fault_audits must list audit receipts"
    )
    delivered = {
        (item["path"], item["sha256"])
        for child in children
        for item in child.get("verified_fault_audits", [])
    }
    for item in expected:
        require(
            isinstance(item, dict)
            and (item.get("path"), item.get("sha256")) in delivered,
            f"missing or stale verified fault audit: {item}",
        )


def markdown(report, archived_v2=False):
    lines = ["# 编译器专项诊断", "", f"状态　{report['status']}", "", "## 观察", ""]
    for item in report["observations"]:
        scope = (
            route_label(item, report["citations"])
            if report["schema_version"] == 3 and "route" in item
            else ""
        )
        lines.append(
            f"- {item['statement']}{scope} {links(item['citations'], report['citations'])}"
        )
    if report["recommendations"]:
        lines += ["", "## 建议与验证", "", *recommendation_lines(report, archived_v2)]
    if report.get("verified_root_causes"):
        lines += ["", "## 已验证故障根因", "", *fault_lines(report)]
    if report.get("limitations"):
        lines += ["", "## 证据边界", "", *["- " + s for s in report["limitations"]]]
    return "\n".join(lines) + "\n"


def verify_diagnostic(report, source):
    validation = validate_citations(report)
    if validation == "receipts_only":
        return validation, {}, []
    details = {
        "schema_version": report["schema_version"],
        "citations": report["citations"],
    }
    actions = recommendation_lines(report)
    if report.get("verified_root_causes"):
        details["verified_root_causes"] = report["verified_root_causes"]
        details["verified_fault_audits"] = fault_receipts(report)
        actions += fault_lines(report)
    path = Path(source).with_suffix(".md")
    if path.is_file():
        bound = receipt(path)
        digests = {hashlib.sha256(markdown(report).encode("utf-8")).hexdigest()}
        if report["schema_version"] == 2:
            # Accept the exact historical rendering without endorsing its unscoped label in a new summary.
            digests.add(
                hashlib.sha256(
                    markdown(report, archived_v2=True).encode("utf-8")
                ).hexdigest()
            )
        require(
            bound["sha256"] in digests,
            f"specialist Markdown differs from diagnostic JSON, regenerate {path}",
        )
        details["readable_report"] = bound
    return validation, details, actions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--context", type=Path, required=True)
    parser.add_argument(
        "--out", type=Path, help="publish the verified Markdown (default: stdout)"
    )
    args = parser.parse_args()
    try:
        context = report_contract.read_context(args.context)
        require(
            "compiler-report" in report_contract.registrations(context),
            "compiler-report requires an explicit user request for this task",
        )
        report, _ = read_json_with_receipt(args.report)
        require(report.get("provider") == "compiler-report", "expected compiler-report")
        for item in report["evidence"]:
            check_receipt(item)
        require(
            validate_citations(report) != "receipts_only",
            "render requires schema_version 2 or 3",
        )
        verify_declared_audits(
            context.get("per_tool", {}).get("compiler-report") or {},
            [{"verified_fault_audits": fault_receipts(report)}],
        )
        content = markdown(report)
        if args.out is None:
            sys.stdout.writelines((content,))
        else:
            out = args.out.resolve()
            inputs = {
                args.report.resolve(),
                args.context.resolve(),
                *(Path(r["path"]).resolve() for r in report["evidence"]),
            }
            require(out not in inputs, "output would overwrite a diagnostic input")
            out.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=out.parent) as tmp:
                draft = Path(tmp) / "diagnostic.md"
                draft.write_bytes(content.encode("utf-8"))
                draft.replace(out)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
