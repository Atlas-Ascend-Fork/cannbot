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

"""Expose complementary board diagnostics from one npu-compute launch."""

import argparse
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

sys.path[:0] = [
    str(Path(__file__).absolute().parent),
    str(Path(__file__).absolute().parents[3] / "scripts"),
]
from report_common import (
    emit_json,
    check_receipt,
    check_report_output,
    read_json_with_receipt,
    receipt,
    require,
    write_report_files,
)
from simt_metrics import pc_metrics, warp_intervals

ROOT = Path(__file__).absolute().parents[1]
PROVIDER = "npu-compute"
SECTIONS = {"SourceCounter": "summary.db", "Occupancy": "SimtWarpOccupancy.json"}
REPORT_IDENTITY_FIELDS = (
    "device_elf",
    "report_op_name",
    "block_dim",
    "tiling_key",
    "testcase_name",
)


IDENTITY_FIELDS = ("Op Name", "Block Dim", "Device Id", "Pid", "launch_index")


def capture_sections(data):
    require(isinstance(data, dict), "diagnostic context must be an object")
    sections = data.get("sections", ["SourceCounter"])
    require(
        isinstance(sections, list)
        and sections
        and all(isinstance(s, str) and s in SECTIONS for s in sections),
        f"available diagnostic sections: {', '.join(SECTIONS)}",
    )
    require(data.get("cache_control", "none") == "none", "cache_control must be none")
    require(
        not {"set", "sets", "section", "options", "extra_options"}.intersection(data),
        "choose diagnostics via sections only",
    )
    return list(dict.fromkeys(sections))


def tool_dir():
    # Preserve the project's symlink path when report_contract loads a resolved adapter.
    source = ROOT.resolve().parents[1]
    contract = getattr(sys.modules.get("report_contract"), "__file__", __file__)
    for script in (sys.argv[0], contract):
        skill = Path(script).absolute().parent.parent
        if skill != source and skill.resolve() == source:
            return skill / "tools" / ROOT.name
    return ROOT


def upstream_skill(override=None, *, guide_only=False):
    """Resolve the installed sibling or the checkout's read-only skills repository."""
    roots = [tool_dir().parents[2] / ROOT.name]
    roots.extend(
        p / "vendor/cannbot-skills/tools" / ROOT.name for p in ROOT.resolve().parents
    )
    if override:
        roots = [Path(override)]
    for base in roots:
        skill = base if base.name == "SKILL.md" else base / "SKILL.md"
        if skill.is_file() and (
            guide_only or (skill.parent / "scripts/inspect_collection.py").is_file()
        ):
            return skill.resolve()
    if guide_only:
        raise ValueError("missing cannbot-skills/tools/tool-npu-compute/SKILL.md")
    raise ValueError(
        "missing cannbot-skills/tools/tool-npu-compute (SKILL.md and inspect_collection.py)"
    )


def inspect(root, upstream=None, launch=None):
    """Reuse upstream discovery without passing through its unrestricted inventory."""
    script = upstream_skill(upstream).parent / "scripts/inspect_collection.py"
    run = subprocess.run(
        [sys.executable, "-B", str(script), str(root), "--format", "json"],
        capture_output=True,
        text=True,
    )
    require(run.returncode == 0, f"upstream inspector failed: {run.stderr.strip()}")
    data = json.loads(run.stdout)
    launches = []
    for entry in [data["root_result"], *data["collection_results"]]:
        files = entry["recognized_files"]
        if "summary.jsonl" not in files and not set(files).intersection(
            SECTIONS.values()
        ):
            continue
        rel = entry["relative_path"]
        if launch is not None and launch != rel:
            continue
        info = {}
        if "summary.jsonl" in files:
            with (root / rel / "summary.jsonl").open(encoding="utf-8") as stream:
                for line, raw in enumerate(stream, 1):
                    row = json.loads(raw) if raw.strip() else {}
                    if row.get("category") == "OpInfoSummary":
                        require(not info, f"ambiguous OpInfoSummary in {rel}")
                        info = {
                            "line": line,
                            **{k: row[k] for k in IDENTITY_FIELDS if k in row},
                        }
        launches.append(
            {
                "launch": rel,
                "op_info": info,
                "files": [
                    f
                    for f in files
                    if f in (*SECTIONS.values(), "objdump.txt", "summary.jsonl")
                ],
            }
        )
    return {"collection_root": str(root), "launches": launches}


def context_evidence(path, root, case_id):
    if not path:
        return {}, []
    context, ref = read_json_with_receipt(path)
    require(
        isinstance(context, dict) and context.get("provider", PROVIDER) == PROVIDER,
        "invalid capture context",
    )
    require(
        context.get("case_id", case_id) == case_id,
        "case_id differs from capture context",
    )
    require(
        Path(context.get("collection_root", root)).resolve() == root,
        "collection differs from capture context",
    )
    if context.get("kind") in ("npu_compute_capture", "npu_compute_import"):
        require(
            context.get("status") in ("ok", "partial", "incomplete")
            and context.get("collection_root")
            and context.get("provider") == PROVIDER,
            "incomplete capture or import receipt",
        )
    require(
        all(
            isinstance(context.get(key, {}), dict)
            for key in ("identity", "conditions", "protocol")
        ),
        "invalid diagnostic identity or conditions",
    )
    refs = [ref, *context.get("evidence", [])]
    if "device_elf" in context.get("identity", {}):
        refs.append(context["identity"]["device_elf"])
    return context, [check_receipt(item) for item in refs]


def check_identity(context, op):
    identity = context.get("identity", {})
    if "report_op_name" in identity:
        require(
            op.get("Op Name") == identity["report_op_name"],
            "OpInfoSummary name differs from context",
        )
    if "block_dim" in identity and op.get("Block Dim") not in (None, "NA"):
        require(
            int(op["Block Dim"]) == int(identity["block_dim"]),
            "Block Dim differs from context",
        )
    binding = context.get("conditions", {}).get("device_binding", {})
    if (
        context.get("protocol", {}).get("report_device_namespace") == "application"
        and "application_device" in binding
    ):
        require(
            op.get("Device Id") in (None, "NA", binding["application_device"]),
            "Device Id differs from context",
        )
    return {
        k: binding[k]
        for k in ("application_device", "runtime_device", "physical_device")
        if k in binding
    }


def report(root, case_id, launch=None, sections=None, context_path=None):
    root = Path(root).resolve(strict=True)
    context, refs = context_evidence(context_path, root, case_id)
    candidates = inspect(root, launch=launch)["launches"]
    require(candidates, "no matching launch inside the collection")
    require(len(candidates) == 1, "ambiguous launch; select --launch from inspect")
    item = candidates[0]
    launch = item["launch"]
    directory = root / launch
    op = item["op_info"]
    device = check_identity(context, op)
    requested = context.get("sections")
    require(
        requested is None or isinstance(requested, list),
        "capture sections must be a list",
    )
    if sections is not None:
        sections = capture_sections({"sections": sections})
        require(
            requested is None or set(sections).issubset(requested),
            "section not requested by this capture",
        )
        requested = sections
    # Mixed archives may include standard PMU sections, hints, or other profilers' equivalents.
    selected = [s for s in SECTIONS if requested is None or s in requested]
    diagnostics, notes, observations = {}, [], []
    names = {"summary.jsonl"}
    for section in selected:
        filename = SECTIONS[section]
        if requested is None and filename not in item["files"]:
            continue
        path = directory / filename
        require(not path.is_symlink(), f"unexpected symbolic link: {path}")
        names.add(filename)
        if section == "SourceCounter":
            data = pc_metrics(directory)
            if requested is None and data["status"] == "missing_table":
                continue
            names.add("objdump.txt")
        else:
            data = warp_intervals(path)
        diagnostics[section] = data
        observations.extend(data.pop("observations", []))
        if data["status"] != "available":
            notes.append(f"{section} · {data['status']}")
        if data.get("missing_columns"):
            notes.append(f"{section} 缺列 {', '.join(data['missing_columns'])}")
    for name in sorted(names.intersection(item["files"])):
        refs.append(receipt(directory / name))
    complete = context.get("status") not in ("partial", "incomplete")
    for location in dict.fromkeys((root, directory)):
        marker = location / "collection-status.json"
        if marker.is_file() and not marker.is_symlink():
            status, bound = read_json_with_receipt(marker)
            refs.append(bound)
            complete &= status.get("complete") is True
    if not complete:
        notes.append("原件标记采集不完整。")
    if not diagnostics:
        notes.append("未发现补充指标。")
    valid = (
        complete
        and diagnostics
        and all(d["status"] == "available" for d in diagnostics.values())
    )
    board = (
        context.get("kind") in ("npu_compute_capture", "npu_compute_import")
        and context.get("source") == "Board"
    )
    return {
        "schema_version": 1,
        "provider": PROVIDER,
        "case_id": case_id,
        "status": "diagnostic_valid" if valid else "incomplete",
        "source": "Board" if board else "Unknown",
        "performance_eligible": False,
        "measurements": [],
        "collection_root": str(root),
        "launch": launch,
        "requested_sections": selected if requested is not None else [],
        "context": str(Path(context_path).resolve()) if context_path else None,
        "launch_identity": {
            "op_name": op.get("Op Name"),
            "device_id_reported": op.get("Device Id"),
            "pid": op.get("Pid"),
            "launch_index": op.get("launch_index"),
            "block_dim": op.get("Block Dim"),
            "line": op.get("line"),
        },
        "identity": {
            k: v
            for k, v in context.get("identity", {}).items()
            if k in REPORT_IDENTITY_FIELDS
        },
        "protocol": {"profiler": PROVIDER, "purpose": "simt_diagnostics"},
        "conditions": {"device_binding": device} if device else {},
        "diagnostics": diagnostics,
        "evidence": list({r["path"]: r for r in refs}.values()),
        "observations": observations,
        "limitations": notes,
    }


def validate_report(value):
    try:
        checked = report(
            value["collection_root"],
            value["case_id"],
            value["launch"],
            value["requested_sections"] or None,
            value.get("context"),
        )
    except (sqlite3.Error, TypeError) as error:
        raise ValueError(f"invalid npu-compute capture: {error}") from error
    require(value == checked, "npu-compute diagnostic differs from its raw evidence")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    view = commands.add_parser("inspect")
    view.add_argument("--upstream-skill", type=Path)
    rep = commands.add_parser("report")
    for sub in (view, rep):
        sub.add_argument("--collection", type=Path, required=True)
    rep.add_argument("--launch", help="launch path from inspect")
    rep.add_argument("--section", dest="sections", action="append", choices=SECTIONS)
    rep.add_argument("--context", type=Path, help="capture or import receipt")
    rep.add_argument("--case-id", required=True)
    rep.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == "inspect":
            emit_json(
                inspect(args.collection.resolve(strict=True), args.upstream_skill),
                ensure_ascii=False,
            )
            return 0
        result = report(
            args.collection, args.case_id, args.launch, args.sections, args.context
        )
        out = args.out.resolve()
        check_report_output(result, out)
        lines = [
            "# npu-compute SIMT 专项报告",
            "",
            f"用例 `{args.case_id}`，launch `{result['launch']}`，"
            f"kernel `{result['launch_identity']['op_name']}`。",
            "",
        ]
        lines.extend(
            "- " + item for item in result["observations"] + result["limitations"]
        )
        write_report_files(out, result, lines)
        emit_json(
            {"status": result["status"], "report": str(out / "profile-report.json")}
        )
        return 0 if result["status"] == "diagnostic_valid" else 2
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error) as error:
        emit_json({"status": "failed", "reason": str(error)}, ensure_ascii=False)
        return 2


if __name__ == "__main__":
    sys.exit(main())
