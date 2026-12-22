#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Read-only workflow diagnostics, root-cause attribution, and ledger auditor."""

import argparse
from collections import Counter, deque
import fcntl
from graphlib import TopologicalSorter
import json
import logging
import os
from pathlib import Path
import re
import sys
from urllib.parse import unquote

import yaml

from approve_task import DECISIONS
import get_task
from metrics import _effective_predecessors, _parse_event_line
from orchestrator import load_status
from task_graph import TaskGraph, effective_status

WAIT_AP = "awaiting_approval"
SESSION_RE = re.compile(
    r"^(?P<tid>.+?)\.(?P<phase>execute|verify|advice)"
    r"(?:\.(?P<ts>\d{8}T\d{6})|\.[^.]+)?\.jsonl$"
)
EXIT_RE = re.compile(rb"exit=(-?\d+)\n")


def _trunc(s, n=200):
    s = s.strip()
    return s[: n - 1] + "…" if len(s) > n else s


def _e(out, code, msg, tid=None):
    out.append({"severity": "error", "code": code, "task_id": tid, "message": msg})


def _w(out, code, msg, tid=None):
    out.append({"severity": "warning", "code": code, "task_id": tid, "message": msg})


def inspect_lock(wf_dir, anoms):
    """Probe the existing lock without creating or truncating it."""
    path = wf_dir / "orchestrator.lock"
    res = dict(path=str(path), exists=True, locked=None, pid=None, pid_alive=None)
    try:
        with path.open(encoding="utf-8") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                res["locked"] = True
            else:
                fcntl.flock(f, fcntl.LOCK_UN)
                res["locked"] = False
            raw = f.read().strip()
    except FileNotFoundError:
        return dict(res, exists=False, locked=False, state="absent")
    except (OSError, UnicodeDecodeError) as exc:
        _w(anoms, "unreadable_lock", str(exc))
        return dict(res, locked=None, state="unreadable")
    if raw.isdecimal():
        try:
            pid = int(raw)
            if pid > 0:
                os.kill(pid, 0)
                res.update(pid=pid, pid_alive=True)
        except (ValueError, OverflowError):
            _w(anoms, "invalid_lock_pid", "锁文件 PID 超出范围")
        except OSError as exc:
            res.update(pid=pid, pid_alive=isinstance(exc, PermissionError))
    state = "unlocked_pid_alive" if res["pid_alive"] else "stale"
    return dict(res, state="active" if res["locked"] else state)


def _record_event(raw, events):
    """Update task evidence and return the number of corrupt lines (zero or one)."""
    if not raw.strip():
        return 0
    ev = _parse_event_line(raw)
    if ev is None:
        return 1
    tid, kind = ev.get("task_id"), ev.get("event")
    if not get_task.is_str(tid):
        return 0
    t = events.setdefault(tid, dict(crashes=0, updates=0))
    if kind == "update":
        if ev.get("to") == "verifying":
            t.pop("reason", None)
        elif ev.get("to") == "fail" and ev.get("reply") == "crash":
            t["updates"] += 1
    elif kind == "crash":
        t["crashes"] += 1
    elif kind == "verdict":
        failed = ev.get("verdict") == "fail"
        t["reason"] = ev.get("reason") if failed else None
    return 0


def _read_event_file(path, events, anoms):
    bad = 0
    try:
        with path.open("rb") as lines:
            for raw in lines:
                bad += _record_event(raw, events)
    except FileNotFoundError:
        return 0
    except OSError as exc:
        _w(anoms, "unreadable_log", f"{path.name}: {exc}")
    if bad:
        _w(anoms, "corrupt_log_line", f"{path.name} 含 {bad} 条损坏行")
    return bad


def read_event_ledger(wf_dir, anoms):
    """Count corrupt records while preserving usable events in both logs."""
    corrupt, events = 0, {}
    for name in ("log.jsonl", "events.jsonl"):
        corrupt += _read_event_file(wf_dir / name, events, anoms)
    return corrupt, events


def _session_result(obj, rc, errors):
    for key in ("exit_code", "returncode"):
        if rc is None and get_task.is_int(obj.get(key)):
            rc = obj[key]
    if obj.get("is_error") or obj.get("type") == "error" or "error" in obj:
        for key in ("error", "message", "result", "detail"):
            if get_task.is_str(obj.get(key)):
                errors.append(_trunc(obj[key]))
                break
    return rc


def _read_session(path, rel, phase, ts):
    rc, bad, errors, body = None, 0, deque(maxlen=5), deque(maxlen=5)
    tail = deque(maxlen=5)
    with path.open("rb") as lines:
        for raw in lines:
            if match := EXIT_RE.fullmatch(raw):
                rc = int(match[1])
                tail.extend(
                    _trunc(line.decode("utf-8", "replace"))
                    for line in lines
                    if line.strip()
                )
                break
            if not raw.strip():
                continue
            body.append(_trunc(raw.decode("utf-8", "replace")))
            try:
                obj = json.loads(raw)
            except ValueError:
                bad += 1
                continue
            if isinstance(obj, dict):
                rc = _session_result(obj, rc, errors)
    tail = list(tail or errors or (body if rc or bad else []))
    row = dict(path=".workflow/sessions/" + rel, phase=phase, timestamp=ts or None)
    return dict(row, exit_code=rc, error_tail=tail, malformed_lines=bad)


def scan_sessions(wf_dir, roots, anoms):
    """Read only the latest matching session for each root cause."""
    base, latest = wf_dir / "sessions", {}
    for path in base.rglob("*.jsonl"):
        rel = path.relative_to(base).as_posix()
        m = SESSION_RE.fullmatch(rel)
        if not m or (tid := m["tid"]) not in roots:
            continue
        try:
            row = (m["ts"] or "", path.stat().st_mtime_ns, rel, m["phase"])
            latest[tid] = max(row, latest.get(tid, ()))
        except OSError as exc:
            _w(anoms, "unreadable_session", f"{rel}: {exc}", tid)
    for tid, (ts, _, rel, phase) in latest.items():
        try:
            session = _read_session(base / rel, rel, phase, ts)
            roots[tid]["session"] = session
            if bad := session["malformed_lines"]:
                _w(anoms, "corrupt_session_line", f"{rel} 含 {bad} 条损坏行", tid)
        except (OSError, ValueError) as exc:
            _w(anoms, "unreadable_session", f"{rel}: {exc}", tid)


def inspect_approvals(wf_dir, tasks, anoms):
    """Audit .workflow/approvals/ (.bad, corrupt .json) and awaiting_approval gates."""
    pending = {t for t, e in tasks.items() if e["status"] == WAIT_AP}
    bads, queued = [], set()
    for path in sorted((wf_dir / "approvals").glob("*")):
        if not path.is_file():
            continue
        rel = ".workflow/approvals/" + path.name
        if path.suffix == ".bad":
            bads.append((unquote(path.stem.removesuffix(".json")), rel))
            continue
        if path.suffix == ".json":
            tid = unquote(path.stem)
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                _e(anoms, "corrupt_approval_file", f"{rel}: {exc}", tid)
                continue
            dec = data.get("decision") if isinstance(data, dict) else None
            redo_ok = dec != "redo" or get_task.is_str(data.get("comment"))
            if tid in pending and dec in DECISIONS and redo_ok:
                queued.add(tid)
            else:
                _w(anoms, "invalid_approval_file", f"无效审批: {rel}", tid)
    for tid, rel in bads:
        report = _e if tid in pending and tid not in queued else _w
        report(anoms, "bad_approval_file", f"损坏审批: {rel}", tid)
    for tid in sorted(pending - queued):
        _w(anoms, "pending_approval", f"{tid} 等待人工审批", tid)
    files = [r for _, r in bads]
    return dict(pending=sorted(pending), queued=sorted(queued), bad_files=files)


def _root(tid, status, kind, detail):
    row = dict(task_id=tid, status=status, kind=kind, detail=detail, session=None)
    row.update(retries=0, max_retries=None, on_exhaust=None, exhausted=False)
    row["downstream_count"] = 0
    return row


class _DiagnosticGraph(TaskGraph):
    """Inspect even unready subgraphs without changing dispatch state."""

    def load_children(self, tid):
        fp = os.path.join(self.work_dir, self.node_by_id[tid]["file"])
        real, chain = os.path.realpath(fp), self.file_chains[tid]
        if real in chain:
            return "subgraph_cycle", f"子图循环引用: {fp}"
        if not os.path.isfile(fp):
            return "missing_subgraph_file", f"缺失: {fp}"
        try:
            children, err = self.loader(fp)
        except (OSError, UnicodeDecodeError) as exc:
            err = str(exc)
        if err:
            return "invalid_subgraph_yaml", f"{fp}: {err}"
        self.members[tid] = self._add_nodes(children, tid, chain + (real,))
        return None, None


def load_yaml_snapshot(path, wd, tasks, known, anoms, roots):
    """Audit available definitions, requiring files only at dispatch time."""
    try:
        if not get_task.is_str(path) or not os.path.isfile(path):
            _e(anoms, "missing_workflow_yaml", f"YAML 缺失: {path}")
            return {}, None
        cfg = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        err = get_task.validate_workflow(cfg)
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        err = str(exc)
    if err:
        _e(anoms, "invalid_workflow_yaml", err)
        return {}, None

    # TaskGraph registers missing children in its own copy, never in the ledger.
    graph = _DiagnosticGraph(
        wd, cfg["nodes"], tasks.copy(), get_task.load_subgraph, known
    )
    nodes = graph.node_by_id

    def expand(ids, ready):
        deps = {t: nodes[t]["depends_on"] for t in ids}
        for tid in TopologicalSorter(deps).static_order():
            if tid not in graph.members:
                continue
            needed = ready and all(graph.effective(d) == "pass" for d in deps[tid])
            if needed and effective_status(tid, tasks, graph.known_members) == "pass":
                graph.completed.add(tid)
                needed = False
            code, err = graph.load_children(tid)
            if not code:
                expand(graph.members[tid], needed)
                continue
            if needed:
                _e(anoms, code, err, tid)
                roots[tid] = _root(tid, "subgraph_error", code, err)

    expand(graph.roots, True)
    return cfg, graph


def audit_drift(raw, tasks, graph, parents, anoms):
    """Compare original ledger entries with the available YAML definitions."""
    nodes, members = graph.node_by_id, graph.members
    registered = {t.rpartition("/")[0] for t in raw}
    for tid in sorted(members.keys() & raw.keys()):
        _e(anoms, "yaml_drift_task_type", f"普通任务 {tid} 变为子图", tid)
    for tid in sorted(nodes.keys() - members.keys() - raw.keys()):
        parent = tid.rpartition("/")[0]
        if not parent or parent in registered or graph.known_members.get(parent):
            _e(anoms, "yaml_drift_missing_task", f"YAML 任务 {tid} 缺失", tid)
    for tid in sorted(raw.keys() - nodes.keys()):
        if not any(tid.startswith(s + "/") and not kids for s, kids in members.items()):
            _e(anoms, "yaml_drift_unknown_task", f"未知任务 {tid}", tid)
    _audit_dependencies(tasks, graph, parents, anoms)


def _audit_dependencies(tasks, graph, parents, anoms):
    nodes, members = graph.node_by_id, graph.members
    for tid, entry in tasks.items():
        if tid not in nodes or tid in members or entry["status"] in ("pending", "fail"):
            continue
        ts = entry.get("pass_seq")
        for dep in parents.get(tid, ()):
            if (state := graph.effective(dep)) != "pass":
                _w(anoms, "yaml_drift_dependency_violation", f"依赖 {dep}={state}", tid)
        if entry["status"] != "pass" or not get_task.is_int(ts):
            continue
        for dep in sorted(_effective_predecessors(tid, parents, members)):
            ds = tasks.get(dep, {}).get("pass_seq")
            if get_task.is_int(ds) and ds > ts:
                _w(anoms, "yaml_drift_dependency_violation", f"早于 {dep}", tid)


def _collect_task_roots(tasks, nodes, lock, used, cfg, anoms, roots):
    for tid, entry in tasks.items():
        st, retries = entry["status"], entry.get("retries", 0)
        if st == "fail":
            row = _root(tid, st, "failed", f"retries={retries}")
        elif st in get_task.IN_FLIGHT and lock["locked"] is False:
            msg = f"无活锁孤儿瞬态 {tid}({st})"
            _e(anoms, "orphan_transient", msg, tid)
            row = _root(tid, st, "orphan_transient", msg)
        else:
            continue
        roots[tid] = row
        row["retries"] = retries
        node = nodes.get(tid, {})
        if node.get("task_type") != "normal":
            continue
        limit, policy = node["max_retries"], node["on_exhaust"]
        row.update(max_retries=limit, on_exhaust=policy)
        if st == "fail" and retries is not None:
            row["detail"] += f"/{limit} on_exhaust={policy}"
            row["exhausted"] = entry["exhausted"] = retries > limit
            kind = f"exhausted_{policy}" if retries > limit else "failed_retryable"
            if kind == "exhausted_rollback" and used >= cfg.get("max_rollbacks", 1):
                kind = "rollback_budget_exhausted"
            row["kind"] = kind


def _blocking_paths(tid, unmet, roots, gates):
    queue, seen, paths = deque([(tid, [tid])]), {tid}, {}
    while queue:
        cur, path = queue.popleft()
        for p in unmet.get(cur, ()):
            if p in seen:
                continue
            seen.add(p)
            if p in roots or p in gates:
                paths[p] = [p] + path
            else:
                queue.append((p, [p] + path))
    return paths


def _analyze_dag(status, tasks, graph, cfg, lock, anoms, roots):
    nodes = graph.node_by_id if graph else {}
    gates = {t for t, e in tasks.items() if e["status"] == WAIT_AP}
    used = status.get("rollbacks_used", 0)
    _collect_task_roots(tasks, nodes, lock, used, cfg, anoms, roots)
    if not graph:
        return []
    stream = graph.stream()
    _, parents = get_task.build_dependency_graph(stream, nodes, tasks)
    audit_drift(status["tasks"], tasks, graph, parents, anoms)
    if not roots and not gates:
        return []
    skipped = get_task.compute_skipped_tasks(
        stream, tasks, nodes, graph.members, graph.completed
    )
    unmet = {
        t: sorted(p for p in deps if graph.effective(p, skipped) != "pass")
        for t, deps in parents.items()
    }
    return _blocked_tasks(tasks, unmet, roots, gates, skipped)


def _blocked_tasks(tasks, unmet, roots, gates, skipped):
    blocked = []
    for tid, entry in tasks.items():
        if entry["status"] != "pending" or tid in roots or not unmet.get(tid):
            continue
        paths = _blocking_paths(tid, unmet, roots, gates)
        if not paths:
            continue
        cause = next((p for p in paths if p in roots), next(iter(paths)))
        reason = WAIT_AP
        if cause in roots:
            reason = "upstream_skipped" if tid in skipped else "upstream_failed"
            if tid not in skipped and roots[cause]["kind"] == "orphan_transient":
                reason = "upstream_orphan_transient"
            for p in roots.keys() & paths.keys():
                roots[p]["downstream_count"] += 1
        row = dict(task_id=tid, reason=reason, skipped=tid in skipped, root_cause=cause)
        row.update(chain=paths[cause], root_causes=sorted(paths), unmet_deps=unmet[tid])
        blocked.append(row)
    return blocked


def _build_recs(anoms, rcs):
    codes = {a["code"] for a in anoms}
    rules = (
        ({"missing_status", "corrupt_status"}, "检查 status.json 或换新目录重跑。"),
        ({"orphan_transient"}, "孤儿瞬态：查 session 后重跑 orchestrator.py 重置。"),
        ({"bad_approval_file", "corrupt_approval_file"}, "清理损坏审批文件并重提。"),
        ({"pending_approval"}, "存在待审批任务，请用 approve_task.py 提交决定。"),
    )
    recs = [msg for ks, msg in rules if codes & ks]
    dpfx = ("yaml_drift_", "invalid_task", "workflow_path")
    if any(c.startswith(dpfx) for c in codes):
        recs.append("YAML 与 status.json 漂移或非法，请核对 YAML 或重跑。")
    ex_k = ("exhausted_exit", "exhausted_continue", "rollback_budget_exhausted")
    if ex := [r["task_id"] for r in rcs if r["kind"] in ex_k]:
        recs.append(f"排查根因失败（{', '.join(ex)}）的裁决与 session，修复后重跑。")
    return recs


def _read_status(wd, anoms):
    try:
        status = load_status(wd)
        if isinstance(status, dict) and isinstance(status.get("tasks"), dict):
            return status
        _e(anoms, "corrupt_status", "status.json 缺少 tasks 映射")
    except FileNotFoundError as exc:
        _e(anoms, "missing_status", str(exc))
    except (OSError, ValueError) as exc:
        _e(anoms, "corrupt_status", f"status.json 解析失败: {exc}")
    return None


def _validate_ledger(status, anoms, roots):
    prompt = status.get("user_prompt")
    if not get_task.is_str(prompt) or not os.path.isfile(prompt):
        _e(anoms, "missing_user_prompt", f"user_prompt 文件缺失: {prompt}")
    advice = status.get("advice_pending")
    if isinstance(advice, dict) and advice.get("error"):
        msg = f"advice 生成失败: {advice['error']}"
        _e(anoms, "advice_failed", msg, advice.get("task_id"))
    known = status.get("subgraph_members")
    if known is not None and (
        not isinstance(known, dict)
        or any(
            not isinstance(kids, list)
            or any(not isinstance(k, str) or k.rpartition("/")[0] != p for k in kids)
            for p, kids in known.items()
        )
    ):
        msg = "subgraph_members 必须映射到直接子节点列表"
        _e(anoms, "invalid_subgraph_members", msg)
        status["subgraph_members"] = {}
    rb = status.get("rollbacks_used", 0)
    if not get_task.is_int(rb) or rb < 0:
        _e(anoms, "invalid_rollbacks_used", f"rollbacks_used 非法: {rb!r}")
        status["rollbacks_used"] = 0
    return _validate_tasks(status["tasks"], anoms, roots)


def _validate_tasks(raw, anoms, roots):
    tasks = {}
    for tid, entry in sorted(raw.items()):
        st = entry.get("status") if isinstance(entry, dict) else None
        if st not in get_task.STATUSES:
            msg = f"状态非法: {st!r}"
            _e(anoms, "invalid_task_status", msg, tid)
            roots[tid] = _root(tid, str(st), "invalid_status", msg)
            continue
        tasks[tid] = entry.copy()
        retries = entry.get("retries", 0)
        if not get_task.is_int(retries) or retries < 0:
            _e(anoms, "invalid_retries", f"retries 非法: {retries!r}", tid)
            tasks[tid].update(retries=None, exhausted=False)
    return tasks


def _compare_dependencies(original, current, anoms):
    for tid in sorted(original.keys() & current.keys()):
        od = original[tid]["depends_on"]
        nd = current[tid]["depends_on"]
        if sorted(od) != sorted(nd):
            _w(anoms, "yaml_drift_dependency_change", f"{od} -> {nd}", tid)


def _load_workflow(status, wd, wf_name, tasks, anoms, roots):
    base = status.get("work_dir")
    if not get_task.is_str(base) or not os.path.isdir(base):
        base = wd
    rec, known = status.get("workflow"), status.get("subgraph_members")
    path = wf_name or rec
    cfg, graph = load_yaml_snapshot(path, base, tasks, known, anoms, roots)
    original = os.path.realpath(rec) if wf_name and get_task.is_str(rec) else None
    if wf_name and os.path.realpath(wf_name) != original:
        _w(anoms, "workflow_path_mismatch", f"--yaml 不一致: {wf_name}")
        _, orig = load_yaml_snapshot(rec, base, tasks, known, anoms, {})
        if orig and graph:
            _compare_dependencies(orig.node_by_id, graph.node_by_id, anoms)
    wf_name = cfg.get("workflow", path)
    return wf_name, cfg, graph


def diagnose(work_dir, yaml_path=None):
    """Run full read-only diagnostics on work_dir and return a structured report."""
    wd, anoms = os.path.abspath(work_dir), []
    wf_dir = Path(wd) / ".workflow"
    status = _read_status(wd, anoms)
    lock = inspect_lock(wf_dir, anoms)
    corrupt, events = read_event_ledger(wf_dir, anoms)
    roots, blocked, tasks, total = {}, [], {}, 0
    wf_name = os.path.abspath(yaml_path) if yaml_path else None
    if status is not None:
        tasks = _validate_ledger(status, anoms, roots)
        total = len(status["tasks"])
        wf_name, cfg, graph = _load_workflow(status, wd, wf_name, tasks, anoms, roots)
        blocked = _analyze_dag(status, tasks, graph, cfg, lock, anoms, roots)
    if roots:
        scan_sessions(wf_dir, roots, anoms)
        for tid, row in roots.items():
            ev = events.get(tid, {})
            row["crash_count"] = max(ev.get("crashes", 0), ev.get("updates", 0))
            reason = get_task.read_verdict_failure_reason(wd, tid) or ev.get("reason")
            row["verdict_reason"] = _trunc(reason) if get_task.is_str(reason) else None
    approvals = inspect_approvals(wf_dir, tasks, anoms)
    counts = Counter(e["status"] for e in tasks.values())
    if total > len(tasks):
        counts["invalid"] = total - len(tasks)
    errors = sum(a["severity"] == "error" for a in anoms)
    warnings = len(anoms) - errors
    health = "running" if lock["locked"] else "healthy"
    health = "unhealthy" if roots or errors else ("degraded" if warnings else health)
    summary = dict(total_tasks=total, status_counts=counts, errors=errors)
    summary.update(warnings=warnings, corrupt_log_lines=corrupt, approvals=approvals)
    rep = dict(work_dir=wd, workflow=wf_name, health=health, summary=summary, lock=lock)
    rep.update(root_causes=list(roots.values()), blocked_tasks=blocked, anomalies=anoms)
    return dict(rep, recommendations=_build_recs(anoms, roots.values()))


def _report_header(rep):
    s, lk = rep["summary"], rep["lock"]
    cnt = ", ".join(f"{k}={v}" for k, v in sorted(s["status_counts"].items())) or "none"
    pid_s = f" pid={lk['pid']} alive={lk['pid_alive']}" if lk["pid"] else ""
    return [
        f"=== Workflow Diagnostics [{rep['health'].upper()}] ===",
        f"WorkDir: {rep['work_dir']} | Workflow: {rep['workflow'] or '<unknown>'}",
        f"Lock: state={lk['state']} locked={lk['locked']}{pid_s}",
        f"Tasks ({s['total_tasks']}): {cnt} | errors={s['errors']} warnings={s['warnings']}",
    ]


def format_report(rep):
    """Format a diagnostic report dict into a concise human-readable text report."""
    lines = _report_header(rep)
    if rep["root_causes"]:
        lines.append("\nRoot Causes:")
        for rc in rep["root_causes"]:
            info = f"{rc['detail']}, downstream={rc['downstream_count']}, crashes={rc['crash_count']}"
            lines.append(f"- {rc['task_id']} [{rc['status']}/{rc['kind']}] ({info})")
            if rc["verdict_reason"]:
                lines.append(f"    verdict: {rc['verdict_reason']}")
            if s0 := rc["session"]:
                sp = f"{s0['path']} (phase={s0['phase']} exit={s0['exit_code']} malformed={s0['malformed_lines']})"
                lines.append(f"    session: {sp}")
                lines.extend(f"      | {t}" for t in s0["error_tail"])
    if rep["blocked_tasks"]:
        lines.append("\nDownstream Blocked Tasks:")
        for b in rep["blocked_tasks"]:
            t0, rc0 = (" [skipped]" if b["skipped"] else ""), b["root_cause"] or "?"
            ch = " -> ".join(b["chain"])
            lines.append(f"- {b['task_id']}{t0} ({b['reason']}) <- {rc0} | {ch}")
    if rep["anomalies"]:
        lines.append("\nAnomalies:")
        for a in rep["anomalies"]:
            tag = "ERROR" if a["severity"] == "error" else "WARN"
            lines.append(f"- [{tag}] {a['code']}: {a['message']}")
    if rep["recommendations"]:
        lines.append("\nRecommendations:")
        lines.extend(f"- {r}" for r in rep["recommendations"])
    return "\n".join(lines)


def _emit(msg):
    logger = logging.getLogger("diagnose.cli")
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.handlers[:] = [handler]
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.info("%s", msg)


def main(argv=None):
    p = argparse.ArgumentParser(description="Read-only workflow diagnostics auditor")
    p.add_argument("--work-dir", required=True)
    p.add_argument("--yaml", default=None)
    p.add_argument("--json", action="store_true")
    p.add_argument("--strict", action="store_true")
    args = p.parse_args(argv)
    rep = diagnose(args.work_dir, yaml_path=args.yaml)
    if args.json:
        _emit(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        _emit(format_report(rep))
    health = rep["health"]
    return int(health == "unhealthy" or (args.strict and health == "degraded"))


if __name__ == "__main__":
    sys.exit(main())
