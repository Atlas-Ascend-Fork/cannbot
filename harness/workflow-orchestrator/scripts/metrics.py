#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Workflow execution metrics and DAG critical-path bottleneck analysis."""

import argparse
from collections import deque
from dataclasses import dataclass
from datetime import datetime
import json
import logging
import os
import sys

import yaml

import get_task

TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


@dataclass
class ReplayResult:
    """Aggregated per-task traces and workflow-level timing from log replay."""

    traces: dict
    first_ts: object = None
    last_ts: object = None
    init_ts: object = None
    workflow: str = ""
    rollback_count: int = 0
    rollback_advice_seconds: float = 0.0


def parse_timestamp(value):
    """Parse a log timestamp into naive local datetime; return None if invalid."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        return datetime.strptime(text, TIME_FORMAT)
    except ValueError:
        pass
    try:
        iso = text[:-1] + "+00:00" if text.endswith("Z") else text
        dt = datetime.fromisoformat(iso)
        return dt.astimezone().replace(tzinfo=None) if dt.tzinfo else dt
    except ValueError:
        return None


def _elapsed(start, end):
    return max(0.0, (end - start).total_seconds()) if start and end else 0.0


def _r3(val):
    return round(float(val), 3)


def format_duration(seconds):
    """Format a non-negative duration in seconds into a compact human string."""
    secs = max(0.0, float(seconds))
    if secs < 60.0:
        w = round(secs)
        return "%ds" % w if abs(secs - w) < 0.05 else "%.1fs" % secs
    hrs, rem = divmod(int(round(secs)), 3600)
    mins, rem_s = divmod(rem, 60)
    return "%dh%02dm%02ds" % (hrs, mins, rem_s) if hrs else "%dm%02ds" % (mins, rem_s)


def _expand_dag_nodes(nodes, work_dir, node_by_id, stream, prefix_chain):
    """Recursively expand workflow and subgraph nodes into node_by_id and stream."""
    parent, chain = prefix_chain
    prefix = parent + "/" if parent else ""
    for node in nodes:
        tid = prefix + node["id"]
        deps = [prefix + d for d in node["depends_on"]]
        qualified = dict(node, depends_on=deps)
        node_by_id[tid] = qualified
        if node["task_type"] != "subgraph":
            stream.append((qualified, tid, deps))
            continue
        fspec = node["file"]
        fpath = fspec if os.path.isabs(fspec) else os.path.join(work_dir, fspec)
        real = os.path.realpath(fpath)
        if real in chain or not os.path.isfile(fpath):
            continue
        sub_nodes, err = get_task.load_subgraph(fpath)
        if not err and sub_nodes:
            _expand_dag_nodes(
                sub_nodes, work_dir, node_by_id, stream, (tid, chain + (real,))
            )


def load_dag(status, work_dir, task_ids):
    """Build (children, parents, subgraph_ids) read-only across available subgraphs."""
    wf_path = status.get("workflow") if isinstance(status, dict) else None
    if not get_task.is_str(wf_path) or not os.path.isfile(wf_path):
        return {}, {}, set()
    try:
        with open(wf_path, encoding="utf-8") as f:
            config = yaml.safe_load(f)
    except (OSError, yaml.YAMLError):
        return {}, {}, set()
    if get_task.validate_workflow(config):
        return {}, {}, set()
    node_by_id, stream = {}, []
    _expand_dag_nodes(config["nodes"], work_dir, node_by_id, stream, ("", ()))
    all_tasks = {tid: {"status": "pending"} for tid in task_ids}
    children, parents = get_task.build_dependency_graph(stream, node_by_id, all_tasks)
    sub_ids = {t for t, n in node_by_id.items() if n.get("task_type") == "subgraph"}
    return children, parents, sub_ids


def _new_tr():
    keys = ("exec", "ver", "qwait", "await", "retry_oh", "rb_cost", "att", "tot", "prb")
    return {**dict.fromkeys(keys, 0.0), "attempts": 0, "fails": 0}


def _finish_phase(tr, frm, to, ts):
    dur = _elapsed(tr.get("t0"), ts) if tr.get("st") == frm else 0.0
    tr["exec" if frm == "running" else "ver"] += dur
    tr["att"], tr["tot"] = tr["att"] + dur, tr["tot"] + dur
    tr["st"] = tr["t0"] = None
    if to == "executed":
        tr["exec_at"] = ts
    elif to == "fail":
        tr["retry_oh"], tr["att"], tr["fails"] = (
            tr["retry_oh"] + tr["att"],
            0.0,
            tr["fails"] + 1,
        )
    elif to == "pass":
        tr["att"], tr["first_f"] = 0.0, tr.get("first_f") or ts
    elif to == "awaiting_approval":
        tr["aw_at"] = ts


def _apply_update(tr, frm, to, ts):
    if frm == "pending" and to == "running":
        tr["attempts"] += 1
        tr["first_s"] = tr.get("first_s") or ts
        if tr["prb"] > 0.0:
            # prb snapshots total work through the rollback, including earlier runs.
            tr["rb_cost"], tr["prb"] = tr["prb"], 0.0
        tr["st"], tr["t0"], tr["att"] = "running", ts, 0.0
    elif frm == "executed" and to == "verifying":
        tr["qwait"] += _elapsed(tr.get("exec_at"), ts)
        tr["exec_at"], tr["st"], tr["t0"] = None, "verifying", ts
    elif frm in ("running", "verifying"):
        _finish_phase(tr, frm, to, ts)


def _apply_rollback(trs):
    for tr in trs.values():
        tr["prb"], tr["att"] = tr["tot"], 0.0
        tr["st"] = tr["t0"] = tr["exec_at"] = tr["aw_at"] = None


def _apply_advice_event(res, rb_ts, ts):
    if rb_ts is not None and ts is not None:
        res.rollback_advice_seconds += _elapsed(rb_ts, ts)
        return None
    return rb_ts


def _apply_approval_event(tr, decision, ts):
    tr["await"] += _elapsed(tr.get("aw_at"), ts)
    tr["aw_at"] = None
    if decision == "approve":
        tr["att"], tr["first_f"] = 0.0, tr.get("first_f") or ts
    elif decision in ("redo", "fail"):
        tr["retry_oh"], tr["att"] = tr["retry_oh"] + tr["att"], 0.0


def _apply_task_event(trs, ev, ts):
    tid = ev.get("task_id")
    if not isinstance(tid, str) or not tid:
        return
    tr = trs.setdefault(tid, _new_tr())
    kind = ev.get("event")
    if kind == "update":
        _apply_update(tr, ev.get("from"), ev.get("to"), ts)
    elif kind == "approval":
        _apply_approval_event(tr, ev.get("decision"), ts)


def _update_time_bounds(res, ts):
    if ts is None:
        return
    if res.first_ts is None or ts < res.first_ts:
        res.first_ts = ts
    if res.last_ts is None or ts > res.last_ts:
        res.last_ts = ts


def _replay(events, status_tasks):
    res = ReplayResult(traces={tid: _new_tr() for tid in status_tasks})
    rb_ts = None
    for ev in events:
        ts = parse_timestamp(ev.get("timestamp"))
        _update_time_bounds(res, ts)
        kind = ev.get("event")
        if kind == "init":
            res.workflow = ev.get("workflow") or res.workflow
            res.init_ts = res.init_ts or ts
        elif kind == "rollback":
            res.rollback_count += 1
            rb_ts = ts
            _apply_rollback(res.traces)
        elif kind == "advice":
            rb_ts = _apply_advice_event(res, rb_ts, ts)
        else:
            _apply_task_event(res.traces, ev, ts)
    res.init_ts = res.init_ts or res.first_ts
    return res


def _effective_predecessors(tid, parents, sub_ids):
    """Collect nearest non-subgraph upstream tasks for ``tid``."""
    preds, stack, seen = set(), list(parents.get(tid, [])), set()
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        if cur in sub_ids:
            stack.extend(parents.get(cur, []))
        else:
            preds.add(cur)
    return preds


def _finished_times(preds, trs):
    out = []
    for p in preds:
        fin = trs.get(p, {}).get("first_f")
        if fin is not None:
            out.append(fin)
    return out


def _add_initial_waits(trs, parents, sub_ids, init_ts):
    for tid, tr in trs.items():
        if not tr.get("first_s"):
            continue
        preds = _effective_predecessors(tid, parents, sub_ids)
        fin = _finished_times(preds, trs)
        ready = init_ts if not preds else (max(fin) if len(fin) == len(preds) else None)
        tr["qwait"] += _elapsed(ready, tr["first_s"])


def _build_indegree(nodes, children):
    indeg = dict.fromkeys(nodes, 0)
    for kids in children.values():
        for v in nodes.intersection(kids):
            indeg[v] += 1
    return indeg


def _relax_children(u, children, indeg, queue):
    for v in sorted(children.get(u, [])):
        if v not in indeg:
            continue
        indeg[v] -= 1
        if indeg[v] == 0:
            queue.append(v)


def _topological_order(nodes, children):
    indeg = _build_indegree(nodes, children)
    queue = deque(sorted(n for n, d in indeg.items() if d == 0))
    topo = []
    while queue:
        u = queue.popleft()
        topo.append(u)
        _relax_children(u, children, indeg, queue)
    topo.extend(sorted(nodes - set(topo)))
    return topo


def _trace_chain(end, prev, tm, sub_ids):
    chain, cur, seen = [], end, set()
    while cur is not None and cur not in seen:
        seen.add(cur)
        if cur not in sub_ids and cur in tm:
            chain.append(cur)
        cur = prev.get(cur)
    return list(reversed(chain))


def _compute_critical_path(tm, children, parents, sub_ids):
    """Longest-duration DAG chain across normal tasks and expanded subgraphs."""
    if not tm:
        return [], 0.0
    nodes = set(tm) | set(children) | set(parents)
    topo = _topological_order(nodes, children)
    dist, hops, prev = {}, {}, {}
    for u in topo:
        vp = [p for p in parents.get(u, []) if p in dist]
        bp = max(vp, key=lambda p: (dist[p], hops[p], p)) if vp else None
        w = 0.0 if u in sub_ids else tm.get(u, {}).get("duration_seconds", 0.0)
        dist[u] = w + (dist[bp] if bp is not None else 0.0)
        hops[u] = (0 if u in sub_ids else 1) + (hops[bp] if bp is not None else 0)
        prev[u] = bp
    end = max(tm, key=lambda t: (dist.get(t, 0.0), hops.get(t, 0), t))
    return _trace_chain(end, prev, tm, sub_ids), _r3(dist.get(end, 0.0))


def _read_status(st_path):
    if not os.path.isfile(st_path):
        return {}
    with open(st_path, encoding="utf-8") as f:
        loaded = json.load(f)
    return loaded if isinstance(loaded, dict) else {}


def _parse_event_line(raw):
    try:
        ev = json.loads(raw)
    except ValueError:
        return None
    return ev if isinstance(ev, dict) else None


def _read_events(log_path):
    if not os.path.isfile(log_path):
        return []
    with open(log_path, encoding="utf-8") as f:
        raw_lines = f.readlines()
    events = []
    for raw in raw_lines:
        ev = _parse_event_line(raw)
        if ev is not None:
            events.append(ev)
    return events


def _build_task_metrics(trs, st_tasks):
    tm, st_counts = {}, {}
    for tid in sorted(trs):
        tr, entry = trs[tid], st_tasks.get(tid, {})
        st = entry.get("status", "unknown")
        st_counts[st] = st_counts.get(st, 0) + 1
        tm[tid] = {
            "status": st,
            "attempts": tr["attempts"],
            "retries": max(tr["fails"], int(entry.get("retries", 0) or 0)),
            "execute_seconds": _r3(tr["exec"]),
            "verify_seconds": _r3(tr["ver"]),
            "queue_wait_seconds": _r3(tr["qwait"]),
            "approval_wait_seconds": _r3(tr["await"]),
            "duration_seconds": _r3(tr["exec"] + tr["ver"] + tr["await"]),
            "retry_overhead_seconds": _r3(tr["retry_oh"]),
            "rollback_cost_seconds": _r3(tr["rb_cost"]),
            "on_critical_path": False,
        }
    return tm, st_counts


def _build_bottleneck(tm, cp_tasks, cp_dur):
    if not cp_tasks:
        return None
    top = max(cp_tasks, key=lambda t: (tm[t]["duration_seconds"], t))
    e = tm[top]
    ph = {
        "execute": e["execute_seconds"],
        "verify": e["verify_seconds"],
        "approval_wait": e["approval_wait_seconds"],
    }
    dom = max(ph, key=ph.get) if e["duration_seconds"] > 0.0 else "none"
    return {
        "task_id": top,
        "duration_seconds": e["duration_seconds"],
        "share": _r3(e["duration_seconds"] / cp_dur) if cp_dur > 0.0 else 0.0,
        "dominant_phase": dom,
    }


def _build_summary_metrics(tm, st_counts, status, replay):
    vals = list(tm.values())
    wall = _elapsed(replay.first_ts, replay.last_ts)
    sum_keys = (
        "execute_seconds",
        "verify_seconds",
        "queue_wait_seconds",
        "approval_wait_seconds",
        "retry_overhead_seconds",
    )
    sums = {k: _r3(sum(t[k] for t in vals)) for k in sum_keys}
    work_s = _r3(sums["execute_seconds"] + sums["verify_seconds"])
    rb_rework = _r3(sum(t["rollback_cost_seconds"] for t in vals))
    rb_adv = replay.rollback_advice_seconds
    return {
        "total_tasks": len(vals),
        "status_counts": st_counts,
        "wall_clock_seconds": _r3(wall),
        "total_work_seconds": work_s,
        **sums,
        "parallelism_ratio": _r3(work_s / wall) if wall > 0.0 else 0.0,
        "total_retries": sum(t["retries"] for t in vals),
        "rollback_count": max(
            replay.rollback_count, int(status.get("rollbacks_used", 0) or 0)
        ),
        "rollback_advice_seconds": _r3(rb_adv),
        "rollback_rework_seconds": rb_rework,
        "rollback_cost_seconds": _r3(rb_rework + rb_adv),
    }


def collect_metrics(work_dir):
    """Collect execution metrics and DAG critical-path analysis for ``work_dir``."""
    wf_dir = os.path.join(work_dir, ".workflow")
    status = _read_status(os.path.join(wf_dir, "status.json"))
    events = _read_events(os.path.join(wf_dir, "log.jsonl"))
    raw_tasks = status.get("tasks") if isinstance(status.get("tasks"), dict) else {}
    st_tasks = {t: e for t, e in raw_tasks.items() if isinstance(e, dict)}
    replay = _replay(events, st_tasks)
    eff_dir = status.get("work_dir") or os.path.abspath(work_dir)
    children, parents, sub_ids = load_dag(status, eff_dir, list(replay.traces))
    _add_initial_waits(replay.traces, parents, sub_ids, replay.init_ts)
    tm, st_counts = _build_task_metrics(replay.traces, st_tasks)
    cp_tasks, cp_dur = _compute_critical_path(tm, children, parents, sub_ids)
    for tid in cp_tasks:
        tm[tid]["on_critical_path"] = True
    return {
        "workflow": replay.workflow,
        "summary": _build_summary_metrics(tm, st_counts, status, replay),
        "critical_path": {
            "tasks": cp_tasks,
            "duration_seconds": cp_dur,
            "bottleneck": _build_bottleneck(tm, cp_tasks, cp_dur),
        },
        "tasks": tm,
    }


def format_metrics(report):
    """Render a metrics report dict into a concise human-readable summary."""
    s = report["summary"]
    if s["total_tasks"] == 0:
        return "执行指标：暂无任务数据"
    parts = [
        "墙钟 %s" % format_duration(s["wall_clock_seconds"]),
        "总工时 %s" % format_duration(s["total_work_seconds"]),
        "并行度 %.2fx" % s["parallelism_ratio"],
    ]
    if s["queue_wait_seconds"] > 0:
        parts.append("排队 %s" % format_duration(s["queue_wait_seconds"]))
    if s["approval_wait_seconds"] > 0:
        parts.append("审批等待 %s" % format_duration(s["approval_wait_seconds"]))
    if s["total_retries"] > 0:
        oh = format_duration(s["retry_overhead_seconds"])
        parts.append("重试 %d 次（耗时 %s）" % (s["total_retries"], oh))
    if s["rollback_count"] > 0:
        rc = format_duration(s["rollback_cost_seconds"])
        parts.append("回滚 %d 次（耗时 %s）" % (s["rollback_count"], rc))
    lines = ["执行指标：" + "｜".join(parts)]
    cp = report["critical_path"]
    if cp["tasks"]:
        dur = format_duration(cp["duration_seconds"])
        lines.append("关键路径（%s）：%s" % (dur, " → ".join(cp["tasks"])))
    bn = cp.get("bottleneck")
    if bn is not None:
        bdur = format_duration(bn["duration_seconds"])
        lines.append(
            "瓶颈任务：%s（%s，占关键路径 %d%%，主要阶段 %s）"
            % (bn["task_id"], bdur, round(100 * bn["share"]), bn["dominant_phase"])
        )
    return "\n".join(lines)


def _emit_cli(stream, text):
    logger = logging.getLogger("workflow_orchestrator.metrics.cli")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.handlers.clear()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    logger.info("%s", text)


def main(argv=None):
    p = argparse.ArgumentParser(description="Workflow execution metrics")
    p.add_argument("--work-dir", required=True, help="workflow working directory")
    p.add_argument("--json", action="store_true", help="output metrics as JSON")
    args = p.parse_args(argv)
    try:
        report = collect_metrics(args.work_dir)
    except (OSError, json.JSONDecodeError) as e:
        _emit_cli(sys.stderr, "[metrics] 错误: %s" % e)
        return 2
    out = (
        json.dumps(report, ensure_ascii=False, indent=2)
        if args.json
        else format_metrics(report)
    )
    _emit_cli(sys.stdout, out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
