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

"""Compare comparable pipeline_metrics summaries for A/B attribution.

Supported inputs (must match on kind, source, time_unit, and clock_scope):
- npusim: Ascend 950+ CA instruction-level simulation (SQLite DB, trace_coreN,
  tool-npusim report JSON, or pipeline_metrics.py JSON).
- msopprof: Board Pipe/Instr timeline (including Ascend 950 timeline.bin.0)
  or legacy 910B/C instruction-level simulator trace.json.
- msprof: Board BIU instruction/perf timeline (biu_perf.db or Chrome trace).
Not applicable to summary-only PMU CSVs or cross-tool/cross-clock comparisons.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
import logging
from pathlib import Path
import sys

from pipeline_metrics import analyze

OVERLAP_DELTA_THRESHOLD = 0.05
RELATIVE_DELTA_THRESHOLD = 0.05
SCALAR_DELTA_THRESHOLD = 0.10
SKEW_DELTA_THRESHOLD = 0.10
_DATA_MOVE_PIPES = frozenset(("MTE1", "MTE2", "MTE3"))
_COMPUTE_PIPES = frozenset(("CUBE", "VECTOR", "FIXP"))
_COMPARABILITY_KEYS = ("kind", "source", "time_unit", "clock_scope")


def _emit(text: str, stream=None) -> None:
    logger = logging.getLogger("pipeline_diff.cli")
    logger.handlers.clear()
    handler = logging.StreamHandler(stream if stream is not None else sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.info("%s", text)


def _merge_launch_metrics(metrics: list, label: str) -> dict:
    if not metrics:
        raise ValueError(f"{label} launch has no pipeline_metrics entries")
    if len(metrics) == 1:
        return metrics[0]
    first = metrics[0]
    seen_units = set()
    pipelines = []
    overlaps = []
    sync_counts = defaultdict(int)
    event_count = 0
    statuses = set()
    for item in metrics:
        if any(item.get(k) != first.get(k) for k in _COMPARABILITY_KEYS):
            raise ValueError(
                f"{label} launch contains inconsistent pipeline_metrics entries; export one first"
            )
        unit_key = "groups" if "groups" in item else "cores"
        for unit in item.get(unit_key, []):
            if unit in seen_units:
                raise ValueError(
                    f"{label} launch contains overlapping {unit_key} ({unit}); export one first"
                )
            seen_units.add(unit)
        pipelines.extend(item.get("pipelines", []))
        overlaps.extend(item.get("overlaps", []))
        event_count += int(item.get("event_count", 0))
        statuses.add(item.get("status"))
        for name, count in (item.get("synchronization_counts") or {}).items():
            sync_counts[name] += int(count)
    unit_key = "groups" if "groups" in first else "cores"
    return {
        **{k: first.get(k) for k in _COMPARABILITY_KEYS},
        "status": "available" if statuses == {"available"} else "incomplete",
        unit_key: sorted(seen_units, key=str),
        "event_count": event_count,
        "synchronization_counts": dict(sync_counts),
        "pipelines": pipelines,
        "overlaps": overlaps,
    }


def _unwrap_npusim_launch(diagnostics: dict, label: str, launch_index) -> dict:
    launches = diagnostics["launches"]
    if not launches:
        raise ValueError(f"{label} contains no launches in diagnostics")
    if launch_index is None:
        if len(launches) != 1:
            raise ValueError(
                f"{label} contains {len(launches)} launches; pass --launch-index"
            )
        launch = launches[0]
    else:
        if launch_index < 0 or launch_index >= len(launches):
            raise ValueError(
                f"{label} launch index {launch_index} out of range (0..{len(launches) - 1})"
            )
        launch = launches[launch_index]
    metrics = launch.get("pipeline_metrics") if isinstance(launch, dict) else None
    if not isinstance(metrics, list):
        raise ValueError(f"{label} launch has no pipeline_metrics entries")
    return _merge_launch_metrics(metrics, label)


def _unwrap_report(payload: dict, label: str, launch_index: int | None = None) -> dict:
    if not isinstance(payload, dict):
        raise ValueError(f"{label} must be a JSON object")
    diagnostics = payload.get("diagnostics")
    if isinstance(diagnostics, dict) and "pipelines" in diagnostics:
        data = diagnostics
    elif isinstance(diagnostics, dict) and isinstance(
        diagnostics.get("launches"), list
    ):
        data = _unwrap_npusim_launch(diagnostics, label, launch_index)
    else:
        data = payload
    missing = [
        key
        for key in (*_COMPARABILITY_KEYS, "pipelines", "overlaps")
        if key not in data
    ]
    if missing:
        raise ValueError(
            f"{label} is missing required pipeline fields: {', '.join(missing)}"
        )
    return data


def _core_key(item: dict):
    return item.get("group") if "group" in item else item.get("core")


def _pct_delta(base: float, cand: float):
    if base <= 0:
        return None
    return (cand - base) / base


def _check_comparability(base: dict, cand: dict) -> tuple:
    mismatches = [
        f"{key}: {base.get(key)!r} != {cand.get(key)!r}"
        for key in _COMPARABILITY_KEYS
        if base.get(key) != cand.get(key)
    ]
    if mismatches:
        raise ValueError(f"non-comparable pipeline reports ({'; '.join(mismatches)})")
    warnings = []
    if base.get("status") != "available" or cand.get("status") != "available":
        warnings.append(
            f"status not fully available: baseline={base.get('status')}, "
            f"candidate={cand.get('status')}"
        )
    base_units = base.get("groups") if "groups" in base else base.get("cores", [])
    cand_units = cand.get("groups") if "groups" in cand else cand.get("cores", [])
    unit_count_mismatch = len(base_units) != len(cand_units)
    if unit_count_mismatch:
        warnings.append(
            f"observed core/group count differs: baseline={len(base_units)}, "
            f"candidate={len(cand_units)}"
        )
    return warnings, unit_count_mismatch


def _aggregate_lanes(data: dict) -> dict:
    grouped = defaultdict(
        lambda: {"busy": 0.0, "gap": 0.0, "has_gap": False, "events": 0, "cores": {}}
    )
    for row in data["pipelines"]:
        key = (row["subcore"], row["pipeline"])
        slot = grouped[key]
        busy = float(row["busy_time"])
        slot["busy"] += busy
        slot["events"] += int(row["event_count"])
        gap = row.get("internal_gap_time")
        if gap is not None:
            slot["gap"] += float(gap)
            slot["has_gap"] = True
        core = _core_key(row)
        if core is not None:
            slot["cores"][core] = slot["cores"].get(core, 0.0) + busy
    return grouped


def _skew_stats(core_busy: dict):
    if len(core_busy) < 2:
        return None, None
    mean_busy = sum(core_busy.values()) / len(core_busy)
    if mean_busy <= 0:
        return None, None
    max_core, max_busy = max(
        core_busy.items(), key=lambda pair: (pair[1], str(pair[0]))
    )
    return max_busy / mean_busy, max_core


def _gap_value(slot, has_gap: bool):
    if not has_gap:
        return None
    if slot and slot["has_gap"]:
        return slot["gap"]
    return 0.0


def _lane_diff_entry(subcore: str, pipe: str, b, c) -> dict:
    b_busy = b["busy"] if b else 0.0
    c_busy = c["busy"] if c else 0.0
    has_gap = bool((b and b["has_gap"]) or (c and c["has_gap"]))
    b_gap = _gap_value(b, has_gap)
    c_gap = _gap_value(c, has_gap)
    b_events = b["events"] if b else 0
    c_events = c["events"] if c else 0
    entry = {
        "subcore": subcore,
        "pipeline": pipe,
        "baseline_busy": b_busy,
        "candidate_busy": c_busy,
        "busy_delta": c_busy - b_busy,
        "busy_delta_pct": _pct_delta(b_busy, c_busy),
        "baseline_gap": b_gap,
        "candidate_gap": c_gap,
        "gap_delta": None if not has_gap else c_gap - b_gap,
        "baseline_events": b_events,
        "candidate_events": c_events,
        "events_delta": c_events - b_events,
        "baseline_active_cores": len(b["cores"]) if b else 0,
        "candidate_active_cores": len(c["cores"]) if c else 0,
    }
    if b is None or c is None:
        entry["presence"] = "candidate_only" if b is None else "baseline_only"
    return entry


def _lane_skew_entry(subcore: str, pipe: str, b, c):
    b_skew, b_max = _skew_stats(b["cores"] if b else {})
    c_skew, c_max = _skew_stats(c["cores"] if c else {})
    if b_skew is None or c_skew is None:
        return None
    return {
        "subcore": subcore,
        "pipeline": pipe,
        "baseline_skew": b_skew,
        "candidate_skew": c_skew,
        "skew_delta": c_skew - b_skew,
        "baseline_max_core": b_max,
        "candidate_max_core": c_max,
    }


def _diff_lanes(base_data: dict, cand_data: dict) -> tuple:
    base_lanes = _aggregate_lanes(base_data)
    cand_lanes = _aggregate_lanes(cand_data)
    diffs = []
    skew_diffs = []
    for subcore, pipe in sorted(set(base_lanes) | set(cand_lanes)):
        b = base_lanes.get((subcore, pipe))
        c = cand_lanes.get((subcore, pipe))
        diffs.append(_lane_diff_entry(subcore, pipe, b, c))
        skew_entry = _lane_skew_entry(subcore, pipe, b, c)
        if skew_entry is not None:
            skew_diffs.append(skew_entry)
    diffs.sort(
        key=lambda item: (-abs(item["busy_delta"]), item["subcore"], item["pipeline"])
    )
    skew_diffs.sort(
        key=lambda item: (-abs(item["skew_delta"]), item["subcore"], item["pipeline"])
    )
    return diffs, skew_diffs


def _aggregate_overlaps(data: dict) -> dict:
    grouped = defaultdict(
        lambda: {"inter": 0.0, "union": 0.0, "left": 0.0, "right": 0.0}
    )
    for row in data["overlaps"]:
        slot = grouped[(row["left"], row["right"])]
        slot["inter"] += float(row["intersection"])
        slot["union"] += float(row["union"])
        slot["left"] += float(row["left_busy"])
        slot["right"] += float(row["right_busy"])
    return grouped


def _ratios(slot):
    if not slot:
        return 0.0, 0.0, 0.0, 0.0
    union = slot["union"]
    left = slot["left"]
    right = slot["right"]
    return (
        slot["inter"],
        slot["inter"] / union if union > 0 else 0.0,
        slot["inter"] / left if left > 0 else 0.0,
        slot["inter"] / right if right > 0 else 0.0,
    )


def _diff_overlaps(base_data: dict, cand_data: dict) -> list:
    base_ov = _aggregate_overlaps(base_data)
    cand_ov = _aggregate_overlaps(cand_data)
    diffs = []
    for left, right in sorted(set(base_ov) | set(cand_ov)):
        b_inter, b_ratio, b_lcov, b_rcov = _ratios(base_ov.get((left, right)))
        c_inter, c_ratio, c_lcov, c_rcov = _ratios(cand_ov.get((left, right)))
        diffs.append(
            {
                "left": left,
                "right": right,
                "baseline_intersection": b_inter,
                "candidate_intersection": c_inter,
                "intersection_delta": c_inter - b_inter,
                "baseline_overlap_ratio": b_ratio,
                "candidate_overlap_ratio": c_ratio,
                "overlap_ratio_delta": c_ratio - b_ratio,
                "baseline_left_coverage": b_lcov,
                "candidate_left_coverage": c_lcov,
                "left_coverage_delta": c_lcov - b_lcov,
                "baseline_right_coverage": b_rcov,
                "candidate_right_coverage": c_rcov,
                "right_coverage_delta": c_rcov - b_rcov,
            }
        )
    diffs.sort(
        key=lambda item: (
            -abs(item["overlap_ratio_delta"]),
            item["left"],
            item["right"],
        )
    )
    return diffs


def _diff_sync(base_data: dict, cand_data: dict) -> dict:
    base_sync = base_data.get("synchronization_counts") or {}
    cand_sync = cand_data.get("synchronization_counts") or {}
    by_marker = {}
    for name in sorted(set(base_sync) | set(cand_sync)):
        b_cnt = int(base_sync.get(name, 0))
        c_cnt = int(cand_sync.get(name, 0))
        by_marker[name] = {
            "baseline": b_cnt,
            "candidate": c_cnt,
            "delta": c_cnt - b_cnt,
        }
    b_total = sum(int(v) for v in base_sync.values())
    c_total = sum(int(v) for v in cand_sync.values())
    return {
        "baseline_total": b_total,
        "candidate_total": c_total,
        "delta": c_total - b_total,
        "by_marker": by_marker,
    }


def _core_span_stats(data: dict) -> tuple:
    spans = {}
    independent_clocks = data.get("clock_scope") == "subcore"
    for row in data["pipelines"]:
        core = _core_key(row)
        if core is None:
            continue
        scope = (core, row.get("subcore")) if independent_clocks else core
        first = float(row["first"])
        last = float(row["last"])
        if scope not in spans:
            spans[scope] = [first, last]
        else:
            spans[scope][0] = min(spans[scope][0], first)
            spans[scope][1] = max(spans[scope][1], last)
    if not spans:
        return 0.0, 0.0
    durations = [end - start for start, end in spans.values()]
    return sum(durations), max(durations)


def _pipe_name(endpoint: str) -> str:
    return endpoint.rsplit(".", 1)[-1]


def _is_move_compute_pair(entry: dict) -> bool:
    left = _pipe_name(entry["left"])
    right = _pipe_name(entry["right"])
    return (left in _DATA_MOVE_PIPES and right in _COMPUTE_PIPES) or (
        right in _DATA_MOVE_PIPES and left in _COMPUTE_PIPES
    )


def _pct_finding(pct, threshold, neg_tag, pos_tag, label):
    if pct is None or abs(pct) < threshold:
        return None
    return {
        "tag": neg_tag if pct < 0 else pos_tag,
        "detail": f"{label} {pct:+.1%}",
    }


def _overlap_finding(overlaps: list):
    for pair in overlaps:
        if not _is_move_compute_pair(pair):
            continue
        delta = pair["overlap_ratio_delta"]
        if abs(delta) >= OVERLAP_DELTA_THRESHOLD:
            tag = "overlap_improved" if delta > 0 else "overlap_regressed"
            base_ratio = pair["baseline_overlap_ratio"]
            cand_ratio = pair["candidate_overlap_ratio"]
            return {
                "tag": tag,
                "pair": f"{pair['left']}<->{pair['right']}",
                "detail": (
                    f"overlap_ratio {base_ratio:.3f} -> {cand_ratio:.3f} ({delta:+.3f})"
                ),
            }
    return None


def _skew_finding(skew: list):
    if not skew:
        return None
    worst = skew[0]
    if abs(worst["skew_delta"]) < SKEW_DELTA_THRESHOLD:
        return None
    tag = (
        "tail_core_skew_worsened"
        if worst["skew_delta"] > 0
        else "tail_core_skew_improved"
    )
    return {
        "tag": tag,
        "lane": f"{worst['subcore']}.{worst['pipeline']}",
        "detail": f"max/mean {worst['baseline_skew']:.2f} -> {worst['candidate_skew']:.2f}",
    }


def _volume_findings(totals: dict, lanes: list) -> list:
    scalar_base = sum(x["baseline_busy"] for x in lanes if "SCALAR" in x["pipeline"])
    scalar_cand = sum(x["candidate_busy"] for x in lanes if "SCALAR" in x["pipeline"])
    items = [
        _pct_finding(
            totals["internal_gap_delta_pct"],
            RELATIVE_DELTA_THRESHOLD,
            "internal_gap_reduced",
            "internal_gap_increased",
            "internal_gap_time",
        ),
        _pct_finding(
            _pct_delta(scalar_base, scalar_cand),
            SCALAR_DELTA_THRESHOLD,
            "scalar_overhead_reduced",
            "scalar_overhead_increased",
            "SCALAR busy_time",
        ),
    ]
    return [item for item in items if item is not None]


def _sync_finding(sync: dict):
    if sync["delta"] == 0:
        return None
    tag = "sync_markers_reduced" if sync["delta"] < 0 else "sync_markers_increased"
    return {
        "tag": tag,
        "detail": (
            f"synchronization_counts {sync['baseline_total']} "
            f"-> {sync['candidate_total']}"
        ),
    }


def _build_findings(
    totals: dict,
    lanes: list,
    overlaps: list,
    skew: list,
    sync: dict,
    unit_count_mismatch: bool = False,
) -> list:
    findings = []
    ov_item = _overlap_finding(overlaps)
    if ov_item:
        findings.append(ov_item)
    if not unit_count_mismatch:
        findings.extend(_volume_findings(totals, lanes))
    sync_item = _sync_finding(sync)
    if sync_item:
        findings.append(sync_item)
    skew_item = _skew_finding(skew)
    if skew_item:
        findings.append(skew_item)
    if not unit_count_mismatch:
        busy_item = _pct_finding(
            totals["busy_delta_pct"],
            RELATIVE_DELTA_THRESHOLD,
            "busy_time_reduced",
            "busy_time_increased",
            "total busy_time",
        )
        if busy_item:
            findings.append(busy_item)
    if not findings:
        return [
            {
                "tag": "no_material_change",
                "detail": "no metric crossed attribution thresholds",
            }
        ]
    return findings


def _compute_totals(base_data: dict, cand_data: dict, lanes: list) -> dict:
    b_busy = sum(item["baseline_busy"] for item in lanes)
    c_busy = sum(item["candidate_busy"] for item in lanes)
    b_gap = sum(
        item["baseline_gap"] for item in lanes if item["baseline_gap"] is not None
    )
    c_gap = sum(
        item["candidate_gap"] for item in lanes if item["candidate_gap"] is not None
    )
    b_events = int(base_data.get("event_count", 0))
    c_events = int(cand_data.get("event_count", 0))
    b_span_sum, b_span_max = _core_span_stats(base_data)
    c_span_sum, c_span_max = _core_span_stats(cand_data)
    return {
        "baseline_busy": b_busy,
        "candidate_busy": c_busy,
        "busy_delta": c_busy - b_busy,
        "busy_delta_pct": _pct_delta(b_busy, c_busy),
        "baseline_internal_gap": b_gap,
        "candidate_internal_gap": c_gap,
        "internal_gap_delta": c_gap - b_gap,
        "internal_gap_delta_pct": _pct_delta(b_gap, c_gap),
        "baseline_events": b_events,
        "candidate_events": c_events,
        "events_delta": c_events - b_events,
        "baseline_core_span_sum": b_span_sum,
        "candidate_core_span_sum": c_span_sum,
        "core_span_sum_delta": c_span_sum - b_span_sum,
        "baseline_max_core_span": b_span_max,
        "candidate_max_core_span": c_span_max,
        "max_core_span_delta": c_span_max - b_span_max,
    }


def diff_pipelines(
    baseline: dict, candidate: dict, launch_index: int | None = None
) -> dict:
    """Compute a structured A/B pipeline attribution diff between two summaries."""
    base_data = _unwrap_report(baseline, "baseline", launch_index=launch_index)
    cand_data = _unwrap_report(candidate, "candidate", launch_index=launch_index)
    warnings, unit_count_mismatch = _check_comparability(base_data, cand_data)
    lanes, skew = _diff_lanes(base_data, cand_data)
    overlaps = _diff_overlaps(base_data, cand_data)
    sync = _diff_sync(base_data, cand_data)
    totals = _compute_totals(base_data, cand_data, lanes)
    return {
        "schema_version": 1,
        "kind": base_data["kind"],
        "source": base_data["source"],
        "time_unit": base_data["time_unit"],
        "clock_scope": base_data["clock_scope"],
        "warnings": warnings,
        "totals": totals,
        "findings": _build_findings(
            totals, lanes, overlaps, skew, sync, unit_count_mismatch
        ),
        "lanes": lanes,
        "overlaps": overlaps,
        "skew": skew,
        "synchronization": sync,
    }


def _format_finding(finding: dict) -> str:
    scope = finding.get("pair") or finding.get("lane")
    label = f"{finding['tag']} [{scope}]" if scope else finding["tag"]
    return f"{label} ({finding['detail']})"


def _format_lane_and_overlap_lines(report: dict) -> list:
    lines = []
    if report["lanes"]:
        lines.append("  top lanes:")
        for item in report["lanes"][:5]:
            pct = (
                f" ({item['busy_delta_pct']:+.1%})"
                if item["busy_delta_pct"] is not None
                else ""
            )
            lines.append(
                f"    {item['subcore']}.{item['pipeline']}: "
                f"{item['baseline_busy']:.2f} -> {item['candidate_busy']:.2f} "
                f"({item['busy_delta']:+.2f}{pct})"
            )
    if report["overlaps"]:
        lines.append("  top overlaps:")
        for item in report["overlaps"][:5]:
            lines.append(
                f"    {item['left']}<->{item['right']}: "
                f"{item['baseline_overlap_ratio']:.3f} -> "
                f"{item['candidate_overlap_ratio']:.3f} "
                f"({item['overlap_ratio_delta']:+.3f})"
            )
    return lines


def _format_skew_and_sync_lines(report: dict) -> list:
    lines = []
    if report["skew"]:
        lines.append("  top skew:")
        for item in report["skew"][:3]:
            lines.append(
                f"    {item['subcore']}.{item['pipeline']}: "
                f"{item['baseline_skew']:.2f} -> {item['candidate_skew']:.2f} "
                f"({item['skew_delta']:+.2f}, max={item['candidate_max_core']})"
            )
    sync = report["synchronization"]
    if sync["delta"] != 0 or sync["by_marker"]:
        markers = ", ".join(
            f"{name} {val['baseline']}->{val['candidate']}"
            for name, val in sync["by_marker"].items()
            if val["delta"] != 0
        )
        suffix = f" ({markers})" if markers else ""
        lines.append(
            f"  sync markers: {sync['baseline_total']} -> {sync['candidate_total']} "
            f"({sync['delta']:+d}){suffix}"
        )
    return lines


def format_text(report: dict) -> str:
    """Render a concise human-readable A/B attribution summary."""
    t = report["totals"]
    unit = report["time_unit"]
    header = (
        f"Pipeline Diff ({report['kind']} / {report['source']} / {unit}, "
        f"scope={report['clock_scope']})"
    )
    busy_line = (
        f"  total busy: {t['baseline_busy']:.2f} -> {t['candidate_busy']:.2f} "
        f"({t['busy_delta']:+.2f} {unit})"
    )
    gap_line = (
        f"  internal gap: {t['baseline_internal_gap']:.2f} -> "
        f"{t['candidate_internal_gap']:.2f} ({t['internal_gap_delta']:+.2f} {unit})"
    )
    span_line = (
        f"  max core span: {t['baseline_max_core_span']:.2f} -> "
        f"{t['candidate_max_core_span']:.2f} ({t['max_core_span_delta']:+.2f} {unit})"
    )
    lines = [
        header,
        busy_line,
        gap_line,
        span_line,
        "  findings: " + "; ".join(_format_finding(f) for f in report["findings"]),
    ]
    if report["warnings"]:
        lines.append("  warnings: " + "; ".join(report["warnings"]))
    lines.extend(_format_lane_and_overlap_lines(report))
    lines.extend(_format_skew_and_sync_lines(report))
    return "\n".join(lines)


def _load_input(path: str, kind: str) -> dict:
    target = Path(path)
    if target.suffix.lower() == ".json":
        payload = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(payload, dict) and (
            "pipelines" in payload or isinstance(payload.get("diagnostics"), dict)
        ):
            return payload
    return analyze(target, kind=kind)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--baseline", required=True, help="Baseline summary JSON or trace/db path"
    )
    parser.add_argument(
        "--candidate", required=True, help="Candidate summary JSON or trace/db path"
    )
    parser.add_argument(
        "--kind",
        choices=("npusim", "msopprof", "msprof"),
        default="npusim",
        help=(
            "npusim: 950+ CA sim; msopprof: board Pipe/Instr or 910B/C sim; "
            "msprof: board BIU timeline"
        ),
    )
    parser.add_argument(
        "--launch-index",
        type=int,
        help="Launch index when reading multi-launch tool-npusim reports",
    )
    parser.add_argument("--format", choices=("json", "text"), default="json")
    parser.add_argument("--output", help="Optional output file path")
    args = parser.parse_args(argv)
    try:
        base_payload = _load_input(args.baseline, args.kind)
        cand_payload = _load_input(args.candidate, args.kind)
        report = diff_pipelines(
            base_payload, cand_payload, launch_index=args.launch_index
        )
    except (OSError, ValueError, TypeError) as exc:
        _emit(f"error: {exc}", stream=sys.stderr)
        return 1
    rendered = (
        format_text(report)
        if args.format == "text"
        else json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False)
    )
    if args.output:
        Path(args.output).write_text(rendered + "\n", encoding="utf-8")
    else:
        _emit(rendered)
    return 0


if __name__ == "__main__":
    sys.exit(main())
