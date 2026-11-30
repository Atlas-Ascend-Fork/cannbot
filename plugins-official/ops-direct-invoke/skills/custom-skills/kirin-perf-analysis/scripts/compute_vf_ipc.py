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

"""Compute per-VF vector IPC from Kirin camodel instruction logs.

Primary metric (``ipc_vf``):
    per-VF:          sum(RVECEX) / sum(per-VF non-PUSHQ execution windows)
    case_aggregate:  sum(RVECEX) / (last non-PUSHQ cycle - first non-PUSHQ cycle + 1)

The VF window includes RVECSU/RVECLD/RVECST and dependency bubbles inside the
VF, but excludes PUSHQ events and VF queue wait.
A case with ``ipc_vf < --min-ipc`` (default 0.6) is marked
``below_threshold`` for diagnostics only; this is not an acceptance gate.

Diagnostic metrics:
    ipc_ex   RVECEX count / (last RVECEX cycle - first RVECEX cycle); EX-only window
    ipc_lat  RVECEX count / (VF push cycle - VF popped cycle); includes queue wait

Two log layouts are supported:
  long  ... (PC: 0x...) PUSHQ : (Binary: 0x...) (ID: n) VF
  short ... (PC: 0x...) PUSHQ
When the short layout has no VF marker/ID, per-VF grouping is unavailable; the
script falls back to one case-level aggregate window and marks ``mode`` =
``case_aggregate`` (``per_vf_available`` = false). Do not fabricate per-VF
counts or distributions in that mode.

Log discovery supports ``pem.veccore0``, ``core0.veccore0``, ``ca.veccore0``
and ``ca0.veccore0`` instruction logs, including split ``.1.dump`` files.

Usage:
  python3 compute_vf_ipc.py --log-root <camodel-root> \
      --out-md vf-ipc.md --out-json vf-ipc.json
  python3 compute_vf_ipc.py --sim-log <sim_log-dir> --case-id 11 \
      --out-md vf-ipc.md --out-json vf-ipc.json
"""

import argparse
import json
import logging
import re
import statistics
import sys
from pathlib import Path

PREFIXES = ("pem.veccore0", "core0.veccore0", "ca.veccore0", "ca0.veccore0")
LOG_RE = re.compile(
    r"^\[info\] \[(\d+)\] \(PC: (0x[0-9a-fA-F]+)\)\s+([A-Za-z0-9_]+)\s*"
    r"(?::\s*\(Binary: 0x[0-9a-fA-F]+\)\s*\(ID:\s*(\d+)\)\s*(\S+))?"
)

LOGGER = logging.getLogger(__name__)
# 数据输出专用 logger：VF IPC 表格与 wrote 摘要走 stdout，诊断走 stderr（G.LOG.02）。
DATA_LOGGER = logging.getLogger(__name__ + ".data")
DATA_LOGGER.addHandler(logging.StreamHandler(sys.stdout))
DATA_LOGGER.handlers[0].setFormatter(logging.Formatter("%(message)s"))
DATA_LOGGER.propagate = False
DATA_LOGGER.setLevel(logging.INFO)


def merge_log(root, base):
    parts = []
    first = root / f"{base}.dump"
    if not first.is_file():
        return None
    parts.append(first)
    idx = 1
    while True:
        path = root / f"{base}.{idx}.dump"
        if not path.is_file():
            break
        parts.append(path)
        idx += 1
    return "\n".join(p.read_text(errors="replace") for p in parts)


def find_logs(case_dir):
    case_dir = Path(case_dir)
    candidates = [case_dir, case_dir / "sim_log"]
    for base in candidates:
        if not base.is_dir():
            continue
        for prefix in PREFIXES:
            if (base / f"{prefix}.instr_log.dump").is_file():
                return base, prefix
    return None, None


def parse_entries(text):
    entries = []
    for line in text.splitlines():
        m = LOG_RE.match(line)
        if not m:
            continue
        ts, pc, stage, inst_id, op = m.groups()
        entries.append(
            {
                "ts": int(ts),
                "pc": pc,
                "stage": stage,
                "id": (inst_id or "").lstrip("0") or "",
                "op": op,
            }
        )
    return entries


def natural_key(case):
    try:
        return (0, int(case), case)
    except ValueError:
        return (1, 0, case)


def _pair_latency(entries, popped_entries):
    """按 push/popped 顺序配对计算总排队周期；不可用时返回 None。"""
    pushed = sorted(e.get("ts", 0) for e in entries if e.get("stage") == "PUSHQ")
    popped = sorted(e.get("ts", 0) for e in popped_entries if e.get("stage") == "PUSHQ")
    if not pushed or not popped:
        return None
    pairs = list(zip(pushed, popped))
    return sum(max(0, push - pop) for push, pop in pairs) or None


def _bounds(entries):
    """事件列表的 (first, last) 周期；空列表返回 None。"""
    ts_list = [e.get("ts", 0) for e in entries]
    if not ts_list:
        return None
    return min(ts_list), max(ts_list)


def _aggregate_ipcs(ex_instr, ex_cycles, vf_cycles, lat_cycles):
    """case 级三个口径的 IPC。"""
    return {
        "ipc_ex": ex_instr / ex_cycles,
        "ipc_vf": ex_instr / vf_cycles,
        "ipc_lat": (ex_instr / lat_cycles) if lat_cycles else None,
    }


def _select_ipc(ipcs, metric):
    """按 metric（ex/vf/lat）取对应 IPC。"""
    return {
        "ex": ipcs.get("ipc_ex"),
        "vf": ipcs.get("ipc_vf"),
        "lat": ipcs.get("ipc_lat"),
    }.get(metric)


def _aggregate_summary(
    min_ipc, metric, ex_instr, ex_cycles, vf_cycles, lat_cycles, ipcs
):
    """case_aggregate 模式的 summary。"""
    return {
        "mode": "case_aggregate",
        "per_vf_available": False,
        "vf_count": None,
        "ex_instr": ex_instr,
        "ex_cycles": ex_cycles,
        "ipc_ex": ipcs.get("ipc_ex"),
        "vf_cycles": vf_cycles,
        "ipc_vf": ipcs.get("ipc_vf"),
        "lat_cycles": lat_cycles,
        "ipc_lat": ipcs.get("ipc_lat"),
        "selected_metric": metric,
        "selected_ipc": _select_ipc(ipcs, metric),
        "min_ipc": min_ipc,
        "below_threshold_vfs": None,
        "per_vf": None,
    }


def build_case_aggregate(case, entries, popped_entries, min_ipc, metric, reason):
    """Case-level IPC fallback when the dump has no per-VF marker/ID.

    Uses one whole-case VF window: first/last non-PUSHQ instruction. This is the
    same definition as ``IPC_vf`` in the report template, but it cannot produce
    per-VF counts, distributions or a below-threshold VF count.
    """
    ex = [e for e in entries if e.get("stage") == "RVECEX"]
    if not ex:
        return {
            "case": case,
            "status": "unavailable",
            "verdict": "unavailable",
            "reason": "no RVECEX instructions in instr_log.dump",
        }
    non_pushq = [e for e in entries if e.get("stage") != "PUSHQ"]
    vf_bounds = _bounds(non_pushq)
    ex_bounds = _bounds(ex)
    vf_cycles = max(1, vf_bounds[1] - vf_bounds[0] + 1)
    ex_cycles = max(1, ex_bounds[1] - ex_bounds[0] + 1)

    lat_cycles = _pair_latency(entries, popped_entries)

    ex_instr = len(ex)
    ipcs = _aggregate_ipcs(ex_instr, ex_cycles, vf_cycles, lat_cycles)
    selected = _select_ipc(ipcs, metric)
    verdict = (
        "pass" if selected is not None and selected >= min_ipc else "below_threshold"
    )
    summary = _aggregate_summary(
        min_ipc, metric, ex_instr, ex_cycles, vf_cycles, lat_cycles, ipcs
    )
    return {
        "case": case,
        "status": "complete",
        "mode": "case_aggregate",
        "per_vf_available": False,
        "reason": reason,
        "summary": summary,
        "verdict": verdict,
        "groups": [],
        "per_vf": [],
    }


def _load_entries(log_dir):
    """定位并解析 instr/popped 日志；找不到 instr 返回 (None, None)。"""
    instr = merge_log(log_dir, "core0.veccore0.instr_log")
    prefix = "core0.veccore0"
    if instr is None:
        for candidate in PREFIXES:
            instr = merge_log(log_dir, f"{candidate}.instr_log")
            if instr is not None:
                prefix = candidate
                break
    if instr is None:
        return None, None
    popped = merge_log(log_dir, f"{prefix}.instr_popped_log")

    entries = parse_entries(instr)
    entries.sort(key=lambda e: e.get("ts", 0))
    popped_entries = parse_entries(popped) if popped else []
    return entries, popped_entries


def _extract_vfs(entries, popped_entries):
    """提取 PUSHQ/VF 事件与 popped 时刻。"""
    vfs = []
    for e in entries:
        if e.get("stage") == "PUSHQ" and e.get("op") == "VF":
            vfs.append(e)
    vfs.sort(
        key=lambda e: (e.get("ts", 0), int(e.get("id") or 0) if e.get("id") else 0)
    )
    popped_vf = {}
    for e in popped_entries:
        if e.get("stage") == "PUSHQ" and e.get("op") == "VF":
            popped_vf[e.get("id")] = e.get("ts")
    return vfs, popped_vf


def _collect_per_vf(vfs, buckets, popped_vf):
    """逐 VF 计算 IPC 记录并按 vf_pc 聚合，返回 (per_vf, groups)。"""
    per_vf = []
    groups = {}
    for vf, bucket in zip(vfs, buckets):
        rec = _vf_record(vf, bucket, popped_vf)
        if rec is None:
            continue
        per_vf.append(rec)
        _accumulate_group(groups, vf, rec)
    return per_vf, groups


def _bucket_entries(entries, vfs):
    """按最近的 VF push 时刻把指令分桶。"""
    buckets = [[] for _ in vfs]
    pointer = 0
    for entry in entries:
        while pointer < len(vfs) and vfs[pointer].get("ts", 0) < entry.get("ts", 0):
            pointer += 1
        if pointer >= len(vfs):
            pointer = len(vfs) - 1
        buckets[pointer].append(entry)
    return buckets


def _vf_record(vf, bucket, popped_vf):
    """单个 VF 窗口的 IPC 记录；bucket 无 RVECEX 时返回 None。"""
    non_pushq = [e for e in bucket if e.get("stage") != "PUSHQ"]
    ex = [e for e in non_pushq if e.get("stage") == "RVECEX"]
    if not ex:
        return None
    ex_first = min(e.get("ts", 0) for e in ex)
    ex_last = max(e.get("ts", 0) for e in ex)
    ex_cycles = max(1, ex_last - ex_first + 1)
    if non_pushq:
        vf_first = min(e.get("ts", 0) for e in non_pushq)
        vf_last = max(e.get("ts", 0) for e in non_pushq)
        vf_cycles = max(1, vf_last - vf_first + 1)
    else:
        vf_first = vf_last = vf.get("ts", 0)
        vf_cycles = 1
    lat_cycles = None
    if vf.get("id") in popped_vf:
        lat_cycles = max(1, vf.get("ts", 0) - popped_vf.get(vf.get("id"), 0))
    return {
        "vf_id": vf.get("id"),
        "vf_pc": vf.get("pc"),
        "ex_instr": len(ex),
        "ex_first": ex_first,
        "ex_last": ex_last,
        "ex_cycles": ex_cycles,
        "ipc_ex": len(ex) / ex_cycles,
        "vf_first": vf_first,
        "vf_last": vf_last,
        "vf_cycles": vf_cycles,
        "ipc_vf": len(ex) / vf_cycles,
        "lat_cycles": lat_cycles,
        "ipc_lat": (len(ex) / lat_cycles) if lat_cycles else None,
    }


def _accumulate_group(groups, vf, rec):
    """按 vf_pc 聚合 per-VF 记录。"""
    group = groups.setdefault(
        vf.get("pc"),
        {
            "vf_pc": vf.get("pc"),
            "vf_count": 0,
            "ex_instr": 0,
            "ex_cycles": 0,
            "vf_cycles": 0,
            "lat_cycles": 0,
        },
    )
    group["vf_count"] += 1
    group["ex_instr"] += rec.get("ex_instr", 0)
    group["ex_cycles"] += rec.get("ex_cycles", 0)
    group["vf_cycles"] += rec.get("vf_cycles", 0)
    if rec.get("lat_cycles"):
        group["lat_cycles"] += rec.get("lat_cycles", 0)


def _sum_field(per_vf, key):
    return sum(r.get(key) or 0 for r in per_vf if r.get(key) is not None)


def _ipc_ratio(total_ex, cycles):
    return (total_ex / cycles) if cycles else None


def _count_below_threshold(values, min_ipc):
    return sum(1 for v in values if v is not None and v < min_ipc)


def _per_vf_summary(metric, min_ipc, per_vf, groups):
    """per-VF 模式的 summary 与 verdict。"""
    total_ex = _sum_field(per_vf, "ex_instr")
    total_ex_cycles = _sum_field(per_vf, "ex_cycles")
    total_vf_cycles = _sum_field(per_vf, "vf_cycles")
    total_lat_cycles = _sum_field(per_vf, "lat_cycles")
    ipc_ex = _ipc_ratio(total_ex, total_ex_cycles)
    ipc_vf = _ipc_ratio(total_ex, total_vf_cycles)
    ipc_lat = _ipc_ratio(total_ex, total_lat_cycles)

    values = {
        "ex": [r.get("ipc_ex") for r in per_vf],
        "vf": [r.get("ipc_vf") for r in per_vf],
        "lat": [r.get("ipc_lat") for r in per_vf if r.get("ipc_lat") is not None],
    }
    selected = {"ex": ipc_ex, "vf": ipc_vf, "lat": ipc_lat}.get(metric)
    verdict = (
        "pass" if selected is not None and selected >= min_ipc else "below_threshold"
    )

    for group in groups.values():
        group["ipc_ex"] = _ipc_ratio(group["ex_instr"], group["ex_cycles"])
        group["ipc_vf"] = _ipc_ratio(group["ex_instr"], group["vf_cycles"])
        group["ipc_lat"] = _ipc_ratio(group["ex_instr"], group["lat_cycles"])

    summary = {
        "mode": "per_vf",
        "per_vf_available": True,
        "vf_count": len(per_vf),
        "ex_instr": total_ex,
        "ex_cycles": total_ex_cycles,
        "ipc_ex": ipc_ex,
        "vf_cycles": total_vf_cycles,
        "ipc_vf": ipc_vf,
        "lat_cycles": total_lat_cycles,
        "ipc_lat": ipc_lat,
        "selected_metric": metric,
        "selected_ipc": selected,
        "min_ipc": min_ipc,
        "below_threshold_vfs": _count_below_threshold(
            values.get(metric) or [], min_ipc
        ),
        "per_vf": {
            key: _distribution(values.get(key) or []) for key in ("ex", "vf", "lat")
        },
    }
    return summary, verdict


def build_case(case, log_dir, min_ipc, metric):
    entries, popped_entries = _load_entries(log_dir)
    if entries is None:
        return {
            "case": case,
            "status": "unavailable",
            "verdict": "unavailable",
            "reason": "veccore0 instr_log.dump not found",
        }
    vfs, popped_vf = _extract_vfs(entries, popped_entries)

    if not vfs:
        return build_case_aggregate(
            case,
            entries,
            popped_entries,
            min_ipc,
            metric,
            "short instr_log: VF marker/ID unavailable; case-level aggregate window used",
        )

    buckets = _bucket_entries(entries, vfs)
    per_vf, groups = _collect_per_vf(vfs, buckets, popped_vf)

    if not per_vf:
        return build_case_aggregate(
            case,
            entries,
            popped_entries,
            min_ipc,
            metric,
            "VF markers present but no RVECEX assigned; case-level aggregate window used",
        )

    summary, verdict = _per_vf_summary(metric, min_ipc, per_vf, groups)
    return {
        "case": case,
        "status": "complete",
        "mode": "per_vf",
        "per_vf_available": True,
        "log_dir": str(log_dir),
        "summary": summary,
        "verdict": verdict,
        "groups": sorted(groups.values(), key=lambda g: -(g.get("ex_instr") or 0)),
        "per_vf": per_vf,
    }


def _distribution(values):
    if not values:
        return None
    return {
        "min": min(values),
        "median": statistics.median(values),
        "mean": statistics.mean(values),
        "max": max(values),
    }


def fmt(value, digits=3):
    return "-" if value is None else f"{value:.{digits}f}"


_CALIBER_NOTES = [
    "",
    "## 口径",
    "",
    "- `IPC_vf = Σ RVECEX / Σ per-VF (last_non_PUSHQ - first_non_PUSHQ + 1)`；"
    "无 per-VF 边界时退化为整个 case 的 `last_non_PUSHQ - first_non_PUSHQ + 1`"
    "（`case_aggregate`），默认用于 `<0.6` 诊断。",
    "- `IPC_ex = Σ RVECEX / Σ per-VF (last_RVECEX - first_RVECEX)`；无 per-VF 边界时退化为整个 case 的 EX 窗口，诊断用。",
    "- `IPC_lat = Σ RVECEX / Σ (VF_push - VF_popped)`；无 VF ID 时按 push/popped 顺序配对，包含队列等待，只作参考。",
    "- 整体 IPC 用 totals 相除（加权），不是每个 VF IPC 的简单平均。",
    "- 该日志版本没有 `vf_real_execute_time` 时，`IPC_vf` 是按 VF 执行窗口重建的代理值。",
    "",
]


def _fmt_case_row(case):
    """单 case 的摘要表行。"""
    s = case.get("summary") or {}
    return "| {case} | {vfs} | {ex} | {vfc} | {ipcv} | {exc} | {ipce} | {lat} | {ipcl} | {verdict} |".format(
        case=case.get("case"),
        vfs="-" if s.get("vf_count") is None else s.get("vf_count"),
        ex=s.get("ex_instr"),
        exc=s.get("ex_cycles"),
        ipce=fmt(s.get("ipc_ex")),
        vfc=s.get("vf_cycles"),
        ipcv=fmt(s.get("ipc_vf")),
        lat=s.get("lat_cycles") or "-",
        ipcl=fmt(s.get("ipc_lat")),
        verdict=case.get("verdict"),
    )


def _append_case_rows(lines, cases):
    """逐 case 摘要表行。"""
    for case in cases:
        if case.get("status") != "complete":
            lines.append(
                f"| {case.get('case')} | - | - | - | - | - | - | - | - | {case.get('verdict')} |"
            )
            continue
        lines.append(_fmt_case_row(case))


def _append_aggregate_note(lines, cases):
    """case_aggregate 模式说明行。"""
    aggregate = [c.get("case") for c in cases if c.get("mode") == "case_aggregate"]
    if aggregate:
        lines.append("")
        lines.append(
            "- `case_aggregate`（无 per-VF marker/ID）："
            + ", ".join(aggregate)
            + "；VF 数/低于阈值的 VF 数/per-VF 分布不可用，表中用 `-` 表示。"
        )


def render_md(cases, log_root, metric, min_ipc):
    lines = [
        "# Kirin VF IPC",
        "",
        f"- log-root: `{log_root}`",
        f"- selected metric: `{metric}`（`vf` = 整个 VF 执行窗口，默认诊断口径；`ex` = 仅 RVECEX 首→尾窗口；`lat` = VF push-popped，含排队）",
        f"- threshold: `{min_ipc}`；低于阈值的 case 标记为 `below_threshold`（仅诊断，不作为验收门禁）。",
        "",
        "| case | VFs | EX instr | VF cycles | IPC_vf | EX cycles | IPC_ex | lat cycles | IPC_lat | verdict |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    _append_case_rows(lines, cases)
    _append_aggregate_note(lines, cases)
    lines += _CALIBER_NOTES
    return "\n".join(lines)


def parse_args():
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--log-root",
        default=None,
        help="root containing <case>/sim_log or <case>/<prefix>.instr_log.dump",
    )
    ap.add_argument("--sim-log", default=None, help="single sim_log directory")
    ap.add_argument("--case-id", default=None, help="case id for --sim-log")
    ap.add_argument("--cases", default=None)
    ap.add_argument("--out-md", required=True)
    ap.add_argument("--out-json", required=True)
    ap.add_argument("--min-ipc", type=float, default=0.6)
    ap.add_argument("--ipc-metric", choices=("ex", "vf", "lat"), default="vf")
    ap.add_argument("--no-per-vf", action="store_true")
    ap.add_argument(
        "--strict",
        action="store_true",
        help="fail only when IPC cannot be computed; below-threshold is diagnostic",
    )
    return ap.parse_args()


def collect_cases(args):
    """收集待分析的 case 列表；输入非法（log-root 不存在）时返回 None。"""
    selected = None
    if args.cases:
        selected = set(x.strip() for x in args.cases.split(",") if x.strip())

    cases = []
    if args.sim_log:
        sim = Path(args.sim_log).resolve()
        case = args.case_id or (sim.parent.name if sim.name == "sim_log" else sim.name)
        if selected is None or case in selected:
            cases.append(
                build_case(case, Path(args.sim_log), args.min_ipc, args.ipc_metric)
            )
        return cases
    root = Path(args.log_root)
    if not root.is_dir():
        LOGGER.error("error: log-root not found: %s", root)
        return None
    for child in sorted(root.iterdir(), key=lambda p: natural_key(p.name)):
        if not child.is_dir():
            continue
        if selected is not None and child.name not in selected:
            continue
        base, prefix = find_logs(child)
        if base is None:
            cases.append(
                {
                    "case": child.name,
                    "status": "unavailable",
                    "verdict": "unavailable",
                    "reason": "veccore0 instr_log.dump not found",
                }
            )
            continue
        cases.append(build_case(child.name, base, args.min_ipc, args.ipc_metric))
    return cases


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = parse_args()

    if not args.log_root and not args.sim_log:
        LOGGER.error("error: provide --log-root or --sim-log")
        return 2
    cases = collect_cases(args)
    if cases is None:
        return 2

    for case in cases:
        if args.no_per_vf:
            case.pop("per_vf", None)
    out = {
        "log_root": args.log_root,
        "sim_log": args.sim_log,
        "selected_metric": args.ipc_metric,
        "min_ipc": args.min_ipc,
        "cases": cases,
    }
    Path(args.out_md).write_text(
        render_md(cases, args.log_root or args.sim_log, args.ipc_metric, args.min_ipc)
    )
    Path(args.out_json).write_text(json.dumps(out, indent=2, ensure_ascii=False))
    DATA_LOGGER.info("wrote %s and %s", args.out_md, args.out_json)

    unavailable = [c.get("case") for c in cases if c.get("status") != "complete"]
    below = [c.get("case") for c in cases if c.get("verdict") == "below_threshold"]
    if below:
        LOGGER.warning("below_threshold (diagnostic only): %s", ",".join(below))
    if args.strict and unavailable:
        LOGGER.error("error: unavailable=%s below_threshold=%s", unavailable, below)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
