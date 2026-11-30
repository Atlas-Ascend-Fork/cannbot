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

"""Analyze a Chrome Trace (msopprof simulator) for pipeline utilization, gaps and overlap.

Usage:
  python3 analyze_trace.py --trace trace.json --out-md trace_analysis.md --out-json trace_analysis.json

Units: Chrome trace ts/dur are microseconds for msopprof output (displayTimeUnit is a
viewer hint only). The report labels everything in us.
"""

import argparse
import collections
import json
import math
import sys
from pathlib import Path

from _log import DATA_LOGGER, setup_logging


def merge(intervals):
    merged = []
    for s, e in sorted((max(0.0, s), max(0.0, e)) for s, e in intervals if e > s):
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


def total_len(merged):
    return sum(e - s for s, e in merged)


def intersect(a, b):
    i = j = 0
    out = []
    while i < len(a) and j < len(b):
        s = max(a[i][0], b[j][0])
        e = min(a[i][1], b[j][1])
        if e > s:
            out.append((s, e))
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return out


def gaps(merged, start, end):
    out = []
    cur = start
    for s, e in merged:
        if s > cur:
            out.append((cur, s))
        cur = max(cur, e)
    if cur < end:
        out.append((cur, end))
    return out


def pct(x, y):
    return 100.0 * x / y if y else 0.0


def fmt(x):
    return f"{x:.3f}"


def load_events(path):
    data = json.loads(Path(path).read_text())
    events = data.get("traceEvents", data)
    out = []
    for e in events:
        if e.get("ph") != "X":
            continue
        try:
            ts = float(e.get("ts", 0))
            dur = float(e.get("dur", 0))
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(ts) and math.isfinite(dur)) or dur <= 0:
            continue
        out.append(
            {
                "ts": ts,
                "dur": dur,
                "end": ts + dur,
                "name": str(e.get("name", "?")),
                "pid": str(e.get("pid", "?")),
                "tid": str(e.get("tid", "?")),
                "pc": str((e.get("args") or {}).get("pc_addr", "")),
            }
        )
    return out, data


def _pipe_stats(evs, start, end):
    """单个 pipe 的事件区间统计。"""
    intervals = [(e.get("ts", 0), e.get("end", 0)) for e in evs]
    merged = merge(intervals)
    busy = total_len(merged)
    span = end - start
    gs = gaps(merged, start, end)
    max_gap = max((b - a for a, b in gs), default=0.0)
    op_count = collections.Counter(e.get("name", "?") for e in evs)
    op_dur = collections.Counter()
    for e in evs:
        op_dur[e.get("name", "?")] += e.get("dur", 0)
    return {
        "events": len(evs),
        "busy_us": busy,
        "util_pct": pct(busy, span),
        "gap_us": span - busy,
        "max_gap_us": max_gap,
        "merged": merged,
        "gaps": gs,
        "top_ops_by_count": op_count.most_common(8),
        "top_ops_by_dur": [(k, round(v, 3)) for k, v in op_dur.most_common(8)],
        "events_list": evs,
    }


def _top_gaps(pipes):
    """每 pipe 取最大的 5 个 gap，并记录前后指令。"""
    top_gaps = []
    for tid, p in pipes.items():
        evs = p.get("events_list") or []
        for a, b in sorted(p.get("gaps") or [], key=lambda x: -(x[1] - x[0]))[:5]:
            before = [e for e in evs if e.get("end", 0) <= a + 1e-12]
            after = [e for e in evs if e.get("ts", 0) >= b - 1e-12]
            b_ev = max(before, key=lambda e: e.get("end", 0), default=None)
            a_ev = min(after, key=lambda e: e.get("ts", 0), default=None)
            top_gaps.append(
                {
                    "pipe": tid,
                    "start": a,
                    "end": b,
                    "dur": b - a,
                    "before": f"{b_ev.get('name')}@{b_ev.get('ts', 0):.3f}"
                    if b_ev
                    else "-",
                    "after": f"{a_ev.get('name')}@{a_ev.get('ts', 0):.3f}"
                    if a_ev
                    else "-",
                }
            )
    top_gaps.sort(key=lambda x: -x["dur"])
    return top_gaps


def _cross_pipe_stats(pipes, names, span):
    """跨 pipe 重叠与“A 空闲时 B 在忙”统计。"""
    overlap = {}
    idle_while_busy = []
    for i, a in enumerate(names):
        pa = pipes.get(a) or {}
        ga = pa.get("gaps") or []
        for b in names:
            if a == b:
                continue
            pb = pipes.get(b) or {}
            inter = total_len(intersect(ga, pb.get("merged") or []))
            if inter > 0:
                idle_while_busy.append(
                    {
                        "idle_pipe": a,
                        "busy_pipe": b,
                        "time_us": inter,
                        "pct_of_idle": pct(inter, pa.get("gap_us", 0)),
                    }
                )
        for b in names[i + 1:]:
            pb = pipes.get(b) or {}
            inter = total_len(intersect(pa.get("merged") or [], pb.get("merged") or []))
            if inter > 0:
                overlap[(a, b)] = {
                    "time_us": inter,
                    "pct_min_busy": pct(
                        inter, min(pa.get("busy_us", 0), pb.get("busy_us", 0))
                    ),
                    "pct_span": pct(inter, span),
                }
    idle_while_busy.sort(key=lambda x: -x["time_us"])
    return overlap, idle_while_busy


def _time_buckets(pipes, start, span):
    """20 时间分桶的每 pipe busy 占比。"""
    nb = 20
    width = span / nb if span else 0
    buckets = []
    for k in range(nb):
        bs = start + k * width
        be = bs + width
        row = {"bucket": k, "start": bs, "end": be, "pipes": {}}
        for tid, p in pipes.items():
            row["pipes"][tid] = pct(
                total_len(intersect(p.get("merged") or [], [(bs, be)])), width
            )
        buckets.append(row)
    return buckets


def _pc_hotspots(events):
    """按 PC 地址统计热点。"""
    pc = collections.Counter()
    pc_dur = collections.Counter()
    pc_pipes = collections.defaultdict(set)
    pc_ops = collections.defaultdict(collections.Counter)
    for e in events:
        addr = e.get("pc", "")
        if addr:
            pc[addr] += 1
            pc_dur[addr] += e.get("dur", 0)
            pc_pipes[addr].add(e.get("tid", "?"))
            pc_ops[addr][e.get("name", "?")] += 1
    hot = []
    for addr, count in pc.most_common(10):
        hot.append(
            {
                "pc": addr,
                "count": count,
                "dur_us": round(pc_dur.get(addr, 0), 3),
                "pipes": sorted(pc_pipes.get(addr) or set()),
                "ops": (pc_ops.get(addr) or collections.Counter()).most_common(3),
            }
        )
    return hot


def _public_pipes(pipes):
    """去掉内部字段后的 pipes 视图。"""
    hidden = ("merged", "gaps", "events_list")
    out = {}
    for tid, p in pipes.items():
        pub = {}
        for k, v in p.items():
            if k not in hidden:
                pub[k] = v
        out[tid] = pub
    return out


def analyze_core(core, events):
    start = min(e.get("ts", 0) for e in events)
    end = max(e.get("end", 0) for e in events)
    span = end - start
    by_pipe = collections.defaultdict(list)
    for e in events:
        by_pipe[e.get("tid", "?")].append(e)

    pipes = {}
    for tid, evs in sorted(by_pipe.items()):
        pipes[tid] = _pipe_stats(evs, start, end)

    top_gaps = _top_gaps(pipes)
    names = [t for t, p in pipes.items() if p.get("busy_us", 0) > 0]
    overlap, idle_while_busy = _cross_pipe_stats(pipes, names, span)
    buckets = _time_buckets(pipes, start, span)
    pc_hot = _pc_hotspots(events)

    return {
        "core": core,
        "start": start,
        "end": end,
        "span_us": span,
        "pipes": pipes,
        "top_gaps": top_gaps[:12],
        "overlap": overlap,
        "idle_while_busy": idle_while_busy[:20],
        "buckets": buckets,
        "pc_hot": pc_hot,
    }


def _render_trace_header(lines, trace_path, data, cores):
    lines.append("# msopprof Chrome Trace 流水分析\n")
    lines.append(f"- trace: `{trace_path}`")
    lines.append(
        f"- `displayTimeUnit`: `{data.get('displayTimeUnit')}`（ts/dur 按 us 解释）"
    )
    total_events = 0
    for c in cores.values():
        for p in (c.get("pipes") or {}).values():
            total_events += len(p.get("events_list") or [])
    lines.append(f"- 总事件数（ph=X）: {total_events}")
    lines.append(
        "- 口径：busy 为同一 pipe 区间并集；gap 为 core span 内该 pipe 空闲；仿真时间不是上板时间。\n"
    )


def _render_pipe_table(lines, c):
    lines.append(
        f"- span: **{fmt(c.get('span_us', 0))} us**（{fmt(c.get('start', 0))} → {fmt(c.get('end', 0))}）\n"
    )
    lines.append("| pipe | events | busy us | util % | gap us | max gap us |")
    lines.append("|---|---:|---:|---:|---:|---:|")
    pipes = c.get("pipes") or {}
    for tid, p in sorted(pipes.items(), key=lambda kv: -kv[1].get("busy_us", 0)):
        lines.append(
            f"| {tid} | {p.get('events', 0)} | {fmt(p.get('busy_us', 0))} | {p.get('util_pct', 0):.1f} "
            f"| {fmt(p.get('gap_us', 0))} | {fmt(p.get('max_gap_us', 0))} |"
        )
    lines.append("")


def _render_gaps_table(lines, c):
    lines.append("### 最大空闲段（同 pipe 前后指令）\n")
    lines.append("| pipe | start us | end us | gap us | before | after |")
    lines.append("|---|---:|---:|---:|---|---|")
    for g in (c.get("top_gaps") or [])[:8]:
        lines.append(
            f"| {g.get('pipe')} | {fmt(g.get('start', 0))} | {fmt(g.get('end', 0))} | {fmt(g.get('dur', 0))} "
            f"| {g.get('before', '-')} | {g.get('after', '-')} |"
        )
    lines.append("")


def _render_idle_table(lines, c):
    if not c.get("idle_while_busy"):
        return
    lines.append("### 某 pipe 空闲时，谁在忙\n")
    lines.append("| idle pipe | busy pipe | overlap us | % of idle |")
    lines.append("|---|---|---:|---:|")
    for x in (c.get("idle_while_busy") or [])[:12]:
        lines.append(
            f"| {x.get('idle_pipe')} | {x.get('busy_pipe')} "
            f"| {fmt(x.get('time_us', 0))} | {x.get('pct_of_idle', 0):.1f} |"
        )
    lines.append("")


def _render_overlap_table(lines, c):
    if not c.get("overlap"):
        return
    lines.append("### pipe 间重叠\n")
    lines.append("| pipe A | pipe B | overlap us | % of min busy | % of span |")
    lines.append("|---|---|---:|---:|---:|")
    items = sorted(
        (c.get("overlap") or {}).items(), key=lambda kv: -kv[1].get("time_us", 0)
    )[:12]
    for (a, b), x in items:
        lines.append(
            f"| {a} | {b} | {fmt(x.get('time_us', 0))} "
            f"| {x.get('pct_min_busy', 0):.1f} | {x.get('pct_span', 0):.1f} |"
        )
    lines.append("")


def _render_top_opcodes(lines, c):
    lines.append("### Top opcodes\n")
    pipes = c.get("pipes") or {}
    for tid, p in sorted(pipes.items(), key=lambda kv: -kv[1].get("busy_us", 0))[:5]:
        ops = ", ".join(f"`{k}`×{v}" for k, v in (p.get("top_ops_by_count") or [])[:6])
        lines.append(f"- **{tid}**: " + ops)
    lines.append("")


def _render_pc_hot(lines, c):
    lines.append("### PC 热点\n")
    lines.append("| PC | count | dur us | pipes | top ops |")
    lines.append("|---|---:|---:|---|---|")
    for x in (c.get("pc_hot") or [])[:8]:
        ops = ", ".join(f"`{k}`×{v}" for k, v in (x.get("ops") or []))
        pipes = ", ".join(x.get("pipes") or [])
        lines.append(
            f"| {x.get('pc')} | {x.get('count', 0)} | {x.get('dur_us', 0)} | {pipes} | {ops} |"
        )
    lines.append("")


def _render_buckets(lines, c):
    lines.append("### 时间分桶 busy%（20 桶）\n")
    pipes = c.get("pipes") or {}
    top_pipes = [
        t for t, _ in sorted(pipes.items(), key=lambda kv: -kv[1].get("busy_us", 0))[:5]
    ]
    lines.append("| bucket | start us | " + " | ".join(top_pipes) + " |")
    lines.append("|---:|---:|" + "---:|" * len(top_pipes))
    for row in c.get("buckets") or []:
        vals = " | ".join(
            f"{(row.get('pipes') or {}).get(t, 0):.1f}" for t in top_pipes
        )
        lines.append(f"| {row.get('bucket')} | {fmt(row.get('start', 0))} | {vals} |")
    lines.append("")


def render_md(trace_path, data, cores):
    lines = []
    _render_trace_header(lines, trace_path, data, cores)
    for core, c in cores.items():
        lines.append(f"## {core}\n")
        _render_pipe_table(lines, c)
        _render_gaps_table(lines, c)
        _render_idle_table(lines, c)
        _render_overlap_table(lines, c)
        _render_top_opcodes(lines, c)
        _render_pc_hot(lines, c)
        _render_buckets(lines, c)

    lines.append("## 怎么读\n")
    lines.append(
        "1. 先看 `util %`：哪个 pipe 最忙、哪个最闲；busy 高但 gap 也大，说明有阶段性。"
    )
    lines.append(
        "2. 看最大 gap 的 `before/after`：空档前后是什么指令，判断是等数据、等同步还是 scalar 编排。"
    )
    lines.append(
        "3. 看 `idle while busy`：目标 pipe 空闲时，谁在占用时间；这是最直接的“谁堵了谁”。"
    )
    lines.append(
        "4. 看 Top opcodes / PC 热点：把时间归因到具体向量/标量指令；有调试信息时再把 PC 映射到源码行。"
    )
    lines.append(
        "5. 看时间分桶：区分启动、主循环、尾部；如果每个 tile 重复同样的 gap，说明是系统性开销。"
    )
    lines.append(
        "6. 仿真 trace 只用于解释瓶颈；优化收益仍以同协议完整 case 的计时为准。"
    )
    return "\n".join(lines) + "\n"


def main():
    setup_logging()
    ap = argparse.ArgumentParser()
    ap.add_argument("--trace", required=True)
    ap.add_argument("--out-md", required=True)
    ap.add_argument("--out-json", required=True)
    args = ap.parse_args()

    events, data = load_events(args.trace)
    by_core = collections.defaultdict(list)
    for e in events:
        by_core[e.get("pid", "?")].append(e)
    cores = {core: analyze_core(core, evs) for core, evs in sorted(by_core.items())}

    out = {
        "trace": args.trace,
        "displayTimeUnit": data.get("displayTimeUnit"),
        "event_count": len(events),
        "cores": {
            core: {
                "start": c.get("start"),
                "end": c.get("end"),
                "span_us": c.get("span_us"),
                "pipes": _public_pipes(c.get("pipes") or {}),
                "top_gaps": c.get("top_gaps"),
                "overlap": [
                    {"pipe_a": a, "pipe_b": b, **x}
                    for (a, b), x in (c.get("overlap") or {}).items()
                ],
                "idle_while_busy": c.get("idle_while_busy"),
                "buckets": c.get("buckets"),
                "pc_hot": c.get("pc_hot"),
            }
            for core, c in cores.items()
        },
    }
    Path(args.out_json).write_text(json.dumps(out, indent=2, ensure_ascii=False))
    Path(args.out_md).write_text(render_md(args.trace, data, cores))
    DATA_LOGGER.info("wrote %s and %s", args.out_md, args.out_json)


if __name__ == "__main__":
    sys.exit(main())
