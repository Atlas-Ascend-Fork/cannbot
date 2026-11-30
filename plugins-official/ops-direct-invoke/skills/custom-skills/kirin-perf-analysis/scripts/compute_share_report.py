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

"""Build a per-case pipe/compute-share table from camodel summary + trace analysis.

Metric definitions:
  vec_busy%   camodel vector.busy_cycles / vector.span_cycles. This is the union
              of RVECEX/RVECLD/RVECST/RVECSU only; PUSHQ is reported separately,
              so it is a vector-side busy ratio, not a compute-only share.
  EX/span%    RVECEX busy_us / overall core span (trace interval union). This is
              the compute share of the whole case span.
  EX/vec%     RVECEX busy_us / vector-core span.
  issue/span% camodel scalar.issue_cycles / span_cycles.
  pipe util%  analyze_trace.py busy_us / that core's span.
  recv_cycles camodel vector.busy_cycles (union of vector-side RVEC pipes).
  cube_busy%  camodel CUBE pipe busy_cycles / cube core span_cycles.
  MTE1/2/3/FIXP cycles  camodel core instr_log per-pipe busy-cycle unions.
                        MTE1/FIXP normally come from the cube core; MTE2/MTE3
                        may appear on either core and the busier core is used.

Important:
  The summary.csv columns vec_ex/vec_ld/vec_st are event counts, not busy time.
  Use camodel vector.stage_busy_cycles for cycle-busy values.
  bound_hint is a heuristic hint only; confirm with trace gap/opcode evidence.
  If multiple cube/vector cores exist, the busiest one of each type is used.

Usage:
  python3 compute_share_report.py \\
      --camodel-summary <camodel-summary.json> \\
      --trace-analysis <trace-analysis-dir> \\
      --out-md <compute-share.md> --out-json <compute-share.json>
"""

import argparse
import json
import logging
import sys
from pathlib import Path

CUBE_PIPES = ("SCALAR", "MTE2", "MTE3")

LOGGER = logging.getLogger(__name__)
# 数据输出专用 logger：compute-share 表格与 wrote 摘要走 stdout，诊断走 stderr（G.LOG.02）。
DATA_LOGGER = logging.getLogger(__name__ + ".data")
DATA_LOGGER.addHandler(logging.StreamHandler(sys.stdout))
DATA_LOGGER.handlers[0].setFormatter(logging.Formatter("%(message)s"))
DATA_LOGGER.propagate = False
DATA_LOGGER.setLevel(logging.INFO)

_DEFINITIONS = {
    "vec_busy_ratio_pct": "camodel vector.busy_cycles / vector.span_cycles; "
    "union of RVECEX/RVECLD/RVECST/RVECSU (excludes PUSHQ)",
    "vec_total_cycle": "alias of vec_span_cycles for report table 3.3",
    "ex_over_span_pct": "RVECEX busy / overall span; compute share",
    "ex_over_vec_pct": "camodel RVECEX stage cycles / vec_total_cycle (table 3.3)",
    "ld_over_vec_pct": "camodel RVECLD stage cycles / vec_total_cycle",
    "st_over_vec_pct": "camodel RVECST stage cycles / vec_total_cycle",
    "su_over_vec_pct": "camodel RVECSU stage cycles / vec_total_cycle",
    "pushq_over_vec_pct": "camodel PUSHQ stage cycles / vec_total_cycle",
    "ex_over_vec_trace_pct": "trace RVECEX busy_us / vector-core span",
    "ld_over_vec_trace_pct": "trace RVECLD busy_us / vector-core span",
    "st_over_vec_trace_pct": "trace RVECST busy_us / vector-core span",
    "su_over_vec_trace_pct": "trace RVECSU busy_us / vector-core span",
    "pushq_over_vec_trace_pct": "trace PUSHQ busy_us / vector-core span",
    "dominant_stage": "max camodel vector stage percentage",
    "pipe_util_pct": "analyze_trace interval-union busy / that core's span",
    "issue_over_span_pct": "camodel scalar.issue_cycles / span_cycles",
    "recv_cycles": "camodel vector.busy_cycles; union of vector-side RVEC pipe events",
    "vec_busy_cycles": "alias of recv_cycles (camodel vector.busy_cycles)",
    "vector_busy_cycles": "alias of recv_cycles for report table 3.1",
    "scalar_cycles": "camodel scalar.issue_cycles (SCALAR cycle proxy; see scalar_cycles_source)",
    "scalar_cycles_source": "issue_cycles",
    "cube_span_cycles": "camodel cube core instr_log first-to-last event window",
    "cube_busy_cycles": "camodel cube core CUBE pipe busy-cycle union",
    "cube_busy_ratio_pct": "camodel CUBE busy cycles / cube core span cycles",
    "mte1_cycles": "camodel cube/vector instr_log MTE1 busy cycles (busier core)",
    "mte2_cycles": "camodel cube/vector instr_log MTE2 busy cycles (busier core)",
    "mte3_cycles": "camodel cube/vector instr_log MTE3 busy cycles (busier core)",
    "fixp_cycles": "camodel cube/vector instr_log FIXP busy cycles (busier core)",
    "mte1_over_total_cycle_pct": "camodel MTE1 busy cycles / total_cycle",
    "mte2_over_total_cycle_pct": "camodel MTE2 busy cycles / total_cycle",
    "mte3_over_total_cycle_pct": "camodel MTE3 busy cycles / total_cycle",
    "fixp_over_total_cycle_pct": "camodel FIXP busy cycles / total_cycle",
    "issue_over_total_cycle_pct": "camodel scalar.issue_cycles / total_cycle",
    "cube_busy_pct": "camodel CUBE busy cycles / total_cycle",
    "vector_busy_pct": "camodel vector.busy_cycles / total_cycle",
    "scalar_pct": "camodel scalar.issue_cycles / total_cycle",
    "mte1_pct": "camodel MTE1 busy cycles / total_cycle",
    "mte2_pct": "camodel MTE2 busy cycles / total_cycle",
    "mte3_pct": "camodel MTE3 busy cycles / total_cycle",
    "fixp_pct": "camodel FIXP busy cycles / total_cycle",
}


def load_json(path):
    return json.loads(Path(path).read_text())


def case_id(value):
    if value is None:
        return ""
    return str(value)


def normalize_camodel(payload):
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict) and ("case" in payload or "span_cycles" in payload):
        rows = [payload]
    elif isinstance(payload, dict) and isinstance(payload.get("cases"), list):
        rows = payload["cases"]
    elif isinstance(payload, dict):
        rows = []
        for name, row in payload.items():
            if isinstance(row, dict):
                item = dict(row)
                item.setdefault("case", name)
                rows.append(item)
    else:
        raise ValueError("unsupported camodel summary shape")
    out = {}
    duplicates = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        cid = case_id(row.get("case", row.get("case_id")))
        if not cid:
            continue
        if cid in out:
            duplicates.append(cid)
            continue
        out[cid] = row
    return out, sorted(set(duplicates))


def load_trace_analysis(root):
    root = Path(root)
    out = {}
    if not root.is_dir():
        return out
    for path in sorted(root.glob("*.json")):
        if "summary" in path.stem.lower():
            continue
        try:
            data = load_json(path)
        except (OSError, ValueError):
            continue
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("cores"), dict)
            or not data.get("cores")
        ):
            continue
        out[path.stem] = data
    return out


def pipe(core, name):
    return ((core or {}).get("pipes") or {}).get(name) or {}


def util_pct(core, name):
    value = pipe(core, name).get("util_pct")
    return None if value is None else float(value)


def busy_cycles(owner, name):
    """Per-pipe busy-cycle union from a camodel cube/vector section."""
    return (((owner or {}).get("pipes") or {}).get(name) or {}).get("busy_cycles")


def busiest_cycles(owners, name):
    """取各 owner 中该 pipe 的最大 busy_cycles；缺失返回 None。"""
    values = []
    for owner in owners:
        value = busy_cycles(owner, name)
        if value is not None:
            values.append(value)
    return max(values) if values else None


def select_cores(cores):
    vec_name = None
    vec_score = -1.0
    cube_name = None
    cube_score = -1.0
    for name, core in cores.items():
        pipes = core.get("pipes") or {}
        if any(pipe_name.startswith("RVEC") for pipe_name in pipes):
            score = _rvec_busy_sum(core, pipes)
            if score > vec_score:
                vec_name, vec_score = name, score
        if any(pipe_name in pipes for pipe_name in CUBE_PIPES):
            score = float(core.get("span_us") or 0.0)
            if score > cube_score:
                cube_name, cube_score = name, score
    if vec_name is None and cube_name is None and cores:
        vec_name = cube_name = next(iter(cores))
    vec = cores.get(vec_name) if vec_name else None
    cube = cores.get(cube_name) if cube_name else None
    return cube_name, cube, vec_name, vec


def pct_of(value, denom):
    if value is None or not denom:
        return None
    return 100.0 * value / denom


def _max_of(*values):
    """取非 None 值的最大值；全缺失返回 None。"""
    present = []
    for v in values:
        if v is not None:
            present.append(v)
    return max(present) if present else None


def _rvec_busy_sum(core, pipes):
    """RVEC 系列 pipe 的 busy_us 合计。"""
    total = 0.0
    for p in pipes:
        if p.startswith("RVEC"):
            total += float(pipe(core, p).get("busy_us") or 0.0)
    return total


def _exceeds(value, other, margin=1e-9):
    """value 是否明显大于 other（other 缺省视为通过）。"""
    return other is None or value > other + margin


def _dominates(value, rivals, margin=1e-9):
    """value 是否不低于所有 rivals（rivals 为空视为通过）。"""
    return not rivals or value >= max(rivals) - margin


def _hint_scalar_issue(issue_util, scalar_util, flags):
    if issue_util is not None:
        return issue_util >= flags.get("scalar_issue")
    return scalar_util is not None and scalar_util >= flags.get("scalar_issue")


def _hint_pushq(pushq, vec_max, flags):
    if pushq is None:
        return False
    if pushq < flags.get("pushq"):
        return False
    return _dominates(pushq, [] if vec_max is None else [vec_max])


def _hint_vector_exec(ex_vec, ld_vec, st_vec, pushq, flags):
    if ex_vec is None:
        return False
    if ex_vec < flags.get("vec_exec"):
        return False
    rivals = [v for v in (ld_vec, st_vec, pushq) if v is not None]
    return _dominates(ex_vec, rivals)


def _hint_vector_memory(mem_vec, ex_vec, pushq, flags):
    if mem_vec is None:
        return False
    if mem_vec < flags.get("vec_mem"):
        return False
    return _exceeds(mem_vec, ex_vec) and _dominates(
        mem_vec, [] if pushq is None else [pushq]
    )


def _hint_dma(dma, scalar_util, ex_span, flags):
    if dma is None:
        return False
    if dma < flags.get("dma"):
        return False
    rivals = [v for v in (scalar_util, ex_span) if v is not None]
    return _dominates(dma, rivals)


def derive_hints(metrics, flags):
    """由占比指标推断 bound hint（启发式，命中顺序固定）。"""
    ex_vec = metrics.get("ex_over_vec_pct")
    ld_vec = metrics.get("ld_over_vec_pct")
    st_vec = metrics.get("st_over_vec_pct")
    pushq = metrics.get("pushq_over_vec_pct")
    vec_max = _max_of(ex_vec, ld_vec, st_vec, pushq)
    mem_vec = _max_of(ld_vec, st_vec)
    dma = _max_of(metrics.get("mte2_over_span_pct"), metrics.get("mte3_over_span_pct"))

    checks = [
        (
            "scalar_issue",
            _hint_scalar_issue(
                metrics.get("issue_over_span_pct"),
                metrics.get("scalar_over_span_pct"),
                flags,
            ),
        ),
        ("veccore_pushq", _hint_pushq(pushq, vec_max, flags)),
        ("vector_exec", _hint_vector_exec(ex_vec, ld_vec, st_vec, pushq, flags)),
        ("vector_memory", _hint_vector_memory(mem_vec, ex_vec, pushq, flags)),
        (
            "dma",
            _hint_dma(
                dma,
                metrics.get("scalar_over_span_pct"),
                metrics.get("ex_over_span_pct"),
                flags,
            ),
        ),
    ]
    hints = [name for name, hit in checks if hit]
    return hints or ["mixed"]


def _cycles_metrics(cam, cube_cam, v, s):
    """camodel 侧周期值指标（保持输出键序）。"""
    vec_busy_cycles = v.get("busy_cycles")
    issue_cycles = s.get("issue_cycles")
    stages_busy = v.get("stage_busy_cycles") or {}
    return {
        "span_cycles": (cam or {}).get("span_cycles"),
        "vec_span_cycles": v.get("span_cycles"),
        "vec_total_cycle": v.get("span_cycles"),
        "vec_busy_cycles": vec_busy_cycles,
        "vector_busy_cycles": vec_busy_cycles,
        "vec_busy_ratio_pct": pct_of(vec_busy_cycles, v.get("span_cycles")),
        "cube_span_cycles": cube_cam.get("span_cycles"),
        "cube_busy_cycles": busy_cycles(cube_cam, "CUBE"),
        "cube_busy_ratio_pct": pct_of(
            busy_cycles(cube_cam, "CUBE"), cube_cam.get("span_cycles")
        ),
        "ex_cycles": stages_busy.get("RVECEX"),
        "ld_cycles": stages_busy.get("RVECLD"),
        "st_cycles": stages_busy.get("RVECST"),
        "su_cycles": stages_busy.get("RVECSU"),
        "push_cycles": stages_busy.get("PUSHQ"),
        "recv_cycles": vec_busy_cycles,
        "mte1_cycles": busiest_cycles((cube_cam, v), "MTE1"),
        "mte2_cycles": busiest_cycles((cube_cam, v), "MTE2"),
        "mte3_cycles": busiest_cycles((cube_cam, v), "MTE3"),
        "fixp_cycles": busiest_cycles((cube_cam, v), "FIXP"),
        "issue_cycles": issue_cycles,
        "scalar_cycles": issue_cycles,
        "scalar_cycles_source": "issue_cycles",
        "blocked_per_issue": s.get("blocked_per_issue"),
        "issque_full": s.get("issque_full"),
    }


def _ratio_metrics(cycles):
    """以 total_cycle 为分母的占比指标（依赖 _cycles_metrics 的结果）。"""
    span_cycles = cycles.get("span_cycles")
    issue_cycles = cycles.get("issue_cycles")
    return {
        "ex_over_span_pct": None,
        "ex_over_vec_pct": None,
        "ld_over_vec_pct": None,
        "st_over_vec_pct": None,
        "su_over_vec_pct": None,
        "pushq_over_vec_pct": None,
        "scalar_over_span_pct": None,
        "mte2_over_span_pct": None,
        "mte3_over_span_pct": None,
        "issue_over_span_pct": pct_of(issue_cycles, span_cycles),
        "issue_over_total_cycle_pct": pct_of(issue_cycles, span_cycles),
        "mte1_over_total_cycle_pct": pct_of(cycles.get("mte1_cycles"), span_cycles),
        "mte2_over_total_cycle_pct": pct_of(cycles.get("mte2_cycles"), span_cycles),
        "mte3_over_total_cycle_pct": pct_of(cycles.get("mte3_cycles"), span_cycles),
        "fixp_over_total_cycle_pct": pct_of(cycles.get("fixp_cycles"), span_cycles),
        "cube_busy_pct": pct_of(cycles.get("cube_busy_cycles"), span_cycles),
        "vector_busy_pct": pct_of(cycles.get("vec_busy_cycles"), span_cycles),
        "scalar_pct": pct_of(issue_cycles, span_cycles),
        "mte1_pct": pct_of(cycles.get("mte1_cycles"), span_cycles),
        "mte2_pct": pct_of(cycles.get("mte2_cycles"), span_cycles),
        "mte3_pct": pct_of(cycles.get("mte3_cycles"), span_cycles),
        "fixp_pct": pct_of(cycles.get("fixp_cycles"), span_cycles),
        "dominant_stage": None,
    }


def _apply_trace_pcts(metrics, vec, overall_span, vec_span):
    """trace 侧 RVEC pipe busy 占比；vec 缺 pipes 时返回 False。"""
    if vec is None or not vec.get("pipes"):
        return False
    metrics["ex_over_span_pct"] = pct_of(
        pipe(vec, "RVECEX").get("busy_us"), overall_span
    )
    for name, key in (
        ("RVECEX", "ex_over_vec_trace_pct"),
        ("RVECLD", "ld_over_vec_trace_pct"),
        ("RVECST", "st_over_vec_trace_pct"),
        ("RVECSU", "su_over_vec_trace_pct"),
        ("PUSHQ", "pushq_over_vec_trace_pct"),
    ):
        metrics[key] = pct_of(pipe(vec, name).get("busy_us"), vec_span)
    return True


def _apply_stage_pcts(metrics, stages_busy, vec_span_cycles, span_cycles, trace_union):
    """camodel stage 周期占比（表 3.3）+ 无 trace 数据时的 EX/span 回退。

    返回是否发生了 camodel 回退（供 compute_share_source 使用）。
    """
    if stages_busy and vec_span_cycles:
        stage_pct = {}
        for prefix, stage in (
            ("ex", "RVECEX"),
            ("ld", "RVECLD"),
            ("st", "RVECST"),
            ("su", "RVECSU"),
            ("pushq", "PUSHQ"),
        ):
            value = pct_of(stages_busy.get(stage), vec_span_cycles)
            metrics["%s_over_vec_pct" % prefix] = value
            if value is not None:
                stage_pct[prefix.upper()] = value
        if stage_pct:
            metrics["dominant_stage"] = max(stage_pct, key=stage_pct.get)
    if not trace_union and span_cycles and stages_busy:
        metrics["ex_over_span_pct"] = pct_of(stages_busy.get("RVECEX"), span_cycles)
        return True
    return False


def _apply_scalar_pcts(metrics, cube, vec):
    """SCALAR/MTE2/MTE3 占比：优先 cube core，缺失时回退另一 core。"""
    if cube is not None and cube.get("pipes"):
        metrics["scalar_over_span_pct"] = util_pct(cube, "SCALAR")
        metrics["mte2_over_span_pct"] = util_pct(cube, "MTE2")
        metrics["mte3_over_span_pct"] = util_pct(cube, "MTE3")
        return
    owner = vec if vec is not None else cube
    if owner is None:
        return
    for name, key in (
        ("SCALAR", "scalar_over_span_pct"),
        ("MTE2", "mte2_over_span_pct"),
        ("MTE3", "mte3_over_span_pct"),
    ):
        if name in (owner.get("pipes") or {}):
            metrics[key] = util_pct(owner, name)


def _section(payload, key):
    """payload 段（缺失时为空 dict）。"""
    return (payload or {}).get(key) or {}


def _core_span_us(core):
    """core 的 span（us），缺失按 0。"""
    return float((core or {}).get("span_us") or 0.0)


def _or_none(value):
    return value or None


def _case_status(cam, ta):
    if cam and ta:
        return "complete"
    if cam:
        return "trace_unavailable"
    if ta:
        return "camodel_unavailable"
    return "unavailable"


def _trace_status(ta):
    return "complete" if ta else "unavailable"


def _union_source(trace_union, camodel_union):
    if trace_union:
        return "trace"
    if camodel_union:
        return "camodel"
    return "unavailable"


def analyze_case(cid, cam, ta, flags):
    cube_name, cube, vec_name, vec = select_cores(_section(ta, "cores"))
    cube_span = _core_span_us(cube)
    vec_span = _core_span_us(vec)
    overall_span = cube_span or vec_span

    v = _section(cam, "vector")
    cube_cam = _section(cam, "cube")
    s = _section(cam, "scalar")
    cycles = _cycles_metrics(cam, cube_cam, v, s)
    metrics = {
        "cube_span_us": _or_none(cube_span),
        "vec_span_us": _or_none(vec_span),
        "overall_span_us": _or_none(overall_span),
        **cycles,
        **_ratio_metrics(cycles),
    }
    stages_busy = v.get("stage_busy_cycles") or {}
    trace_union = _apply_trace_pcts(metrics, vec, overall_span, vec_span)
    camodel_union = _apply_stage_pcts(
        metrics,
        stages_busy,
        cycles.get("vec_span_cycles"),
        cycles.get("span_cycles"),
        trace_union,
    )
    _apply_scalar_pcts(metrics, cube, vec)

    hints = derive_hints(metrics, flags)
    return {
        "case": cid,
        "status": _case_status(cam, ta),
        "core_names": {"cube": cube_name, "vector": vec_name},
        "compute_share_source": _union_source(trace_union, camodel_union),
        "camodel_available": bool(cam),
        "trace_available": bool(ta),
        "trace_status": _trace_status(ta),
        "metrics": metrics,
        "bound_hints": hints,
        "bound_hint": "+".join(hints),
    }


def fmt_us(value):
    return "-" if value is None else f"{value:.2f}"


def fmt_int(value):
    return "-" if value is None else str(int(value))


def fmt_pct(value):
    return "-" if value is None else f"{value:.1f}"


def sort_key(cid):
    try:
        return (0, int(cid), cid)
    except ValueError:
        return (1, 0, cid)


def _fmt_main_row(row):
    m = row.get("metrics") or {}
    return (
        "| {case} | {span} | {vb} | {cb} | {exs} | {exv} | {ld} | {st} | {push} | {scalar} "
        "| {mte2} | {mte3} | {issue} | {hint} | {status} |".format(
            case=row.get("case"),
            span=fmt_us(m.get("overall_span_us")),
            vb=fmt_pct(m.get("vec_busy_ratio_pct")),
            cb=fmt_pct(m.get("cube_busy_ratio_pct")),
            exs=fmt_pct(m.get("ex_over_span_pct")),
            exv=fmt_pct(m.get("ex_over_vec_trace_pct")),
            ld=fmt_pct(m.get("ld_over_vec_trace_pct")),
            st=fmt_pct(m.get("st_over_vec_trace_pct")),
            push=fmt_pct(m.get("pushq_over_vec_trace_pct")),
            scalar=fmt_pct(m.get("scalar_over_span_pct")),
            mte2=fmt_pct(m.get("mte2_over_span_pct")),
            mte3=fmt_pct(m.get("mte3_over_span_pct")),
            issue=fmt_pct(m.get("issue_over_span_pct")),
            hint="+".join(row.get("bound_hints") or []),
            status=row.get("status"),
        )
    )


def _fmt_busy_cycles_row(row):
    m = row.get("metrics") or {}
    return "| {case} | {span} | {cube} | {vector} | {scalar} | {mte1} | {mte2} | {mte3} | {fixp} |".format(
        case=row.get("case"),
        span=fmt_int(m.get("span_cycles")),
        cube=fmt_int(m.get("cube_busy_cycles")),
        vector=fmt_int(m.get("vector_busy_cycles")),
        scalar=fmt_int(m.get("scalar_cycles")),
        mte1=fmt_int(m.get("mte1_cycles")),
        mte2=fmt_int(m.get("mte2_cycles")),
        mte3=fmt_int(m.get("mte3_cycles")),
        fixp=fmt_int(m.get("fixp_cycles")),
    )


def _fmt_util_row(row):
    m = row.get("metrics") or {}
    return (
        "| {case} | {span} | {cube} | {vector} | {scalar} | {mte1} | {mte2} | {mte3} "
        "| {fixp} | {hint} | {status} |".format(
            case=row.get("case"),
            span=fmt_int(m.get("span_cycles")),
            cube=fmt_pct(m.get("cube_busy_pct")),
            vector=fmt_pct(m.get("vector_busy_pct")),
            scalar=fmt_pct(m.get("scalar_pct")),
            mte1=fmt_pct(m.get("mte1_pct")),
            mte2=fmt_pct(m.get("mte2_pct")),
            mte3=fmt_pct(m.get("mte3_pct")),
            fixp=fmt_pct(m.get("fixp_pct")),
            hint=row.get("bound_hint") or "-",
            status=row.get("trace_status") or "unavailable",
        )
    )


def _fmt_stage_row(row):
    m = row.get("metrics") or {}
    return "| {case} | {span} | {ex} | {ld} | {st} | {su} | {push} | {dom} | {status} |".format(
        case=row.get("case"),
        span=fmt_int(m.get("vec_total_cycle")),
        ex=fmt_pct(m.get("ex_over_vec_pct")),
        ld=fmt_pct(m.get("ld_over_vec_pct")),
        st=fmt_pct(m.get("st_over_vec_pct")),
        su=fmt_pct(m.get("su_over_vec_pct")),
        push=fmt_pct(m.get("pushq_over_vec_pct")),
        dom=m.get("dominant_stage") or "-",
        status=row.get("trace_status") or "unavailable",
    )


_REPORT_EXPLANATION = [
    "- `vec_busy%` = camodel `vector.busy_cycles / vector.span_cycles`"
    "（RVECEX/RVECLD/RVECST/RVECSU 并集，不含 PUSHQ，不是纯计算占比）。",
    "- `cube_busy%` = camodel `CUBE` pipe busy_cycles / cube 核 `span_cycles`；matmul 等 cube 算子的 MAC 占用看此列。",
    "- `EX/span%` = trace `RVECEX busy_us / 整体 span`，即计算占比；`EX/vec%` = `RVECEX / veccore span`。",
    "- `issue%` = camodel `scalar.issue_cycles / span_cycles`；`pipe%` 为对应 core 内区间并集 util。",
    "- `recv_cycles` = camodel `vector.busy_cycles`（vector 侧 RVEC 阶段 busy 并集）；"
    "`MTE1/MTE2/MTE3/FIXP` 为 camodel core `instr_log` 的 pipe busy 周期并集，"
    "MTE2/MTE3 取较忙核心。",
    "- CSV 的 `vec_ex/vec_ld/vec_st` 是事件数，不是 busy；本表不使用它们做占比。",
    "- `bound_hint` 只是启发式提示（`scalar_issue` / `veccore_pushq` / `vector_exec` / "
    "`vector_memory` / `dma`），需用 trace gap/opcode 复核。",
    "",
    "| case | span us | vec_busy% | cube_busy% | EX/span% | EX/vec% | LD/vec% | ST/vec% "
    "| PUSHQ/vec% | SCALAR/span% | MTE2/span% | MTE3/span% | issue% | bound_hint | status |",
    "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|",
]


def render_md(rows, camodel_path, trace_path):
    lines = [
        "# Kirin per-pipe / compute share",
        "",
        f"- camodel: `{camodel_path}`",
        f"- trace-analysis: `{trace_path}`",
    ]
    lines.extend(_REPORT_EXPLANATION)
    for row in rows:
        lines.append(_fmt_main_row(row))
    lines += [
        "",
        "## 逐 case pipe busy cycles（camodel）",
        "",
        "| case | total_cycle | cube_busy | vector_busy | scalar | MTE1 | MTE2 | MTE3 | FIXP |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in rows:
        lines.append(_fmt_busy_cycles_row(row))
    lines += [
        "",
        "## pipeline utilization（camodel，分母 total_cycle）",
        "",
        "| case | total_cycle | cube_busy% | vector_busy% | scalar% | MTE1% | MTE2% | MTE3% "
        "| FIXP% | bound_hint | trace_status |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|",
    ]
    for row in rows:
        lines.append(_fmt_util_row(row))
    lines += [
        "",
        "## Vector stage utilization（camodel，分母 vec_total_cycle）",
        "",
        "| case | vec_total_cycle | EX/vec% | LD/vec% | ST/vec% | SU/vec% | PUSHQ/vec% "
        "| dominant_stage | trace_status |",
        "|---|---:|---:|---:|---:|---:|---:|---|---|",
    ]
    for row in rows:
        lines.append(_fmt_stage_row(row))
    lines.append("")
    return "\n".join(lines)


def parse_args():
    ap = argparse.ArgumentParser()
    ap.add_argument("--camodel-summary", default=None)
    ap.add_argument("--trace-analysis", default=None)
    ap.add_argument("--out-md", required=True)
    ap.add_argument("--out-json", required=True)
    ap.add_argument("--cases", default=None)
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--scalar-issue-threshold", type=float, default=80.0)
    ap.add_argument("--pushq-threshold", type=float, default=90.0)
    ap.add_argument("--vec-exec-threshold", type=float, default=50.0)
    ap.add_argument("--vec-mem-threshold", type=float, default=50.0)
    ap.add_argument("--dma-threshold", type=float, default=50.0)
    return ap.parse_args()


def load_inputs(args):
    """读取 camodel summary 与 trace-analysis 输入。"""
    camodel = {}
    duplicates = []
    if args.camodel_summary:
        try:
            payload = load_json(args.camodel_summary)
            camodel, duplicates = normalize_camodel(payload)
        except (OSError, ValueError) as exc:
            LOGGER.error(
                "error: cannot read camodel summary %s: %s", args.camodel_summary, exc
            )
            return None, None, None
    traces = {}
    if args.trace_analysis:
        if not Path(args.trace_analysis).is_dir():
            LOGGER.warning(
                "warning: trace-analysis directory not found: %s", args.trace_analysis
            )
        traces = load_trace_analysis(args.trace_analysis)
    return camodel, duplicates, traces


def _build_output(args, flags, duplicates, rows):
    """组装输出 JSON。"""
    return {
        "camodel_summary": args.camodel_summary,
        "trace_analysis": args.trace_analysis,
        "thresholds": flags,
        "duplicate_camodel_cases": duplicates,
        "definitions": _DEFINITIONS,
        "cases": rows,
    }


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = parse_args()

    camodel, duplicates, traces = load_inputs(args)
    if camodel is None:
        return 2

    wanted = None
    if args.cases:
        wanted = set(x.strip() for x in args.cases.split(",") if x.strip())
    case_ids = sorted(set(camodel) | set(traces), key=sort_key)
    if wanted is not None:
        case_ids = [c for c in case_ids if c in wanted]

    flags = {
        "scalar_issue": args.scalar_issue_threshold,
        "pushq": args.pushq_threshold,
        "vec_exec": args.vec_exec_threshold,
        "vec_mem": args.vec_mem_threshold,
        "dma": args.dma_threshold,
    }
    rows = [
        analyze_case(cid, camodel.get(cid), traces.get(cid), flags) for cid in case_ids
    ]

    out = _build_output(args, flags, duplicates, rows)
    Path(args.out_md).write_text(
        render_md(rows, args.camodel_summary, args.trace_analysis)
    )
    Path(args.out_json).write_text(json.dumps(out, indent=2, ensure_ascii=False))
    DATA_LOGGER.info("wrote %s and %s", args.out_md, args.out_json)
    if not rows:
        LOGGER.error("error: no cases matched")
        return 2
    if args.strict:
        missing = [r.get("case") for r in rows if r.get("status") == "unavailable"]
        if duplicates or missing:
            LOGGER.error("error: duplicates=%s unavailable=%s", duplicates, missing)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
