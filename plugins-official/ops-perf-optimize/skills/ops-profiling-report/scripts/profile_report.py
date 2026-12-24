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

"""Consolidate specialist reports without importing tool usage or parsing raw formats."""

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

if __name__ == "__main__" and sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import report_contract
from report_common import (
    check_receipt,
    positive,
    read_json_with_receipt,
    report_reuse,
    require,
    selection_lines,
    write_report_files,
)


def alignment_scope(row):
    # A single report can span independent captures that happened to reuse a PID.
    return (
        row["specialist_report"]["path"],
        row.get("capture"),
        row.get("pid"),
        row.get("device"),
    )


def observed_alignment(request, inventory, index):
    """Expand only unambiguous runtime names observed in both captures."""
    case, src, dst = request["case_id"], request["runtime"], request["detail"]
    require(
        inventory is not None and src != dst,
        "alignment needs a source inventory and a different detail tool",
    )
    require(
        isinstance(request.get("basis"), str) and request["basis"].strip(),
        "alignment needs a basis",
    )
    require(
        len({(g.get("capture"), g["device"], g["pid"]) for g in inventory["kernels"]})
        <= 1,
        "scope runtime-name alignment to one process and device",
    )
    candidates = []
    for group in inventory["kernels"]:
        aliases = group.get("runtime_names", {})
        name = next(iter(aliases)) if len(aliases) == 1 else None
        detail = index.get((case, dst, name), [])
        scopes = {alignment_scope(r) for r in detail}
        matched = (
            name
            and aliases[name]["launches"] == group["launches"]
            and len(scopes) == 1
            and group["device"] is not None
            and detail[0].get("device") == group["device"]
        )
        candidates.append((group["name"], name if matched else None, aliases))
    uses = Counter(alias for _, _, aliases in candidates for alias in aliases)
    rows = []
    for original, name, aliases in candidates:
        target = name if name and uses[name] == 1 else None
        row = {
            "case_id": case,
            "names": {src: original, dst: target},
            "basis": request["basis"],
        }
        if target:
            path, line = aliases[target]["first"]
            row["via"] = {
                "path": str(Path(inventory["collection_root"]) / path),
                "line": line,
            }
        rows.append(row)
    return rows


def alignment_sources(case, names, index, assigned):
    complete = all(value is not None for value in names.values())
    sources = {}
    for provider, name in names.items():
        if name is None:
            continue
        require(isinstance(name, str) and name, "use an original report name or null")
        key = (case, provider, name)
        if complete:
            require(
                key not in assigned,
                f"ambiguous one-to-one alignment for {provider}: {name}",
            )
            assigned.add(key)
        matches = index.get(key, [])
        require(
            matches and len({alignment_scope(r) for r in matches}) == 1,
            f"alignment name missing or ambiguous in {case}/{provider}: {name}",
        )
        first = matches[0]
        sources[provider] = {
            "launches": len(matches),
            "report": first["specialist_report"],
            "first": {"source": first["evidence"], "line": first["line"]},
        }
    return sources


def align_kernels(rows, measurements, inventory):
    """Resolve the agent's original names against the supplied captures."""
    index = defaultdict(list)
    for row in measurements:
        index[row["case_id"], row["provider"], row["kernel"]].append(row)
    observed = isinstance(rows, dict)
    if observed:
        rows = observed_alignment(rows, inventory, index)
    require(
        isinstance(rows, list),
        "kernel_alignment needs an observation request or a list of rows",
    )
    result, assigned = [], set()
    for row in rows:
        require(isinstance(row, dict), "expected an alignment row")
        case, names, basis = row["case_id"], row["names"], row["basis"]
        require(isinstance(case, str) and case.strip(), "alignment needs a case ID")
        require(
            isinstance(names, dict)
            and len(names) >= 2
            and any(names.values())
            and isinstance(basis, str)
            and basis.strip(),
            "alignment needs names and a basis",
        )
        sources = alignment_sources(case, names, index, assigned)
        entry = {"case_id": case, "names": names, "basis": basis, "sources": sources}
        if observed and "via" in row:
            entry["via"] = row["via"]
        result.append(entry)
    return result


def verify_measurements(child, diagnostic):
    child_measurements = child.get("measurements", [] if diagnostic else None)
    if not isinstance(child_measurements, list):
        raise ValueError("specialist report needs normalized measurements")
    if diagnostic and (child_measurements or child.get("invocation")):
        raise ValueError("static diagnostics cannot supply timing measurements")
    dependencies = list(child.get("evidence", []))
    dependencies.extend(
        row["evidence"] for row in child_measurements if row.get("evidence")
    )
    for path, digest in {(item["path"], item["sha256"]) for item in dependencies}:
        check_receipt({"path": path, "sha256": digest})
    return child_measurements


def verify_adapter(adapter, child, bound, out, diagnostic):
    validation = "receipts_only"
    diagnostic_details = {}
    if adapter is not None:
        check_output = getattr(adapter, "check_report_output", None)
        if check_output:
            check_output(child, out)
        verifier = getattr(adapter, "validate_report", None)
        if verifier:
            verifier(child)
            validation = "raw_verified"
        verify_diagnostic = getattr(adapter, "verify_diagnostic", None)
        if diagnostic and verify_diagnostic:
            validation, diagnostic_details, actions = verify_diagnostic(
                child, bound["path"]
            )
            return validation, diagnostic_details, actions
    return validation, diagnostic_details, []


def is_alignment_child(alignment, child, provider):
    if not isinstance(alignment, dict):
        return False
    return (child.get("case_id"), provider) == (
        alignment["case_id"],
        alignment["runtime"],
    )


def read_inventory(child, provider, inventory):
    require(inventory is None, "multiple runtime-name reports for the same case")
    overview = getattr(report_contract.backend(child), "overview", None)
    require(overview is not None, f"{provider} has no runtime-name inventory")
    return overview(child)


def child_entry(child, bound, provider, validation, diagnostic, diagnostic_details):
    return {
        "provider": provider,
        "report": bound,
        "status": child.get("status"),
        "validation": validation,
        "conditions": child.get("conditions", {}),
        "observations": child.get("observations", []),
        **(
            {
                "kind": "diagnostic",
                "case_id": child.get("case_id"),
                "source": child.get("source", "Unknown"),
                "identity": child.get("identity", {}),
                "coverage": child.get("coverage", {}),
                "recommendations": child.get("recommendations", []),
                **diagnostic_details,
            }
            if diagnostic
            else {}
        ),
    }


def child_limitations(child, provider, diagnostic):
    limitations = []
    limitations.extend(child.get("limitations", []))
    if child.get("status") not in ("diagnostic_valid", "valid"):
        limitations.append(f"{provider}: specialist report is {child.get('status')}")
    conditions = child.get("conditions", {})
    for condition in () if diagnostic else ("npu_ownership",):
        supplied = conditions.get(condition)
        if not supplied or (
            isinstance(supplied, dict) and supplied.get("verified") is not True
        ):
            limitations.append(f"{provider}: {condition} evidence not supplied")
    return limitations


def verify_audits(context, tools, children):
    for provider, per_tool in context.get("per_tool", {}).items():
        if not per_tool or provider not in tools:
            continue
        if not report_contract.is_builtin(provider) and report_contract.is_diagnostic(
            provider, tools
        ):
            adapter = report_contract.report_adapter(provider, tools)
            check = getattr(adapter, "verify_declared_audits", None)
            if check:
                check(per_tool, [c for c in children if c["provider"] == provider])


def valid_report(children, measurements):
    has_evidence = measurements or all(
        child.get("kind") == "diagnostic" for child in children
    )
    valid_children = all(
        child["status"] in ("diagnostic_valid", "valid") for child in children
    )
    valid_timing = all(positive(row.get("duration_us")) for row in measurements)
    return bool(children and has_evidence and valid_children and valid_timing)


def consolidated_result(
    children, measurements, invocations, limitations, assessment, inventory
):
    alignment = assessment.get("kernel_alignment")
    if any(
        not isinstance(assessment.get(key, []), list)
        for key in ("findings", "recommendations")
    ):
        raise ValueError("findings/recommendations must be lists")
    result = {
        "schema_version": 1,
        "kind": "consolidated_profile_report",
        "status": "valid" if valid_report(children, measurements) else "incomplete",
        "performance_eligible": False,
        "children": children,
        "measurements": measurements,
        "invocations": invocations,
        "findings": assessment.get("findings", []),
        "recommendations": assessment.get("recommendations", []),
        "limitations": list(dict.fromkeys(str(value) for value in limitations)),
        "aggregation": "sum of selected kernel durations per report, excluding gaps and without adjusting for overlap",
    }
    if "kernel_alignment" in assessment:
        result["kernel_alignment"] = align_kernels(alignment, measurements, inventory)
    return result


def row_key(row):
    """One verified CSV location. Equal bytes alone do not identify a launch."""
    ref = row.get("evidence") or row.get("source")
    if not isinstance(ref, dict) or not isinstance(row.get("line"), int):
        return None
    if ref.get("path") and ref.get("sha256"):
        return ref["path"], ref["sha256"], row["line"]
    return None


def selected_keys(child, rows):
    if child.get("invocation"):
        records = child["invocation"]["records"]
    elif child["provider"] != "msopprof":
        return set()
    elif child.get("device_evidence"):
        # Earlier bound reports predate invocation. The adapter already checked
        # this record against the frozen attempt, including its original line.
        records = [child["selected_record"]]
    elif child.get("selection") or (child.get("timing") and len(rows) == 1):
        # File/line selection narrows the offline CSV records without creating
        # a bound invocation. Use the rows, not the possibly truncated preview.
        records = rows
    else:
        return set()
    return {key for row in records if (key := row_key(row)) is not None}


def reference_overlap(children, groups):
    """Preserve every view and count common locations separately from samples."""
    reports = defaultdict(list)
    report_paths = defaultdict(set)
    csv_paths = defaultdict(set)
    locations = defaultdict(list)
    selected = defaultdict(list)
    total = unlocated = 0
    for number, (child, rows) in enumerate(zip(children, groups), 1):
        report = child["report"]
        reports[report["path"]].append(number)
        report_paths[report["sha256"]].add(report["path"])
        for row in rows:
            total += 1
            key = row_key(row)
            if key is None:
                unlocated += 1
                continue
            path, digest, _ = key
            csv_paths[digest].add(path)
            locations[key].append(number)
            if row.get("selected"):
                selected[key].append(number)

    def copies(paths):
        return [
            {"sha256": digest, "paths": sorted(files)}
            for digest, files in paths.items()
            if len(files) > 1
        ]

    return {
        "report_refs": len(children),
        "distinct_reports": len(reports),
        "duplicate_reports": [
            {"path": path, "reports": refs}
            for path, refs in reports.items()
            if len(refs) > 1
        ],
        "possible_report_copies": copies(report_paths),
        "possible_source_copies": copies(csv_paths),
        "measurement_refs": total,
        "unlocated_measurement_refs": unlocated,
        "distinct_measurement_rows": len(locations),
        "selected_refs": sum(len(refs) for refs in selected.values()),
        "distinct_selected_rows": len(selected),
        "shared_rows": [
            {
                "path": key[0],
                "line": key[2],
                "reports": refs,
                "selected_by": selected.get(key, []),
            }
            for key, refs in locations.items()
            if len(refs) > 1
        ],
    }


def overlap_lines(info):
    if info["report_refs"] < 2:
        return []
    lines = [
        "## 来源交叠",
        "",
        (
            f"输入 {info['report_refs']} 份，报告路径 {info['distinct_reports']} 个。"
            f"测量引用 {info['measurement_refs']} 条，可定位到 {info['distinct_measurement_rows']} 个不同原件行。"
            f"选中引用 {info['selected_refs']} 条，涉及 {info['distinct_selected_rows']} 个不同原件行。"
        ),
        "按原件路径、摘要和行号统计，保留各份报告的选择。行数不能代表独立采样次数。",
    ]
    if info["unlocated_measurement_refs"]:
        lines.append(f"缺少行定位的测量引用 {info['unlocated_measurement_refs']} 条。")
    for item in info["duplicate_reports"]:
        lines.append(f"- 重复输入（从 1 编号）{item['reports']} · {item['path']}")
    for label, key in (
        ("报告", "possible_report_copies"),
        ("原件", "possible_source_copies"),
    ):
        if info[key]:
            lines.append(
                f"- {label}有 {len(info[key])} 组不同路径内容相同，可能是副本。"
            )
    if info["shared_rows"]:
        lines.append(
            f"- 有 {len(info['shared_rows'])} 条原件行被重复引用，详见 JSON 的 overlap.shared_rows。"
        )
    return [*lines, ""]


def measurement_lines(invocations, measurements):
    lines = ["# 性能分析报告", ""]
    if not measurements and not invocations:
        return lines
    if invocations:
        lines += [
            "| 工具 | case | 所选 launch 数 | Σkernel (us) |",
            "|---|---|---:|---:|",
        ]
        lines += [
            f"| {r['provider']} | {r['case_id']} | {len(r['records'])} | {r['duration_us']} |"
            for r in invocations
        ]
        lines.append("")
        for row in invocations:
            if "selection_summary" in row:
                lines += [f"### {row['provider']} · {row['case_id']}", ""]
                lines += selection_lines(row["selection_summary"])
    lines += [
        "| 工具 | case / kernel | 应用 device | 报告 device | 耗时(us) | 选中 | 原件 |",
        "|---|---|---:|---:|---:|---|---|",
    ]
    for row in measurements:
        label = str(row.get("kernel", "unknown")).replace("|", "\\|").replace("\n", " ")
        key = row_key(row)
        source = f"[L{key[2]}](<{key[0]}>)" if key else "—"
        mark = "✓" if row.get("selected") else ""
        lines.append(
            f"| {row['provider']} | {row.get('case_id')} / {label} | "
            f"{row.get('application_device', '—')} | {row.get('device')} | "
            f"{row.get('duration_us')} | {mark} | {source} |"
        )
    return lines


def alignment_lines(rows):
    if not rows:
        return []
    lines = []
    providers = list(dict.fromkeys(p for row in rows for p in row["names"]))
    lines += [
        "",
        "## Kernel 对照",
        "",
        "| " + " | ".join(["用例", *providers, "对齐依据"]) + " |",
        "|" + "---|" * (len(providers) + 2),
    ]
    for row in rows:
        cells = [row["case_id"]]
        for provider in providers:
            source = row["sources"].get(provider)
            if source:
                raw = source["first"]
                cells.append(
                    f"[{row['names'][provider]} ×{source['launches']}](<{raw['source']['path']}>) L{raw['line']}"
                )
            else:
                cells.append("—")
        basis = row["basis"]
        if "via" in row:
            basis += f" · [任务原件](<{row['via']['path']}>) L{row['via']['line']}"
        cells.append(basis)
        lines.append(
            "| "
            + " | ".join(str(v).replace("|", "\\|").replace("\n", " ") for v in cells)
            + " |"
        )
    return lines


def footer_lines(result, children, diagnostic_actions):
    lines = []
    for title, values in [
        ("分析", result["findings"]),
        ("设计与优化建议", result["recommendations"]),
        ("证据边界", result["limitations"]),
    ]:
        if values:
            lines.extend(["", "## " + title, ""])
            lines.extend(
                "- "
                + (
                    value
                    if isinstance(value, str)
                    else json.dumps(value, ensure_ascii=False)
                )
                for value in values
            )
    if diagnostic_actions:
        lines.extend(["", "## 专项建议与验证", "", *diagnostic_actions])
    lines.extend(["", "专项报告："])
    for child in children:
        entry = f"- [{child['provider']}](<{child['report']['path']}>)"
        if child.get("kind") == "diagnostic":
            if child.get("readable_report"):
                entry += f" · [可读专项](<{child['readable_report']['path']}>)"
            entry += f"（{child['validation']}）"
            lines.append(
                f"### {child.get('case_id')} · {child['provider']} · {child['source']}"
            )
            lines.extend(str(value) for value in child["observations"])
        lines.append(entry)
    for child in children:
        if child["conditions"]:
            lines.append(
                f"- {child['provider']} 采集条件："
                + json.dumps(child["conditions"], ensure_ascii=False)
            )
    return lines


def consolidate(reports, out, analysis=None, *, context=None):
    out = Path(out).resolve()
    children, measurements, invocations, limitations = [], [], [], []
    assessment = analysis or {}
    require(isinstance(assessment, dict), "analysis must be an object")
    alignment = assessment.get("kernel_alignment")
    context = report_contract.read_context(context)
    tools = report_contract.registrations(context)
    inventory = None
    diagnostic_actions = []
    groups = []
    for source in reports:
        child, bound = read_json_with_receipt(source)
        require(
            isinstance(child, dict) and isinstance(child.get("provider"), str),
            f"{source} needs a specialist report with provider. "
            "Initialization and consolidated reports cannot be used as --report.",
        )
        if alignment is not None:
            require(
                all(c["report"] != bound for c in children),
                "duplicate specialist report in alignment",
            )
        provider = child.get("provider")
        adapter = report_contract.report_adapter(provider, tools)
        diagnostic = (
            report_contract.is_diagnostic(provider, tools)
            or child.get("diagnostic_only") is True
        )
        if diagnostic and report_contract.is_builtin(provider):
            require(
                child.get("evidence"),
                f"{provider}: diagnostic report needs raw evidence",
            )
        rows = verify_measurements(child, diagnostic)
        validation, details, actions = verify_adapter(
            adapter, child, bound, out, diagnostic
        )
        diagnostic_actions.extend(actions)
        if not diagnostic and is_alignment_child(alignment, child, provider):
            inventory = read_inventory(child, provider, inventory)
        common = {
            "provider": provider,
            "case_id": child.get("case_id"),
            "identity": child.get("identity", {}),
            "protocol": child.get("protocol", {}),
            "specialist_report": bound,
        }
        selected = selected_keys(child, rows)
        group = [
            {**row, **common, "selected": row_key(row) in selected} for row in rows
        ]
        capture = getattr(adapter, "alignment_capture", None)
        if alignment is not None and capture and not diagnostic:
            # These adapters validate the exact normalized row order.
            for index, row in enumerate(group):
                row["capture"] = capture(child["records"][index])
        groups.append(group)
        measurements.extend(group)
        if child.get("invocation"):
            entry = {**child["invocation"], **common}
            summarize = getattr(adapter, "selection_summary", None)
            if summarize:
                # Older child reports contain the records but no summary.
                entry["selection_summary"] = summarize(entry.get("records"))
            invocations.append(entry)
        children.append(
            child_entry(child, bound, provider, validation, diagnostic, details)
        )
        limitations.extend(child_limitations(child, provider, diagnostic))
    verify_audits(context, tools, children)
    result = consolidated_result(
        children, measurements, invocations, limitations, assessment, inventory
    )
    result["overlap"] = reference_overlap(children, groups)
    lines = measurement_lines(invocations, measurements)
    lines.extend(overlap_lines(result["overlap"]))
    lines.extend(alignment_lines(result.get("kernel_alignment")))
    lines.extend(footer_lines(result, children, diagnostic_actions))
    write_report_files(out, result, lines)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--report",
        type=Path,
        action="append",
        required=True,
        help="one or more specialist report JSON files",
    )
    parser.add_argument(
        "--analysis",
        type=Path,
        help="Agent's evidence-based findings and design/optimization recommendations",
    )
    parser.add_argument(
        "--context",
        type=Path,
        help="original task context for explicitly requested tools",
    )
    parser.add_argument(
        "--reuse",
        action="store_true",
        help="reuse intact and equivalent Markdown and JSON outputs",
    )
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        analysis = json.loads(args.analysis.read_bytes()) if args.analysis else None
        with report_reuse(args.reuse) as publication:
            result = consolidate(args.report, args.out, analysis, context=args.context)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({"status": "failed", "reason": str(error)}))
        return 2
    print(
        json.dumps(
            {
                "status": result["status"],
                **({"publication": publication} if args.reuse else {}),
                "report": str(args.out.resolve() / "profile-report.json"),
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
