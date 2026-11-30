#!/usr/bin/python3
# -*- coding:utf-8 -*-
# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Parse Kirin camodel logs and summarize pipeline behaviour.

The Kirin simulator writes cycle-stamped dump files under CAMODEL_LOG_PATH:

  core0.veccore0.instr_log.dump      vector pipe events (RVECLD/RVECEX/RVECST/RVECSU/PUSHQ)
  core0.veccore0.instr_popped_log.dump  queue-popped view (used as fallback)
  core0.cubecore0.instr_log.dump     cube-side pipes (SCALAR/MTE1/MTE2/MTE3/FIXP/...)
  core0.cubecore0.instr_popped_log.dump  queue-popped view (used as fallback)
  core0.cubecore0.ccu_log.dump       scalar decode / issue / execute / hazard + VF summary
  core0.cubecore0.dcache_log.dump    D-cache HIT/MISS, MSHR, BIU requests
  core0.cubecore0.ifu.icache.log     I-cache fetch events

vector.busy_cycles is the union of RVECEX/RVECLD/RVECST/RVECSU cycles only.
PUSHQ is kept as a separate stage and is not included in vector.busy_cycles.

Instr-log lines appear in two layouts; both are accepted:

  [info] [00001847] (PC: 0x0) MTE2
  [info] [00001847] (PC: 0x0) MTE2 : (Binary: 0x0) (ID: 7) COPY_GM_TO_L1

Usage:
  python3 operators/tools/camodel_pipeline.py --log-root operators/logs/v5/baseline \
      --out operators/logs/analysis/v5
  python3 operators/tools/camodel_pipeline.py --log-root operators/logs/v5/baseline \
      --compare operators/logs/v6/baseline --out operators/logs/analysis/v5-v6
"""

import argparse
import json
import logging
import os
import re
import sys
from collections import Counter, defaultdict

INSTR_LINE_RE = re.compile(
    r"^\[info\] \[(\d+)\] \(PC: (0x[0-9a-fA-F]+)\)\s+([A-Za-z0-9_]+)\s*"
    r"(?::\s*\(Binary: (0x[0-9a-fA-F]+)\)\s*\(ID:\s*(\d+)\)\s*(\S+))?"
)
CYCLE_BODY_RE = re.compile(r"^\[info\]\s+(\d+):\s*(.*)$")
CYCLE_BODY_AT_RE = re.compile(r"^\[info\]\s+@?(\d+):\s*(.*)$")
INSTR_RE = re.compile(r"instr\.name=([A-Za-z0-9_]+)")
PC_RE = re.compile(r"instr\.pc=(0x[0-9a-fA-F]+)")
VF_RE = re.compile(
    r"VF\.addr\s*:(0x[0-9a-fA-F]+),\s*VF\.vpc\s*:(0x[0-9a-fA-F]+),\s*"
    r"instr\.id:(\d+),\s*of issued:(\d+),\s*of finished:(\d+),\s*"
    r"average time\(cycles\):(\d+)"
)
TASK_TICK_RE = re.compile(r"tick:\s*(\d+),\s*kernal:")
VEC_BUSY_STAGES = ("RVECEX", "RVECLD", "RVECST", "RVECSU")

LOGGER = logging.getLogger(__name__)
# 数据输出专用 logger：流水分析摘要行走 stdout，诊断走 stderr（G.LOG.02）。
DATA_LOGGER = logging.getLogger(__name__ + ".data")
DATA_LOGGER.addHandler(logging.StreamHandler(sys.stdout))
DATA_LOGGER.handlers[0].setFormatter(logging.Formatter("%(message)s"))
DATA_LOGGER.propagate = False
DATA_LOGGER.setLevel(logging.INFO)


def _top(counter, n):
    return [{"key": k, "count": v} for k, v in counter.most_common(n)]


def _dump_parts(path):
    """Return all parts of a dump file, handling simulator split logs.

    Simulator splits large dumps into: base.1.dump, base.2.dump, ..., base.dump
    (base.dump without number is the last/remainder part).
    """
    parts = []
    base = path
    # Numbered parts: .1.dump, .2.dump, ...
    for i in range(1, 100):
        p = "%s.%d.dump" % (base.rsplit(".dump", 1)[0], i)
        if os.path.isfile(p):
            parts.append(p)
        else:
            break
    # Also handle split .log files: .1.log, .2.log, ...
    if not parts and base.endswith(".log"):
        for i in range(1, 100):
            p = "%s.%d.log" % (base.rsplit(".log", 1)[0], i)
            if os.path.isfile(p):
                parts.append(p)
            else:
                break
    # Main file (last part)
    if os.path.isfile(base):
        parts.append(base)
    return parts if parts else ([base] if os.path.isfile(base) else [])


def _iter_dump_lines(path):
    """Iterate lines from all parts of a dump file."""
    for part in _dump_parts(path):
        with open(part, "r", errors="replace") as f:
            for line in f:
                yield line


def _iter_valid_dump(path):
    """dump 分片行迭代器；文件缺失时返回空迭代（各 parse 由 events==0 兜底返回 None）。"""
    if not _dump_parts(path):
        return iter(())
    return _iter_dump_lines(path)


def _vector_summary(
    events, first, last, all_cycles, stage_cycles, stages, opcodes, pcs, pc_stage
):
    """根据扫描计数器组装 vector 指标 dict。"""
    sorted_cycles = sorted(all_cycles)
    gaps = [b - a for a, b in zip(sorted_cycles, sorted_cycles[1:]) if b > a]
    gaps_sorted = sorted(gaps, reverse=True)
    span = (last - first + 1) if first is not None else 0
    vec_busy_cycles = set()
    for stage in VEC_BUSY_STAGES:
        vec_busy_cycles |= stage_cycles.get(stage, set())
    return {
        "events": events,
        "first_cycle": first,
        "last_cycle": last,
        "span_cycles": span,
        "busy_cycles": len(vec_busy_cycles),
        "busy_ratio": round(len(vec_busy_cycles) / span, 6) if span else 0.0,
        "all_stage_busy_cycles": len(all_cycles),
        "stages": dict(stages.most_common()),
        "stage_busy_cycles": {k: len(v) for k, v in stage_cycles.items()},
        "pipes": {
            k: {
                "events": stages.get(k, 0),
                "busy_cycles": len(v),
                "first_cycle": min(v),
                "last_cycle": max(v),
            }
            for k, v in stage_cycles.items()
        },
        "top_opcodes": _top(opcodes, 15),
        "top_pcs": [
            {
                "pc": pc,
                "events": n,
                "stages": dict((pc_stage.get(pc) or Counter()).most_common()),
            }
            for pc, n in pcs.most_common(15)
        ],
        "max_gap_cycles": gaps_sorted[0] if gaps_sorted else 0,
        "gap_count": len(gaps),
        "gap_cycles_total": sum(gaps),
    }


def parse_vector(path):
    stages = Counter()
    opcodes = Counter()
    pcs = Counter()
    pc_stage = defaultdict(Counter)
    stage_cycles = defaultdict(set)
    all_cycles = set()
    first = last = None
    events = 0
    for line in _iter_valid_dump(path):
        if "(PC: " not in line:
            continue
        m = INSTR_LINE_RE.match(line)
        if not m:
            continue
        cycle = int(m.group(1))
        pc = m.group(2)
        stage = m.group(3)
        opcode = m.group(6) or stage
        events += 1
        stages[stage] += 1
        opcodes[opcode] += 1
        pcs[pc] += 1
        pc_stage[pc][stage] += 1
        stage_cycles[stage].add(cycle)
        all_cycles.add(cycle)
        if first is None or cycle < first:
            first = cycle
        if last is None or cycle > last:
            last = cycle
    if events == 0:
        return None
    return _vector_summary(
        events, first, last, all_cycles, stage_cycles, stages, opcodes, pcs, pc_stage
    )


def _pipe_summary(events, first, last, pipe_events, pipe_cycles):
    """pipe 事件汇总 dict。"""
    all_cycles = set()
    for cycles in pipe_cycles.values():
        all_cycles |= cycles
    span = (last - first + 1) if first is not None and last is not None else 0
    return {
        "events": events,
        "first_cycle": first,
        "last_cycle": last,
        "span_cycles": span,
        "busy_cycles": len(all_cycles),
        "pipes": {
            k: {
                "events": pipe_events.get(k, 0),
                "busy_cycles": len(v),
                "first_cycle": min(v),
                "last_cycle": max(v),
            }
            for k, v in pipe_cycles.items()
        },
    }


def parse_pipe_events(path):
    """Summarize one core instr_log into per-pipe busy-cycle unions.

    Applies to cube-side dumps (SCALAR/MTE1/MTE2/MTE3/FIXP/...) and works for
    both short and long line layouts. busy_cycles is the union of the cycles at
    which the pipe appears, matching vector.stage_busy_cycles semantics.
    """
    pipe_events = Counter()
    pipe_cycles = defaultdict(set)
    first = last = None
    events = 0
    for line in _iter_valid_dump(path):
        if "(PC: " not in line:
            continue
        m = INSTR_LINE_RE.match(line)
        if not m:
            continue
        cycle = int(m.group(1))
        pipe = m.group(3)
        events += 1
        pipe_events[pipe] += 1
        pipe_cycles[pipe].add(cycle)
        if first is None or cycle < first:
            first = cycle
        if last is None or cycle > last:
            last = cycle
    if events == 0:
        return None
    return _pipe_summary(events, first, last, pipe_events, pipe_cycles)


class _ScalarStats:
    """ccu 日志单遍扫描计数器，避免超长函数与长参数列表。

    方法按"生命周期 → 公有 → 私有"统一排列（G.CLS.06）。
    """

    def __init__(self):
        self.decode = 0
        self.d1 = 0
        self.issue = 0
        self.execute = 0
        self.hazard_pass = 0
        self.hazard_failed = 0
        self.push = 0
        self.vec_que_full = 0
        self.issque_full = 0
        self.issque_full_by_name = Counter()
        self.opcodes = Counter()
        self.pcs = Counter()
        self.issue_cycles = set()
        self.execute_cycles = set()
        self.first = None
        self.last = None
        self.vf = []

    def observe(self, cycle, body):
        """处理一行 ccu 日志。"""
        if self.first is None or cycle < self.first:
            self.first = cycle
        if self.last is None or cycle > self.last:
            self.last = cycle
        if body.startswith("ccu decode"):
            self.decode += 1
        elif body.startswith("[D1 Stage]"):
            self.d1 += 1
        elif body.startswith("[ISSUE INSTR]"):
            self._observe_issue(body, cycle)
        elif body.startswith("[EXECUTE INSTR]"):
            if "instr.name=" in body:
                self.execute += 1
                self.execute_cycles.add(cycle)
        elif "push_scalar_instr" in body:
            self.push += 1
        elif "vec_que_ full" in body:
            self.vec_que_full += 1
        elif "issque full ccu push instr to que failed" in body:
            self._observe_issque_full(body)
        vm = VF_RE.search(body)
        if vm:
            self.vf.append(
                {
                    "vf_addr": vm.group(1),
                    "vf_pc": vm.group(2),
                    "instr_id": int(vm.group(3)),
                    "issued": int(vm.group(4)),
                    "finished": int(vm.group(5)),
                    "avg_cycles": int(vm.group(6)),
                }
            )

    def summary(self):
        span = (self.last - self.first + 1) if self.first is not None else 0
        blocked = self.hazard_failed + self.issque_full
        return {
            "first_cycle": self.first,
            "last_cycle": self.last,
            "span_cycles": span,
            "decode": self.decode,
            "d1_stage": self.d1,
            "issue": self.issue,
            "execute": self.execute,
            "hazard_pass": self.hazard_pass,
            "hazard_failed": self.hazard_failed,
            "hazard_failed_per_issue": round(self.hazard_failed / self.issue, 4)
            if self.issue
            else 0.0,
            "vec_que_full": self.vec_que_full,
            "issque_full": self.issque_full,
            "issque_full_by_name": dict(self.issque_full_by_name.most_common()),
            "blocked_issue_events": blocked,
            "blocked_per_issue": round(blocked / self.issue, 4) if self.issue else 0.0,
            "push": self.push,
            "issue_cycles": len(self.issue_cycles),
            "execute_cycles": len(self.execute_cycles),
            "issue_rate_per_cycle": round(self.issue / span, 4) if span else 0.0,
            "top_opcodes": _top(self.opcodes, 15),
            "top_pcs": _top(self.pcs, 15),
            "vf_summary": sorted(
                self.vf,
                key=lambda x: x.get("issued", 0) * x.get("avg_cycles", 0),
                reverse=True,
            )[:15],
        }

    def _observe_issue(self, body, cycle):
        if "instr.name=" in body:
            self.issue += 1
            self.issue_cycles.add(cycle)
            im = INSTR_RE.search(body)
            if im:
                self.opcodes[im.group(1)] += 1
            pm = PC_RE.search(body)
            if pm:
                self.pcs[pm.group(1)] += 1
        elif "hazard pass" in body:
            self.hazard_pass += 1
        elif "hazard failed" in body:
            self.hazard_failed += 1

    def _observe_issque_full(self, body):
        self.issque_full += 1
        im = re.search(r"instr name:([A-Za-z0-9_]+)", body)
        if im:
            self.issque_full_by_name[im.group(1)] += 1


def parse_scalar(path):
    st = _ScalarStats()
    for line in _iter_valid_dump(path):
        m = CYCLE_BODY_RE.match(line)
        if not m:
            continue
        st.observe(int(m.group(1)), m.group(2))
    if st.decode == 0 and st.issue == 0 and st.execute == 0:
        return None
    return st.summary()


def _iter_cache_lines(path):
    """迭代 cache 类 dump：命中行产出 (cycle, body)，tick 行产出 (None, tick)。"""
    for line in _iter_valid_dump(path):
        m = CYCLE_BODY_AT_RE.match(line)
        if m:
            yield int(m.group(1)), m.group(2)
            continue
        tm = TASK_TICK_RE.search(line)
        if tm:
            yield None, tm.group(1)


def _scan_cache(path):
    """扫描 cache 类 dump，返回 (first, last, bodies)。"""
    first = last = None
    bodies = []
    for cycle, body in _iter_cache_lines(path):
        if cycle is None:
            last = int(body)
            continue
        if first is None or cycle < first:
            first = cycle
        if last is None or cycle > last:
            last = cycle
        bodies.append(body)
    return first, last, bodies


def parse_dcache(path):
    hit = miss = mshr = rd = wr = dcci = 0
    for body in _scan_cache(path)[2]:
        if "lookup_tag is HIT" in body:
            hit += 1
        elif "lookup_tag is MISS" in body:
            miss += 1
        elif "push req to mshr" in body:
            mshr += 1
        elif "send_rd_biu_req" in body:
            rd += 1
        elif "send_wr_biu_req" in body:
            wr += 1
        elif "dcci_all_invalid" in body:
            dcci += 1
    if hit + miss == 0:
        return None
    return {
        "hit": hit,
        "miss": miss,
        "miss_ratio": round(miss / (hit + miss), 6),
        "mshr": mshr,
        "rd_biu": rd,
        "wr_biu": wr,
        "dcci": dcci,
    }


def parse_icache(path):
    hit = miss = 0
    for body in _scan_cache(path)[2]:
        if "status is MISS" in body:
            miss += 1
        elif "status is HIT" in body or "hit pc send" in body:
            hit += 1
    if hit + miss == 0:
        return None
    return {"hit": hit, "miss": miss, "miss_ratio": round(miss / (hit + miss), 6)}


def _edge(sections, key, reducer):
    """各 section 生命周期边界极值；无有效值返回 None。"""
    values = [x.get(key) for x in sections if x and x.get(key) is not None]
    return reducer(values) if values else None


def parse_case(case_dir):
    sim = os.path.join(case_dir, "sim_log")
    vec = parse_vector(os.path.join(sim, "core0.veccore0.instr_log.dump"))
    if vec is None:
        vec = parse_vector(os.path.join(sim, "core0.veccore0.instr_popped_log.dump"))
    cube = parse_pipe_events(os.path.join(sim, "core0.cubecore0.instr_log.dump"))
    if cube is None:
        cube = parse_pipe_events(
            os.path.join(sim, "core0.cubecore0.instr_popped_log.dump")
        )
    scalar = parse_scalar(os.path.join(sim, "core0.cubecore0.ccu_log.dump"))
    dcache = parse_dcache(os.path.join(sim, "core0.cubecore0.dcache_log.dump"))
    icache = parse_icache(os.path.join(sim, "core0.cubecore0.ifu.icache.log"))

    first = _edge((vec, scalar, cube), "first_cycle", min)
    last = _edge((vec, scalar, cube), "last_cycle", max)
    span = (last - first + 1) if first is not None and last is not None else None
    log_bytes = 0
    if os.path.isdir(sim):
        for name in os.listdir(sim):
            p = os.path.join(sim, name)
            if os.path.isfile(p):
                log_bytes += os.path.getsize(p)

    out = {
        "case": os.path.basename(case_dir),
        "first_cycle": first,
        "last_cycle": last,
        "span_cycles": span,
        "vector": vec,
        "cube": cube,
        "scalar": scalar,
        "dcache": dcache,
        "icache": icache,
        "log_bytes": log_bytes,
    }
    # dominant pipeline by event count
    if vec and scalar:
        out["dominant_by_events"] = (
            "vector" if vec.get("events", 0) >= scalar.get("issue", 0) else "scalar"
        )
    return out


def load_cases(log_root):
    cases = []
    for name in sorted(os.listdir(log_root)):
        p = os.path.join(log_root, name)
        if os.path.isdir(p) and os.path.isdir(os.path.join(p, "sim_log")):
            cases.append(parse_case(p))
    return cases


def write_csv(path, rows, columns):
    import csv

    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=columns)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in columns})


def _busiest_pipe_cycles(case, name):
    """Return max pipe busy cycles across cube/vector cores (None if absent)."""
    values = []
    for owner in (case.get("cube"), case.get("vector")):
        value = (((owner or {}).get("pipes") or {}).get(name) or {}).get("busy_cycles")
        if value is not None:
            values.append(value)
    return max(values) if values else None


def flat_row(c):
    v = c.get("vector") or {}
    s = c.get("scalar") or {}
    d = c.get("dcache") or {}
    i = c.get("icache") or {}
    return {
        "case": c.get("case"),
        "span_cycles": c.get("span_cycles"),
        "recv_cycles": v.get("busy_cycles"),
        "mte1_cycles": _busiest_pipe_cycles(c, "MTE1"),
        "mte2_cycles": _busiest_pipe_cycles(c, "MTE2"),
        "mte3_cycles": _busiest_pipe_cycles(c, "MTE3"),
        "fixp_cycles": _busiest_pipe_cycles(c, "FIXP"),
        "vec_events": v.get("events"),
        "vec_busy_ratio": v.get("busy_ratio"),
        "vec_ex": (v.get("stages") or {}).get("RVECEX"),
        "vec_ld": (v.get("stages") or {}).get("RVECLD"),
        "vec_st": (v.get("stages") or {}).get("RVECST"),
        "vec_max_gap": v.get("max_gap_cycles"),
        "vec_gap_total": v.get("gap_cycles_total"),
        "scalar_decode": s.get("decode"),
        "scalar_issue": s.get("issue"),
        "scalar_execute": s.get("execute"),
        "scalar_hazard_failed": s.get("hazard_failed"),
        "scalar_hazard_failed_per_issue": s.get("hazard_failed_per_issue"),
        "scalar_vec_que_full": s.get("vec_que_full"),
        "scalar_issque_full": s.get("issque_full"),
        "scalar_blocked_per_issue": s.get("blocked_per_issue"),
        "dcache_hit": d.get("hit"),
        "dcache_miss": d.get("miss"),
        "dcache_miss_ratio": d.get("miss_ratio"),
        "icache_hit": i.get("hit"),
        "icache_miss": i.get("miss"),
    }


_SUMMARY_COLS = [
    "case",
    "span_cycles",
    "recv_cycles",
    "mte1_cycles",
    "mte2_cycles",
    "mte3_cycles",
    "fixp_cycles",
    "vec_events",
    "vec_busy_ratio",
    "vec_ex",
    "vec_ld",
    "vec_st",
    "vec_max_gap",
    "vec_gap_total",
    "scalar_decode",
    "scalar_issue",
    "scalar_execute",
    "scalar_hazard_failed",
    "scalar_hazard_failed_per_issue",
    "scalar_vec_que_full",
    "scalar_issque_full",
    "scalar_blocked_per_issue",
    "dcache_hit",
    "dcache_miss",
    "dcache_miss_ratio",
    "icache_hit",
    "icache_miss",
]


def _vec_hotspot_lines(c, r, v):
    """热点小节的 vector 侧行。"""
    lines = ["### %s" % c.get("case")]
    lines.append(
        "- span=%s, vec_events=%s, vec_busy=%s"
        % (c.get("span_cycles"), v.get("events"), v.get("busy_ratio"))
    )
    lines.append(
        "- pipe busy cycles: recv=%s mte1=%s mte2=%s mte3=%s fixp=%s"
        % (
            r.get("recv_cycles"),
            r.get("mte1_cycles"),
            r.get("mte2_cycles"),
            r.get("mte3_cycles"),
            r.get("fixp_cycles"),
        )
    )
    lines.append("- vec stages: %s" % v.get("stages"))
    lines.append("- vec top opcodes: %s" % v.get("top_opcodes"))
    lines.append("- vec top PCs: %s" % v.get("top_pcs"))
    lines.append(
        "- vec max_gap=%s, gap_total=%s"
        % (v.get("max_gap_cycles"), v.get("gap_cycles_total"))
    )
    return lines


def _scalar_hotspot_lines(c, s, d):
    """热点小节的 scalar/cache 侧行。"""
    lines = [
        "- scalar: decode=%s issue=%s execute=%s hazard_failed=%s (failed/issue=%s)"
        % (
            s.get("decode"),
            s.get("issue"),
            s.get("execute"),
            s.get("hazard_failed"),
            s.get("hazard_failed_per_issue"),
        ),
        "- scalar stalls: vec_que_full=%s issque_full=%s blocked/issue=%s"
        % (s.get("vec_que_full"), s.get("issque_full"), s.get("blocked_per_issue")),
        "- scalar issque_full by instr: %s" % (s.get("issque_full_by_name") or {}),
        "- scalar top opcodes: %s" % s.get("top_opcodes"),
        "- scalar top PCs: %s" % s.get("top_pcs"),
        "- VF summary: %s" % s.get("vf_summary"),
        "- dcache: %s" % d,
        "- icache: %s" % (c.get("icache") or {}),
        "",
    ]
    return lines


def _case_hotspot_lines(c):
    """单 case 的热点小节。"""
    r = flat_row(c)
    v = c.get("vector") or {}
    s = c.get("scalar") or {}
    d = c.get("dcache") or {}
    lines = _vec_hotspot_lines(c, r, v)
    lines.extend(_scalar_hotspot_lines(c, s, d))
    return lines


def make_report(cases, title):
    lines = ["# %s" % title, "", "## 逐 case 指标", ""]
    lines.append("| " + " | ".join(_SUMMARY_COLS) + " |")
    lines.append("|" + "|".join(["---"] * len(_SUMMARY_COLS)) + "|")
    for c in cases:
        r = flat_row(c)
        lines.append("| " + " | ".join(str(r.get(k, "")) for k in _SUMMARY_COLS) + " |")
    lines.append("")
    lines.append("## 逐 case 热点")
    for c in cases:
        lines.extend(_case_hotspot_lines(c))
    return "\n".join(lines)


def compare_cases(base_cases, cand_cases, title):
    base = {c.get("case"): c for c in base_cases}
    cand = {c.get("case"): c for c in cand_cases}
    rows = []
    for case in sorted(set(base) & set(cand)):
        b = flat_row(base[case])
        c = flat_row(cand[case])
        row = {"case": case}
        for k in b:
            if k == "case":
                continue
            bv, cv = b.get(k), c.get(k)
            row[k + "_v5"] = bv
            row[k + "_v6"] = cv
            if isinstance(bv, (int, float)) and isinstance(cv, (int, float)) and bv:
                row[k + "_delta_pct"] = round((cv - bv) * 100.0 / bv, 2)
        rows.append(row)
    cols = ["case"]
    for k in flat_row(base_cases[0]).keys():
        if k == "case":
            continue
        cols += [k + "_v5", k + "_v6", k + "_delta_pct"]
    lines = [
        "# %s" % title,
        "",
        "| " + " | ".join(cols) + " |",
        "|" + "|".join(["---"] * len(cols)) + "|",
    ]
    for r in rows:
        lines.append("| " + " | ".join(str(r.get(k, "")) for k in cols) + " |")
    return rows, cols, "\n".join(lines)


def _log_case_summaries(cases):
    """打印逐 case 摘要行。"""
    for c in cases:
        v = c.get("vector") or {}
        s = c.get("scalar") or {}
        DATA_LOGGER.info(
            "%s span=%s vec=%s busy=%s scalar_issue=%s hazard/issue=%s",
            c.get("case"),
            c.get("span_cycles"),
            v.get("events"),
            v.get("busy_ratio"),
            s.get("issue"),
            s.get("hazard_failed_per_issue"),
        )


def _write_base_outputs(out, base_cases, log_root):
    """写出 summary json/csv 与 分析报告.md。"""
    payload = json.dumps(base_cases, indent=2)
    # Canonical name used by the Skill contract; keep summary.json as legacy alias.
    for name in ("camodel-summary.json", "summary.json"):
        with open(os.path.join(out, name), "w") as f:
            f.write(payload)
    flat = [flat_row(c) for c in base_cases]
    cols = list(flat[0].keys()) if flat else ["case"]
    write_csv(os.path.join(out, "camodel-summary.csv"), flat, cols)
    write_csv(os.path.join(out, "summary.csv"), flat, cols)
    with open(os.path.join(out, "分析报告.md"), "w") as f:
        f.write(make_report(base_cases, "camodel 流水分析：%s" % log_root))


def _write_compare_outputs(out, base_cases, compare_root):
    """写出 compare.json/csv 与 对比报告.md，返回对比行。"""
    cand_cases = load_cases(compare_root)
    with open(os.path.join(out, "compare.json"), "w") as f:
        json.dump({"v5": base_cases, "v6": cand_cases}, f, indent=2)
    rows, cols, md = compare_cases(base_cases, cand_cases, "camodel v5 vs v6")
    write_csv(os.path.join(out, "compare.csv"), rows, cols)
    with open(os.path.join(out, "对比报告.md"), "w") as f:
        f.write(md)
    return rows


def _log_compare_rows(rows):
    """打印逐 case 对比摘要行。"""
    for r in rows:
        DATA_LOGGER.info(
            "%s span_delta=%s vec_delta=%s scalar_delta=%s hazard_delta=%s",
            r.get("case"),
            r.get("span_cycles_delta_pct"),
            r.get("vec_events_delta_pct"),
            r.get("scalar_issue_delta_pct"),
            r.get("scalar_hazard_failed_delta_pct"),
        )


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--log-root", required=True, help="run dir containing <case>/sim_log"
    )
    ap.add_argument("--compare", default=None, help="second run dir to compare against")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    base_cases = load_cases(args.log_root)
    _write_base_outputs(args.out, base_cases, args.log_root)
    DATA_LOGGER.info("wrote %s", args.out)
    _log_case_summaries(base_cases)

    if args.compare:
        rows = _write_compare_outputs(args.out, base_cases, args.compare)
        DATA_LOGGER.info("wrote compare")
        _log_compare_rows(rows)
    return 0


if __name__ == "__main__":
    sys.exit(main())
