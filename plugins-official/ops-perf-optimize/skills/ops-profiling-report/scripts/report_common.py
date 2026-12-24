# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Tool-independent evidence and cost helpers."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from decimal import Decimal
import errno
import json
import subprocess
import sys
import time

import hashlib
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory


def emit_json(value, **options):
    """Write a single machine-readable CLI response to stdout."""
    sys.stdout.write(json.dumps(value, **options) + "\n")


# Per-call accounting, deliberately kept out of frozen measurement bindings.
_cost = ContextVar("profiling_cost", default=None)


@contextmanager
def operation():
    start = time.monotonic()
    totals = dict(
        prepare_seconds=0.0,
        device_wait_seconds=0.0,
        capture_seconds=0.0,
        parse_seconds=0.0,
        tool_elapsed_seconds=0.0,
        capture_count=0,
        reused_count=0,
        retry_count=0,
    )
    token = _cost.set(totals)
    try:
        yield totals
    finally:
        _cost.reset(token)
        totals["wall_seconds"] = time.monotonic() - start


def account(**amounts):
    totals = _cost.get()
    if totals is not None:
        for key, value in amounts.items():
            totals[key] += value


@contextmanager
def timed(field):
    start = time.monotonic()
    try:
        yield
    finally:
        account(**{field: time.monotonic() - start})


# Type columns only. Operator and runtime symbol names are not engine identifiers.
# Weekly 1202: AIVEC/vector, AICORE/cube, MIX_AIC/mix, AICPU and AICPU_D.
# MIX_AIV and SIMT also appear in the CANN profiler's RTS_TASK_TYPE_MAP.
def kernel_family(raw_type):
    token = "".join(ch for ch in (raw_type or "").upper() if ch.isalnum()).removeprefix(
        "KERNEL"
    )
    if token in {"AICPU", "AICPUD"}:
        return "AI_CPU"
    if token in {
        "AICORE",
        "AICUBE",
        "CUBE",
        "AIVEC",
        "AIVECTORCORE",
        "VECTOR",
        "MIX",
        "MIXAIC",
        "MIXAIV",
        "SIMT",
    }:
        return "AI_CORE"
    return "unknown"


def _publish_file(source, target):
    """Install a complete file atomically without replacing an occupied name."""
    if os.name == "nt":
        source.rename(target)  # Windows rename is exclusive.
        return
    try:
        os.link(source, target)
    except OSError as error:
        if error.errno not in (
            errno.EPERM,
            errno.EACCES,
            errno.ENOSYS,
            errno.EOPNOTSUPP,
            errno.EMLINK,
        ):
            raise
        # A mount can allow exclusive renames while disallowing hard links.
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        src, dst = os.fsencode(source), os.fsencode(target)
        if hasattr(libc, "renameat2"):
            result = libc.renameat2(
                -100, src, -100, dst, 1
            )  # AT_FDCWD, RENAME_NOREPLACE
        elif hasattr(libc, "renamex_np"):
            result = libc.renamex_np(src, dst, 4)  # RENAME_EXCL
        else:
            raise
        if result:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code), os.fspath(target)) from error


def selection_lines(summary):
    lines = [
        f"所选 kernel 耗时之和 {summary['duration_us']} µs"
        f"（{summary['launches']} 次 launch，{summary['capture_count']} 份采集，"
        f"{len(summary['pids'])} 个 PID，{len(summary['devices'])} 个设备编号）",
        "",
    ]
    if len(summary["groups"]) > 1:
        lines += [
            "| 采集目录 | PID | Device | launch 数 | 小计 (µs) |",
            "|---|---:|---:|---:|---:|",
        ]
        for group in summary["groups"]:
            path = group["capture"].replace("|", "\\|").replace("\n", " ")
            lines.append(
                f"| {path} | {group['pid']} | {group['device_id']} | "
                f"{group['launches']} | {group['duration_us']} |"
            )
        lines.append("")
    return lines


_publication = ContextVar("profiling_publication", default=None)


@contextmanager
def report_reuse(enabled=False, args=None):
    """Scope CLI publication policy to this command, outside the frozen report."""
    status = {}
    token = _publication.set((enabled, args, status))
    try:
        yield status
    finally:
        _publication.reset(token)


def write_report_files(out, report, lines):
    """Publish complete files without overwriting, with JSON as the last step."""
    publication = _publication.get()
    if publication is not None:
        from prof_reuse import publication_marker, reuse_existing

        enabled, args, status = publication
        lines = [*lines, "", publication_marker(args)]
    files = (
        (out / os.fsdecode("性能分析报告.md".encode("utf-8")), "\n".join(lines) + "\n"),
        (
            out / "profile-report.json",
            json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False),
        ),
    )
    if publication is not None and enabled and reuse_existing(files, report):
        status["status"] = "reused"
        return
    for path, _ in files:
        if os.path.lexists(path):
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(path))
    out.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out, prefix=".profile-") as tmp:
        staging = Path(tmp)
        for path, content in files:
            (staging / (path.name + ".tmp")).write_text(
                content, encoding="utf-8", errors="backslashreplace"
            )
        for path, _ in files:
            _publish_file(staging / (path.name + ".tmp"), path)
    if publication is not None:
        status["status"] = "created"


def check_report_output(report, out):
    root = report.get("collection_root")
    require(isinstance(root, str) and root, "report needs a capture path")
    require(
        not out.is_relative_to(Path(root).resolve()),
        "write reports outside immutable capture",
    )


def _opened_path(stream):
    try:
        return os.readlink(f"/proc/self/fd/{stream.fileno()}")
    except OSError:
        return str(Path(stream.name).resolve(strict=True))


def receipt(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        resolved = _opened_path(stream)
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return {"path": resolved, "sha256": digest.hexdigest()}


def read_json_with_receipt(path):
    with Path(path).open("rb") as stream:
        resolved = _opened_path(stream)
        contents = stream.read()
    return json.loads(contents), {
        "path": resolved,
        "sha256": hashlib.sha256(contents).hexdigest(),
    }


def positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def kernel_overview(data):
    """One row per device/process/name, keeping the first raw row as a lookup hint."""
    groups = {}
    root = Path(data["collection_root"])
    for record in data["records"]:
        key = (record["device_id"], record["pid"], record["op_name"])
        if key not in groups:
            source = Path(record["source"]["path"])
            groups[key] = {
                "name": record["op_name"],
                "device": record["device_id"],
                "pid": record["pid"],
                "launches": 0,
                "duration_us": Decimal(0),
                "first": [
                    str(source.relative_to(root))
                    if root in source.parents
                    else str(source),
                    record["line"],
                ],
            }
        row = groups[key]
        row["launches"] += 1
        if row["duration_us"] is not None and positive(record["duration_us"]):
            row["duration_us"] += Decimal(record["raw"]["Task Duration(us)"])
        else:
            row["duration_us"] = None
    for row in groups.values():
        if row["duration_us"] is not None:
            row["duration_us"] = float(row["duration_us"])
    result = {
        k: data[k]
        for k in ("provider", "status", "collection_root", "report")
        if k in data
    }
    if data.get("missing_op_names"):
        result["missing_op_names"] = data["missing_op_names"]
    if not groups and data.get("csv_files"):
        result["csv_files"] = [
            {"path": f["path"], "row_count": f.get("row_count")}
            for f in data["csv_files"]
        ]
    if data.get("invocation"):
        value = data["invocation"]
        result["invocation"] = {
            "duration_us": value["duration_us"],
            "launches": len(value["records"]),
        }
    return {
        **result,
        "kernels": list(groups.values()),
        "launches": len(data["records"]),
    }


BANDWIDTH_CEILING_MBU = 0.90
COMPUTE_CEILING_MFU = 0.70
PIPELINE_TRAP_MTE2_UTIL = 0.90
DEFAULT_STRUCTURAL_RATIO = 1.5
CEILING_VERDICTS = ("NEAR-BANDWIDTH-CEILING", "NEAR-COMPUTE-CEILING", "MEMORY-CEILING")
_OVERHEAD_KINDS = frozenset({"overhead", "pack", "pad", "cast", "compensation", "sync"})
_COST_KEYS = frozenset(
    {"hbm_bytes", "flops", "peak_bw", "peak_flops", "execution_flops", "mte2_util"}
)


def _nonnegative(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _classify_ceiling(complete, duration_us, cost_bound, mbu, mfu, mte2_util):
    if not complete or duration_us is None:
        return "UNKNOWN"
    if cost_bound == "Memory-Bound" and mbu >= BANDWIDTH_CEILING_MBU:
        return "NEAR-BANDWIDTH-CEILING"
    if cost_bound == "Compute-Bound" and mfu >= COMPUTE_CEILING_MFU:
        return "NEAR-COMPUTE-CEILING"
    if (
        mte2_util is not None
        and mte2_util >= PIPELINE_TRAP_MTE2_UTIL
        and mbu < BANDWIDTH_CEILING_MBU
    ):
        return "MEMORY-CEILING"
    return "HEADROOM-OPEN"


def _validate_roofline_inputs(
    duration_us, hbm_bytes, flops, peak_bw, peak_flops, mte2_util, execution_flops
):
    pos_args = (
        ("duration_us", duration_us),
        ("peak_bw", peak_bw),
        ("peak_flops", peak_flops),
    )
    for name, val in pos_args:
        require(val is None or positive(val), f"{name} must be finite positive")
    nn_args = (
        ("hbm_bytes", hbm_bytes),
        ("flops", flops),
        ("execution_flops", execution_flops),
    )
    for name, val in nn_args:
        require(val is None or _nonnegative(val), f"{name} must be finite nonnegative")
    ok_mte2 = mte2_util is None or (_nonnegative(mte2_util) and mte2_util <= 1.0)
    require(ok_mte2, "mte2_util must be finite and within [0, 1]")
    ok_exec = execution_flops is None or flops is None or execution_flops >= flops
    require(ok_exec, "execution_flops cannot be less than effective flops")


def _safe_lower_bound_us(work, peak):
    if work is None or not peak:
        return None
    return work / peak * 1e6


def _safe_utilization(work, sec, peak):
    if not sec or work is None or not peak:
        return None
    return work / sec / peak


def _roofline_headroom(duration_us, t_mem, t_cmp):
    # A missing compute term cannot establish a complete roofline or convergence.
    if t_mem is None or t_cmp is None:
        return False, None, "unknown", None, None
    ceiling = max(t_mem, t_cmp)
    bound = "Memory-Bound" if t_mem >= t_cmp else "Compute-Bound"
    if not duration_us:
        return True, ceiling, bound, None, None
    headroom_us = max(0, duration_us - ceiling)
    return True, ceiling, bound, headroom_us, headroom_us / duration_us * 100.0


def roofline(
    duration_us,
    hbm_bytes=None,
    flops=None,
    peak_bw=None,
    peak_flops=None,
    mte2_util=None,
    execution_flops=None,
):
    """Use caller-supplied, evidenced costs/peaks. Unknown values remain null."""
    _validate_roofline_inputs(
        duration_us, hbm_bytes, flops, peak_bw, peak_flops, mte2_util, execution_flops
    )
    sec = duration_us * 1e-6 if duration_us is not None else None
    t_mem = _safe_lower_bound_us(hbm_bytes, peak_bw)
    t_cmp = _safe_lower_bound_us(flops, peak_flops)
    mbu = _safe_utilization(hbm_bytes, sec, peak_bw)
    mfu = _safe_utilization(flops, sec, peak_flops)
    exec_mfu = _safe_utilization(execution_flops, sec, peak_flops)
    complete, ceiling, bound, headroom_us, headroom_pct = _roofline_headroom(
        duration_us, t_mem, t_cmp
    )
    verdict = _classify_ceiling(complete, duration_us, bound, mbu, mfu, mte2_util)
    return {
        "MBU": mbu,
        "MFU": mfu,
        "effective_MFU": mfu,
        "execution_MFU": exec_mfu,
        "mte2_util": float(mte2_util) if mte2_util is not None else None,
        "memory_lower_bound_us": t_mem,
        "compute_lower_bound_us": t_cmp,
        "ceiling_us": ceiling,
        "roofline_complete": complete,
        "headroom_us": headroom_us,
        "headroom_pct": headroom_pct,
        "cost_bound": bound,
        "ceiling_verdict": verdict,
        "pipeline_trap": verdict == "MEMORY-CEILING",
        "verdict": "requires analysis against evidenced intrinsic and implementation costs",
    }


def _roofline_from_cost(duration_us, cost, name, mte2_override=None):
    require(isinstance(cost, dict), f"{name} must be a mapping")
    unknown = set(cost) - _COST_KEYS
    require(not unknown, f"{name} unsupported keys: {sorted(unknown)}")
    mte2 = mte2_override if mte2_override is not None else cost.get("mte2_util")
    return roofline(
        duration_us,
        cost.get("hbm_bytes"),
        cost.get("flops"),
        cost.get("peak_bw"),
        cost.get("peak_flops"),
        mte2,
        cost.get("execution_flops"),
    )


def _evaluate_intrinsic_gate(duration_us, intr, threshold, reasons):
    intr_ceil = intr["ceiling_us"]
    if not intr["roofline_complete"]:
        reasons.append("intrinsic_roofline_incomplete")
        return None, False
    if not positive(intr_ceil):
        reasons.append("intrinsic_ceiling_nonpositive")
        return None, False
    intr_ratio = duration_us / intr_ceil
    if duration_us <= intr_ceil * threshold:
        return intr_ratio, True
    reasons.append("exceeds_intrinsic_ceiling_ratio")
    return intr_ratio, False


def _evaluate_dual_gates(duration_us, curr, intr, reference_us, threshold):
    reasons = []
    l1_met = curr["roofline_complete"] and curr["ceiling_verdict"] in CEILING_VERDICTS
    if not curr["roofline_complete"]:
        reasons.append("current_roofline_incomplete")
    elif not l1_met:
        reasons.append("current_headroom_open")
    intr_ratio, within_intr = _evaluate_intrinsic_gate(
        duration_us, intr, threshold, reasons
    )
    lags_ref = reference_us is not None and duration_us > reference_us
    if lags_ref:
        reasons.append("lags_reference_perf")
    l2_met = within_intr and not lags_ref
    if l1_met and l2_met:
        reasons.append("two_level_ceiling_met")
    return {
        "l1_met": l1_met,
        "l2_met": l2_met,
        "intr_ratio": intr_ratio,
        "within_intr": within_intr,
        "lags_ref": lags_ref,
        "reasons": reasons,
    }


def dual_roofline(
    duration_us,
    current_cost,
    intrinsic_cost,
    *,
    mte2_util=None,
    reference_us=None,
    structural_ratio_threshold=DEFAULT_STRUCTURAL_RATIO,
):
    """Evaluate Level-1 current ceiling and Level-2 intrinsic ceiling gates."""
    require(positive(duration_us), "duration_us must be finite positive")
    require(
        reference_us is None or positive(reference_us), "reference_us must be positive"
    )
    ok_thr = positive(structural_ratio_threshold) and structural_ratio_threshold >= 1.0
    require(ok_thr, "structural_ratio_threshold must be >= 1.0")
    curr = _roofline_from_cost(duration_us, current_cost, "current_cost", mte2_util)
    intr = _roofline_from_cost(duration_us, intrinsic_cost, "intrinsic_cost")
    gates = _evaluate_dual_gates(
        duration_us, curr, intr, reference_us, structural_ratio_threshold
    )
    ref_ratio = duration_us / reference_us if reference_us is not None else None
    structural = (intr["roofline_complete"] and not gates["within_intr"]) or gates[
        "lags_ref"
    ]
    return {
        "duration_us": float(duration_us),
        "current": curr,
        "intrinsic": intr,
        "ceiling_verdict": curr["ceiling_verdict"],
        "level1_current_ceiling_met": gates["l1_met"],
        "level2_intrinsic_ceiling_met": gates["l2_met"],
        "two_level_ceiling_met": gates["l1_met"] and gates["l2_met"],
        "structural_direction_required": structural,
        "structural_ratio_threshold": float(structural_ratio_threshold),
        "intrinsic_ratio": gates["intr_ratio"],
        "reference_us": float(reference_us) if reference_us is not None else None,
        "reference_ratio": ref_ratio,
        "lags_reference": gates["lags_ref"],
        "reasons": gates["reasons"],
    }


def _stage_us(work: float, peak: float) -> float:
    return work / peak * 1e6 if work else 0.0


def _evaluate_stage(stage):
    require(isinstance(stage, dict), "DAG stage must be a mapping")
    name, engine = stage.get("name"), stage.get("engine")
    kind = stage.get("kind", "compute")
    for k, v in (("name", name), ("engine", engine), ("kind", kind)):
        require(isinstance(v, str) and v.strip(), f"DAG stage needs {k}")
    keys = ("hbm_bytes", "overhead_bytes", "flops", "overhead_flops", "sync_us")
    vals = {k: stage.get(k, 0.0) for k in keys}
    for k, v in vals.items():
        require(_nonnegative(v), f"stage {name}.{k} must be nonnegative")
    exec_f = stage.get("execution_flops")
    if exec_f is not None:
        ok = _nonnegative(exec_f) and exec_f >= vals["flops"]
        require(ok, f"stage {name}.execution_flops invalid")
    base_f = vals["flops"] if exec_f is None else exec_f
    if kind in _OVERHEAD_KINDS:
        eff_b, ovh_b = 0.0, float(vals["hbm_bytes"] + vals["overhead_bytes"])
        eff_f, ovh_f = 0.0, float(base_f + vals["overhead_flops"])
    else:
        eff_b, ovh_b = float(vals["hbm_bytes"]), float(vals["overhead_bytes"])
        eff_f = float(vals["flops"])
        ovh_f = float(base_f - vals["flops"] + vals["overhead_flops"])
    tot_b, tot_f = eff_b + ovh_b, eff_f + ovh_f
    pbw, pf = stage.get("peak_bw"), stage.get("peak_flops")
    require((tot_b == 0 and pbw is None) or positive(pbw), f"{name}.peak_bw invalid")
    require((tot_f == 0 and pf is None) or positive(pf), f"{name}.peak_flops invalid")
    lb = max(_stage_us(tot_b, pbw), _stage_us(tot_f, pf)) + float(vals["sync_us"])
    eff_lb = max(_stage_us(eff_b, pbw), _stage_us(eff_f, pf))
    return {
        "name": name,
        "engine": engine,
        "kind": kind,
        "effective_bytes": eff_b,
        "overhead_bytes": ovh_b,
        "effective_flops": eff_f,
        "overhead_flops": ovh_f,
        "sync_us": float(vals["sync_us"]),
        "lower_bound_us": lb,
        "effective_lower_bound_us": eff_lb,
        "overhead_us": max(0.0, lb - eff_lb),
    }


def _evaluate_dag(dag, label):
    require(isinstance(dag, dict), f"{label} must be a mapping")
    raw = dag.get("stages")
    require(isinstance(raw, list) and raw, f"{label}.stages must be non-empty")
    overlap = dag.get("overlap", "serial")
    require(overlap in ("serial", "pipeline"), f"{label}.overlap invalid")
    stages = [_evaluate_stage(s) for s in raw]
    eng_tot, eng_eff = {}, {}
    for s in stages:
        eng = s["engine"]
        eng_tot[eng] = eng_tot.get(eng, 0.0) + s["lower_bound_us"]
        eng_eff[eng] = eng_eff.get(eng, 0.0) + s["effective_lower_bound_us"]
    if overlap == "pipeline":
        lb, eff_lb = max(eng_tot.values()), max(eng_eff.values())
        top = max(eng_tot, key=eng_tot.__getitem__)
        pool = [s for s in stages if s["engine"] == top]
    else:
        lb = sum(s["lower_bound_us"] for s in stages)
        eff_lb = sum(s["effective_lower_bound_us"] for s in stages)
        pool = stages
    eff_f = dag.get("effective_flops", sum(s["effective_flops"] for s in stages))
    eff_b = dag.get("effective_bytes", sum(s["effective_bytes"] for s in stages))
    require(_nonnegative(eff_f) and _nonnegative(eff_b), f"{label} effective invalid")
    ovh_us = max(0.0, lb - eff_lb)
    return {
        "name": dag.get("name", label),
        "overlap": overlap,
        "lower_bound_us": lb,
        "effective_lower_bound_us": eff_lb,
        "overhead_us": ovh_us,
        "overhead_ratio": ovh_us / lb if lb > 0 else 0.0,
        "effective_flops": float(eff_f),
        "overhead_flops": sum(s["overhead_flops"] for s in stages),
        "effective_bytes": float(eff_b),
        "overhead_bytes": sum(s["overhead_bytes"] for s in stages),
        "engine_lower_bounds_us": eng_tot,
        "dominant_stage": max(pool, key=lambda s: s["lower_bound_us"])["name"],
        "stages": stages,
    }


def compare_engine_mapping(current_dag, candidate_dag):
    """Compare net DAG lower bounds across engine mappings (e.g. Vector -> Cube)."""
    curr = _evaluate_dag(current_dag, "current_dag")
    cand = _evaluate_dag(candidate_dag, "candidate_dag")
    key = "effective_flops" if curr["effective_flops"] > 0 else "effective_bytes"
    preserved = cand[key] >= curr[key] * (1.0 - 1e-9)
    cand_lb = cand["lower_bound_us"]
    speedup = curr["lower_bound_us"] / cand_lb if cand_lb > 0 else None
    ef, eb = cand["effective_flops"], cand["effective_bytes"]
    return {
        "current": curr,
        "candidate": cand,
        "effective_work_preserved": preserved,
        "overhead_ratio": cand["overhead_ratio"],
        "flops_overhead_ratio": cand["overhead_flops"] / ef if ef > 0 else None,
        "bytes_overhead_ratio": cand["overhead_bytes"] / eb if eb > 0 else None,
        "predicted_lower_bound_speedup": speedup,
        "net_benefit": bool(preserved and speedup is not None and speedup > 1.0),
        "dominant_stage": cand["dominant_stage"],
    }


def _normalize_verdict_evidence(evidence):
    require(isinstance(evidence, list) and evidence, "non-empty evidence list required")
    norm_ev = []
    for item in evidence:
        require(isinstance(item, dict), "verdict evidence entries must be objects")
        path, sha = item.get("path"), item.get("sha256")
        require(
            isinstance(path, str) and path.startswith("/"), "evidence path absolute"
        )
        require(isinstance(sha, str) and sha, "evidence sha256 is required")
        norm_ev.append({"path": path, "sha256": sha})
    return norm_ev


def build_case_verdict(case_id, dual_result, reference_identity, evidence):
    """Build a case-verdict.json payload compatible with case_ledger.verdict_issues()."""
    require(isinstance(case_id, str) and case_id.strip(), "case_id must be non-empty")
    ok_ref = isinstance(reference_identity, str) and reference_identity.strip()
    require(ok_ref, "reference_identity must be non-empty")
    require(isinstance(dual_result, dict), "dual_result must be a mapping")
    if not dual_result.get("two_level_ceiling_met"):
        reasons = ", ".join(dual_result.get("reasons") or ["two_level_ceiling_not_met"])
        raise ValueError(f"case {case_id} has not met two-level ceiling: {reasons}")
    curr, intr = dual_result.get("current") or {}, dual_result.get("intrinsic") or {}
    verdict = curr.get("ceiling_verdict")
    require(verdict in CEILING_VERDICTS, f"verdict must be one of {CEILING_VERDICTS}")
    measured_us, ceiling_us = dual_result.get("duration_us"), curr.get("ceiling_us")
    require(positive(measured_us) and positive(ceiling_us), "positive us required")
    norm_ev = _normalize_verdict_evidence(evidence)
    return {
        "schema_version": 1,
        "case_id": case_id,
        "verdict": verdict,
        "measured_us": float(measured_us),
        "ceiling_us": float(ceiling_us),
        "headroom_us": curr.get("headroom_us"),
        "headroom_pct": curr.get("headroom_pct"),
        "mbu": curr.get("MBU"),
        "mfu": curr.get("MFU"),
        "effective_mfu": curr.get("effective_MFU"),
        "execution_mfu": curr.get("execution_MFU"),
        "mte2_util": curr.get("mte2_util"),
        "intrinsic_ceiling_us": intr.get("ceiling_us"),
        "intrinsic_ratio": dual_result.get("intrinsic_ratio"),
        "reference_us": dual_result.get("reference_us"),
        "two_level_ceiling_met": True,
        "reference_identity": reference_identity,
        "evidence": norm_ev,
    }


def require(value, message):
    if not value:
        raise ValueError(message)


def now():
    return datetime.now(timezone.utc).isoformat()


def check_receipt(item):
    try:
        path_bytes = os.fsencode(item["path"])
    except UnicodeEncodeError:
        path_bytes = item["path"].encode("utf-8", errors="surrogateescape")
    actual = receipt(os.fsdecode(path_bytes))
    require(
        os.fsencode(actual["path"]) == path_bytes
        and actual["sha256"] == item["sha256"],
        "profiling evidence changed",
    )
    return actual


def check_command(actual, identity, plan):
    import report_contract

    adapter = report_contract.backend(plan)
    require(isinstance(actual, list), "retain actual profiler argv")
    outputs = [
        value.split("=", 1)[1] for value in actual if value.startswith("--output=")
    ]
    require(
        len(outputs) == 1 and Path(outputs[0]).is_absolute(),
        "one absolute output required",
    )
    require(
        actual == adapter.command(plan, identity, outputs[0]),
        "profiler argv or runner changed after registration",
    )


def output_path(attempt):
    values = [
        v.split("=", 1)[1] for v in attempt["command"] if v.startswith("--output=")
    ]
    require(len(values) == 1, "missing output path")
    return Path(values[0])


def capture_manifest(attempt, root, directory):
    if attempt.get("archive"):
        check_receipt(attempt["archive"])
        return
    require(
        not attempt.get("summary") and not attempt.get("import_log"),
        "capture manifest receipt missing",
    )
    files = [receipt(path) for path in sorted(root.rglob("*")) if path.is_file()]
    require(files, "no captured artifacts")
    manifest = directory / "capture-manifest.json"
    manifest.write_text(json.dumps({"output": str(root), "files": files}, indent=2))
    attempt["archive"] = receipt(manifest)


def has_capture_files(root):
    return root.exists() and any(path.is_file() for path in root.rglob("*"))


def validate_failure(attempt, log):
    root = output_path(attempt)
    require(
        not attempt.get("archive") and not has_capture_files(root),
        "partial/published output needs review; do not discard or recollect",
    )


def comparison_identity(plan, attempt):
    variant = attempt.get("variant")
    if variant is None:
        identity = attempt.get("comparison_identity")
        require(
            identity in plan["identities"].values(), "comparison identity not frozen"
        )
    else:
        require(variant in plan["identities"], "capture variant not frozen")
        identity = plan["identities"][variant]
    require(
        attempt.get("comparison_identity") == identity,
        "capture comparison identity changed",
    )
    return identity


def validate_device_evidence(attempt, plan):
    import device_context

    keys = ("device_binding", "environment", "physical_device", "logical_device")
    require(
        all(attempt.get(k) == plan.get(k) for k in keys),
        "attempt device binding differs from plan",
    )
    binding = device_context.check_receipt(attempt["device_binding_file"])
    require(
        json.loads(binding.read_text()) == device_context.for_plan(plan),
        "capture device binding changed",
    )


def publication_evidence(attempt, archive, summary, import_log, plan):
    case = plan.get("effect_case_id")
    require(
        isinstance(case, str)
        and case.strip()
        and attempt.get("effect_case_id") == case,
        "capture case differs from plan",
    )
    identity = comparison_identity(plan, attempt)
    check_command(attempt["command"], identity, plan)
    require(
        attempt.get("returncode") == 0 and attempt.get("protocol") == plan["protocol"],
        "capture returncode/protocol differs from plan",
    )
    check_receipt(attempt["run_log"])
    require(
        receipt(archive) == attempt["archive"]
        and receipt(summary) == attempt["summary"],
        "capture manifest/selected summary receipt changed",
    )
    require(
        Path(attempt["import_log"]["path"]).read_text() == import_log,
        "extraction text differs from its receipt",
    )
    validate_device_evidence(attempt, plan)
    manifest = json.loads(Path(archive).read_text())
    require(
        manifest["output"] == str(output_path(attempt)) and manifest["files"],
        "capture manifest mismatch",
    )
    for item in manifest["files"]:
        check_receipt(item)
    document = json.loads(Path(summary).read_text())
    require(
        document.get("target_process") == attempt.get("target_process")
        and document.get("capture_output") == manifest["output"]
        and document.get("extraction") == attempt["import_log"],
        "selected capture identity changed",
    )
    return identity, document, manifest


def bound_capture(evidence, validate_publication):
    import device_context

    plan = json.loads(device_context.check_receipt(evidence["plan"]).read_text())
    attempt = json.loads(device_context.check_receipt(evidence["attempt"]).read_text())
    require(attempt.get("status") == "valid", "report attempt is not validated")
    data = validate_publication(
        attempt,
        Path(attempt["archive"]["path"]),
        Path(attempt["summary"]["path"]),
        "",
        Path(attempt["import_log"]["path"]).read_text(),
        plan,
    )
    return plan, attempt, data


def run_capture(argv, cwd, environment, log_path):
    with log_path.open("w") as stream:
        code = subprocess.run(
            argv,
            cwd=cwd,
            env=environment,
            stdout=stream,
            stderr=subprocess.STDOUT,
        ).returncode
    return code


def collect_attempt(plan, identity, slot, attempt_dir, context=None):
    import capture_history
    import device_context
    import report_contract

    begin = time.monotonic()
    adapter = report_contract.backend(plan)
    adapter.validate_measurement(plan)
    comparison_identity(plan, {**slot, "comparison_identity": identity})
    check_receipt(plan["tool"])
    environment = device_context.launch_environment(plan)
    device_context.verify_live(plan, environment)
    root = attempt_dir / "output"
    root.mkdir()
    binding_receipt = device_context.write_binding(plan, root)
    argv = adapter.command(plan, identity, root)
    log_path = attempt_dir / "run.log"
    started = now()
    timer = time.monotonic()
    account(prepare_seconds=timer - begin, capture_count=1)
    try:
        code = run_capture(argv, identity["cwd"], environment, log_path)
    finally:
        returned = time.monotonic()
        account(capture_seconds=returned - timer)
    attempt = {
        "schema_version": 1,
        **slot,
        "protocol": plan["protocol"],
        "physical_device": plan["physical_device"],
        "logical_device": plan["logical_device"],
        "environment": plan["environment"],
        "command": argv,
        "returncode": code,
        "started_at": started,
        "capture_ended_at": now(),
        "status": "needs_review",
        "run_log": receipt(log_path),
        "comparison_identity": identity,
        "effect_case_id": plan["effect_case_id"],
        "device_binding": plan["device_binding"],
        "device_binding_file": binding_receipt,
    }
    try:
        captured = has_capture_files(root)
        if code or not captured:
            if not captured:
                attempt["status"] = "failed"
            raise ValueError("profiler exited unsuccessfully or produced no output")
        attempt["target_process"] = receipt(device_context.paths(root)[1])
        adapter.extract_attempt(plan, identity, attempt, attempt_dir)
        attempt["status"] = "valid"
    except (OSError, ValueError, KeyError) as error:
        attempt["error"] = str(error)
    attempt["ended_at"] = now()
    end = time.monotonic()
    attempt.update(
        prepare_seconds=timer - begin,
        capture_seconds=returned - timer,
        parse_seconds=end - returned,
        tool_elapsed_seconds=end - timer,
        wall_seconds=end - begin,
    )
    account(parse_seconds=end - returned, tool_elapsed_seconds=end - timer)
    capture_history.remember_attempt(plan, attempt)
    return attempt


def recover_attempt(plan, identity, attempt, directory):
    import report_contract

    adapter = report_contract.backend(plan)
    attempt = dict(attempt)
    if attempt.get("status") != "valid":
        # Original elapsed values stay in the retained recovery history.
        for field in (
            "prepare_seconds",
            "capture_seconds",
            "parse_seconds",
            "tool_elapsed_seconds",
            "wall_seconds",
        ):
            attempt.pop(field, None)
    attempt["status"] = "needs_review"
    try:
        require(
            attempt.get("device_binding") == plan.get("device_binding")
            and attempt.get("device_binding") is not None,
            "device binding missing/changed; old captures remain diagnostic-only",
        )
        require(
            attempt.get("environment") == plan.get("environment")
            and attempt.get("physical_device") == plan.get("physical_device")
            and attempt.get("logical_device") == plan.get("logical_device"),
            "attempt device identity differs from plan",
        )
        check_command(attempt["command"], identity, plan)
        check_receipt(attempt["run_log"])
        if not attempt.get("archive") and not has_capture_files(output_path(attempt)):
            attempt.update(status="failed", error="profiler produced no captured files")
            return attempt
        require(attempt["returncode"] == 0, "capture did not exit successfully")
        adapter.extract_attempt(plan, identity, attempt, directory)
        attempt["status"] = "valid"
        attempt.pop("error", None)
    except (OSError, ValueError, KeyError) as error:
        attempt["error"] = str(error)
    return attempt


def measurements(records, binding=None, *, task_ids=False):
    return [
        {
            "kernel": r["op_name"],
            "device": r["device_id"],
            "pid": r["pid"],
            **(
                {"stream_id": r["stream_id"], "task_id": r["task_id"]}
                if task_ids
                else {}
            ),
            "duration_us": r["duration_us"],
            "evidence": r["source"],
            "line": r["line"],
            **(
                {
                    "application_device": binding["application_device"],
                    "physical_device": binding["physical_device"],
                    "device_namespace": "physical",
                }
                if binding
                else {}
            ),
        }
        for r in records
    ]


def add_brief_option(inspect, report):
    for action in (inspect, report):
        action.add_argument(
            "--brief",
            action="store_true",
            help="show names, counts and device time on stdout",
        )
