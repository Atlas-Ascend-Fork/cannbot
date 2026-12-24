# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------


"""Present mapped PC observations without conflating wait samples and executions."""

import json
import re
from pathlib import Path

from prof_source_counter import MEAN, UTILIZATION
from prof_table import _text

_COUNTER_FIELDS = (
    "instructions_executed",
    "active_threads",
    MEAN,
    "avg_cache_lines_num",
    UTILIZATION,
    "ub_bank_conflict",
)


def _sample_notes(data, *, brief):
    waits = data.get("counts") is not None
    active = data.get("active") is not None
    if waits:
        yield ("counts=" if brief else "") + "wait samples (no cycle conversion)"
        if brief:
            yield "Row distributions omit zeros"
    if active:
        name = "active" if brief else "Active"
        yield f"{name}=successful issue samples excluded from waits"
    missing = "null" if brief else "?"
    if "active" in data:
        missing += " or -1"
    counters = data.get("instruction_coverage", {}).get("source_counter")
    zero = "0=recorded zero, " if waits or active or counters else ""
    yield f"{zero}{missing}=unavailable"


def _known_counters(rows, source):
    # Unit metadata describes the schema, even for absent columns and null cells.
    known = set()
    for row in rows:
        for key, value in (row.get("source_counter") or {}).items():
            if value is not None and source["units"].get(key, "unknown") != "unknown":
                known.add(key)
    return known


def _counter_notes(data, *, brief):
    source = data.get("source_counter")
    if not source:
        return
    coverage = data.get("instruction_coverage", {})
    if coverage.get("sampling") and coverage.get("source_counter"):
        yield "Join on original PC, same launch"
    known = _known_counters(data["instructions"], source)
    # Brief JSON already retains the execution units and per-PC UB maximum.
    if not brief and "instructions_executed" in known:
        yield "exec=SIMT warp or scalar basic-block executions"
    if {"active_threads", "instructions_executed"} <= known:
        if brief:
            yield "SIMT mean=active_threads/instructions_executed (denominator>0)"
        else:
            yield "SIMT threads/warp=active_threads/instructions_executed (exec>0)"
    if not brief and "ub_bank_conflict" in known:
        yield "UB_peak=ub_bank_conflict (per-PC maximum)"
    gm = []
    if "avg_cache_lines_num" in known:
        gm.append("GM cache lines" if brief else "GM_lines")
    if UTILIZATION in known:
        gm.append("GM utilization" if brief else "GM_util")
    if gm:
        yield "Sample-weighted means for " + " and ".join(gm)


def compact(data):
    """Keep addresses and counters. The full view carries per-register and line details."""
    omitted = (
        "blocks",
        "top_stall_reason_table",
        "declared_fields",
        "source_lines",
        "semantics",
    )
    result = {k: v for k, v in data.items() if k not in omitted}
    if "source_lines" in data and not data.get("instructions"):
        result["source_lines"] = data["source_lines"]
    if "top_stall_reason_table" in data and not data.get("instructions"):
        result["top_stall_reason_table"] = data["top_stall_reason_table"]
    if "tables" in result:
        result["tables"] = [compact(t) for t in result["tables"]]
    for group in ("hotspots", "instructions"):
        if group not in data:
            continue
        rows = []
        for row in data[group]:
            sample = {
                k: v for k, v in row.items() if k not in ("gpr_status", "raw_sampling")
            }
            if isinstance(sample.get("distribution"), dict):
                sample["distribution"] = {
                    k: v for k, v in sample["distribution"].items() if v != 0
                }
            if sample.get("disassembly"):
                sample["disassembly"] = _op(row)
            rows.append(sample)
        result[group] = rows
    if "instructions" in data or "hotspots" in data:
        result["preview_note"] = ". ".join(
            [
                *_sample_notes(data, brief=True),
                *_counter_notes(data, brief=True),
                "Input totals before filtering.",
            ]
        )
    return result


def _op(row):
    insn = row.get("disassembly", {}).get("instruction") or ""
    insn = re.sub(r"^(?:[0-9a-fA-F]{8}){1,4}\s+", "", insn)
    return " ".join(insn.split()) or None


def _location(row):
    return (
        ",".join(
            f"{_text(Path(str(s.get('file', ''))).name)}:{_text(s.get('line'))}"
            for s in (row.get("source") or [])
        )
        or "?"
    )


def _value(v):
    if isinstance(v, list):
        return json.dumps(v, ensure_ascii=False, separators=(",", ":"))
    return _text(v)


def _waits(values):
    if values is None:
        return "?"
    return " ".join(f"{k}={v}" for k, v in values.items() if v) or "0"


def _instructions(result):
    source = result.get("source_counter")
    ms = result.get("provider") == "msopprof"
    fields = ["pc", "wait"]
    if ms:
        fields += ["Active", "basic_block_exec", "GM_bytes", "GPR"]
    if source:
        u = source.get("units", {}).get(UTILIZATION, "unknown")
        fields += [
            "exec",
            "active_threads",
            "threads/warp",
            "GM_lines",
            f"GM_util({_text(u)})",
            "UB_peak",
        ]
    fields += ["source", "instruction"]
    yield " ".join(fields)
    for row in result.get("instructions", []):
        values = [row.get("pc"), row.get("counts")]
        if ms:
            values.extend(
                row.get(k)
                for k in ("active", "executions", "process_bytes", "gpr_count")
            )
        if source:
            counters = row.get("source_counter") or {}
            values.extend(counters.get(k) for k in _COUNTER_FIELDS)
        yield " ".join([*map(_value, values), _location(row), _text(_op(row))])


def _append_instruction_table(result, lines):
    if "instruction_count" in result:
        header = (
            f"all PCs={result['instruction_count']} sampling={result.get('sampling_status', '?')}"
            f" waits={_text(result.get('counts'))}"
        )
        if "active" in result:
            header += f" Active={_text(result['active'])} mapped_samples={_text(result['all_counts'])}"
        lines.append(header + " | " + " | ".join(_sample_notes(result, brief=False)))
        if result.get("pc_kind"):
            lines.append(
                f"PC={result['pc_kind']} base={_text(result.get('code_base'))} cores={_value(result.get('cores'))}"
            )
        if result.get("distribution"):
            lines.append("wait totals " + _waits(result["distribution"]))
        if result.get("selection"):
            selection = result["selection"]
            lines.append(
                f"address={selection['address']} matches={selection['matches']} (totals above are unfiltered)"
            )
        hot = [row for row in result.get("hotspots", []) if row.get("counts")]
        if hot:
            lines.append("wait samples by PC")
            for row in hot:
                lines.append(
                    f"{row['pc']} {row['counts']} {_waits(row.get('distribution'))} {_location(row)}"
                )
        if result.get("instructions"):
            if notes := " | ".join(_counter_notes(result, brief=False)):
                lines.append(notes)
            lines.extend(_instructions(result))
            if len(result["instructions"]) < result[
                "instruction_count"
            ] and not result.get("selection"):
                lines.append(
                    "Instruction preview truncated. Use --limit or --address for detail."
                )


def table(result):
    """Render one input, preserving errors and conflicting tables independently."""
    heading = (
        f"{result['status']} {_text(result.get('provider'))} {_text(result.get('member'))}"
        f" {_text(result.get('file', result.get('table')))}"
    )
    lines = [heading]
    if result.get("path"):
        lines.append(_text(result["path"]))
    if "reason" in result:
        lines.append(_text(result["reason"]))
    if result.get("candidate_count") is not None:
        lines.append(
            f"candidates={result['candidate_count']} " + _value(result["candidates"])
        )
    for item in result.get("tables", []):
        lines.append(table(dict(item, provider=result.get("provider"))))
    _append_instruction_table(result, lines)
    if not result.get("instructions") and result.get("source_lines"):
        lines.append(f"source lines only: {_value(result.get('source_line_count'))}")
    if not result.get("instructions") and result.get("top_stall_reason_table"):
        lines.append(
            "reported waits "
            + json.dumps(result["top_stall_reason_table"], ensure_ascii=False)
        )
    for item in [result, result.get("source_counter", {})]:
        for key in (
            "issues",
            "annotation_issues",
            "unit_issues",
            "missing_columns",
            "failures",
        ):
            if item.get(key):
                lines.append(f"{key} {_value(item[key])}")
    return "\n".join(lines)
