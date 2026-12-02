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

"""Offline Ascend PMU & Top-Down bottleneck analyzer (Python stdlib only).

Parses msOpProf output directories (e.g. OPPROF_* containing OpBasicInfo.csv,
PipeUtilization.csv, and optional Memory/MemoryUB/L2Cache/ArithmeticUtilization/
ResourceConflictRatio/Occupancy/Roofline CSVs), npu-compute unpacked directories
(summary.jsonl + JSON section reports), or standalone op_summary CSVs.

Outputs structured Top-Down bottleneck triage (SOL, traffic amplification,
core imbalance, low-SOL stall/idle classification, Tier-2 escalation hints,
and strategy-name-free query_evidence for AOA query.json).
"""

import argparse
import csv
import hashlib
import json
import logging
import math
import statistics
import sys
from pathlib import Path
from typing import NamedTuple
from analyze_pmu_markdown import format_compare_markdown, format_markdown

SCHEMA_VERSION = 1

# msOpProf BW columns use GiB/s (1024^3 B/s), so bytes = time_us * GiB/s * this factor.
GIB_PER_US = (1024.0**3) * 1e-6

# Optional conservative defaults for Ascend950DT if caller does not supply --hardware.
# Note: hardware ceilings are only used when explicitly supplied or requested;
# without them, SOL% from theoretical bytes/flops stays null rather than fabricated.

LOG = logging.getLogger(__name__)


def configure_output() -> None:
    """Route CLI payloads to stdout and keep the encoding stable on Windows."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(message)s")


def emit_payload(text: str) -> None:
    """Write a CLI payload (JSON or markdown) to stdout without extra formatting."""
    LOG.info("%s", text)


def _stderr_logger() -> logging.Logger:
    logger = logging.getLogger(__name__ + ".errors")
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    return logger


def emit_error(message: str) -> None:
    """Write a machine-readable error line to stderr."""
    _stderr_logger().info("%s", message)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_float(val):
    if val is None:
        return None
    s = str(val).strip().rstrip("%")
    if not s or s.upper() in ("NA", "N/A", "NONE", "NULL", "-"):
        return None
    try:
        v = float(s)
        return v if math.isfinite(v) else None
    except ValueError:
        return None


def norm_key(key: str) -> str:
    return "".join(ch.lower() if ch.isalnum() else "_" for ch in key.strip()).strip("_")


def _clean_csv_row(raw):
    cleaned = {}
    for key, value in raw.items():
        if key is None or not key.strip():
            continue
        cleaned[key.strip()] = value.strip() if isinstance(value, str) else value
    return cleaned


def read_csv_rows(path: Path):
    rows = []
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        for raw in csv.DictReader(fh):
            cleaned = _clean_csv_row(raw)
            if cleaned:
                rows.append(cleaned)
    return rows


def find_file_case_insensitive(root: Path, candidates):
    lower_map = {p.name.lower(): p for p in root.iterdir() if p.is_file()}
    for name in candidates:
        hit = lower_map.get(name.lower())
        if hit:
            return hit
    return None


def pick_col(row: dict, aliases):
    norm_row = {norm_key(k): v for k, v in row.items()}
    for alias in aliases:
        nk = norm_key(alias)
        if nk in norm_row:
            val = parse_float(norm_row[nk])
            if val is not None:
                return val
    return None


def pick_str(row: dict, aliases):
    norm_row = {norm_key(k): v for k, v in row.items()}
    for alias in aliases:
        nk = norm_key(alias)
        if nk in norm_row and norm_row[nk]:
            return str(norm_row[nk]).strip()
    return None


def stats_summary(values):
    clean = [v for v in values if v is not None and math.isfinite(v)]
    if not clean:
        return None
    mean_v = statistics.fmean(clean)
    med_v = statistics.median(clean)
    max_v = max(clean)
    min_v = min(clean)
    return {
        "count": len(clean),
        "min": round(min_v, 6),
        "median": round(med_v, 6),
        "mean": round(mean_v, 6),
        "max": round(max_v, 6),
        "imbalance_max_over_mean": round(max_v / mean_v, 4) if mean_v > 0 else None,
    }


_MSOPPROF_FILE_SPECS = (
    ("OpBasicInfo", ("OpBasicInfo.csv",)),
    ("PipeUtilization", ("PipeUtilization.csv",)),
    ("Memory", ("Memory.csv", "MemoryWorkload.csv")),
    ("MemoryL0", ("MemoryL0.csv",)),
    ("MemoryUB", ("MemoryUB.csv",)),
    ("L2Cache", ("L2Cache.csv", "MemoryL2Cache.csv")),
    ("ArithmeticUtilization", ("ArithmeticUtilization.csv", "ComputeWorkload.csv")),
    ("ResourceConflictRatio", ("ResourceConflictRatio.csv",)),
    ("Occupancy", ("Occupancy.csv",)),
    ("Roofline", ("Roofline.csv",)),
)


def _discover_msopprof_files(report_dir: Path):
    """Map every msOpProf report label to the file actually present on disk."""
    return {
        label: find_file_case_insensitive(report_dir, list(aliases))
        for label, aliases in _MSOPPROF_FILE_SPECS
    }


def _track_msopprof_files(found):
    """Build the provenance block (path + sha256) for every file that was used."""
    files_used = {}
    for label, path in found.items():
        if path:
            files_used[label] = {"path": str(path), "sha256": sha256_file(path)}
    return files_used


def _parse_msopprof_identity(basic_csv):
    identity = {"source_format": "msopprof"}
    if not basic_csv:
        return identity
    basic_rows = read_csv_rows(basic_csv)
    if not basic_rows:
        return identity
    row = basic_rows[0]
    identity.update(
        {
            "op_name": pick_str(row, ["Op Name", "op_name", "Kernel Name"]),
            "op_type": pick_str(row, ["Op Type", "op_type"]),
            "task_duration_us": pick_col(
                row, ["Task Duration(us)", "task_duration_us"]
            ),
            "block_dim": parse_float(pick_str(row, ["Block Dim", "block_dim"])),
            "mix_block_dim": parse_float(
                pick_str(row, ["Mix Block Dim", "mix_block_dim"])
            ),
            "device_id": pick_str(row, ["Device Id", "device_id"]),
            "pid": pick_str(row, ["Pid", "pid"]),
            "current_freq_mhz": pick_col(row, ["Current Freq", "current_freq"]),
            "rated_freq_mhz": pick_col(row, ["Rated Freq", "rated_freq"]),
        }
    )
    return identity


def parse_msopprof_dir(report_dir: Path):
    files = _discover_msopprof_files(report_dir)
    if not files["OpBasicInfo"] and not files["PipeUtilization"]:
        return None
    files_used = _track_msopprof_files(files)
    identity = _parse_msopprof_identity(files["OpBasicInfo"])
    domains, pipe_bytes = _parse_pipe_domains(files["PipeUtilization"])
    task_us = identity.get("task_duration_us")
    return {
        "identity": identity,
        "files": files_used,
        "domains": domains,
        "extra": _parse_msopprof_extra(files, task_us, pipe_bytes),
    }


_AIC_PIPE_SPECS = (
    ("cube", ("aic_cube_ratio", "mac_ratio")),
    ("scalar", ("aic_scalar_ratio", "scalar_ratio")),
    ("mte1", ("aic_mte1_ratio", "mte1_ratio")),
    ("mte2", ("aic_mte2_ratio", "mte2_ratio")),
    ("mte3", ("aic_mte3_ratio", "mte3_ratio")),
    ("fixpipe", ("aic_fixpipe_ratio", "fixpipe_ratio")),
)

_AIC_BW_SPECS = (
    ("mte1_active_bw_gbs", ("aic_mte1_active_bw(GB/s)",)),
    ("mte2_active_bw_gbs", ("aic_mte2_active_bw(GB/s)",)),
    ("mte3_active_bw_gbs", ("aic_mte3_active_bw(GB/s)",)),
    ("fixpipe_active_bw_gbs", ("aic_fixpipe_active_bw(GB/s)",)),
)

_AIV_PIPE_SPECS = (
    ("vector", ("aiv_vec_ratio", "vec_ratio")),
    ("scalar", ("aiv_scalar_ratio", "scalar_ratio")),
    ("mte2", ("aiv_mte2_ratio", "mte2_ratio")),
    ("mte3", ("aiv_mte3_ratio", "mte3_ratio")),
)

_AIV_BW_SPECS = (
    ("mte2_active_bw_gbs", ("aiv_mte2_active_bw(GB/s)",)),
    ("mte3_active_bw_gbs", ("aiv_mte3_active_bw(GB/s)",)),
)

_AIC_PIPE_SUM_COLUMNS = (
    "aic_cube_ratio",
    "aic_scalar_ratio",
    "aic_mte1_ratio",
    "aic_mte2_ratio",
    "aic_mte3_ratio",
    "aic_fixpipe_ratio",
)

_AIV_PIPE_SUM_COLUMNS = (
    "aiv_vec_ratio",
    "aiv_scalar_ratio",
    "aiv_mte2_ratio",
    "aiv_mte3_ratio",
)


def _stat_by_aliases(rows, aliases):
    return stats_summary([pick_col(row, list(aliases)) for row in rows])


def _stats_map(rows, specs):
    """Compute per-key statistics and drop keys that were absent from the report."""
    values = {name: _stat_by_aliases(rows, aliases) for name, aliases in specs}
    return {name: stat for name, stat in values.items() if stat is not None}


def _pipe_ratio_sums(rows, columns):
    sums = []
    for row in rows:
        values = [pick_col(row, [column]) for column in columns]
        values = [value for value in values if value is not None]
        if values:
            sums.append(sum(values))
    return sums


def _is_unclassified_pipe_row(sub_block, has_aic, has_aiv):
    if "cube" in sub_block or "vec" in sub_block:
        return False
    return has_aic and has_aiv


def _split_pipe_rows(pipe_rows):
    """Split PipeUtilization rows into the AIC and AIV row sets."""
    aic_rows = []
    aiv_rows = []
    for row in pipe_rows:
        sub = (pick_str(row, ["sub_block_id", "Sub Block Id"]) or "").lower()
        has_aic = pick_col(row, ["aic_time(us)", "aic_total_cycles"]) is not None
        has_aiv = pick_col(row, ["aiv_time(us)", "aiv_total_cycles"]) is not None
        if "cube" in sub or (has_aic and not has_aiv):
            aic_rows.append(row)
        if "vec" in sub or (has_aiv and not has_aic):
            aiv_rows.append(row)
        if _is_unclassified_pipe_row(sub, has_aic, has_aiv):
            aic_rows.append(row)
            aiv_rows.append(row)
    return aic_rows, aiv_rows


def _is_valid_pipe_product(time_us, bw_gbs):
    if time_us is None or bw_gbs is None:
        return False
    return time_us >= 0 and bw_gbs >= 0


def _sum_active_pipe_bytes(rows, time_cols, bw_cols):
    total = 0.0
    found = False
    for row in rows:
        time_us = pick_col(row, time_cols)
        bw_gbs = pick_col(row, bw_cols)
        if _is_valid_pipe_product(time_us, bw_gbs):
            total += time_us * bw_gbs * GIB_PER_US
            found = True
    return round(total, 2) if found else None


def _build_pipe_domain(dname, rows, pipe_specs, bw_specs, sum_columns):
    return {
        "time_us": _stat_by_aliases(rows, (f"{dname}_time(us)",)),
        "icache_miss_rate": _stat_by_aliases(rows, (f"{dname}_icache_miss_rate",)),
        "pipe_ratios": _stats_map(rows, pipe_specs),
        "pipe_ratio_sum": stats_summary(_pipe_ratio_sums(rows, sum_columns)),
        "active_bw_gbs": _stats_map(rows, bw_specs),
    }


def _parse_pipe_domains(pipe_csv):
    """Parse PipeUtilization.csv into per-domain pipe ratios and pipe byte totals."""
    domains = {}
    pipe_bytes = {}
    if not pipe_csv:
        return domains, pipe_bytes
    aic_rows, aiv_rows = _split_pipe_rows(read_csv_rows(pipe_csv))

    if aic_rows:
        mte1_b = _sum_active_pipe_bytes(
            aic_rows, ("aic_mte1_time(us)",), ("aic_mte1_active_bw(GB/s)",)
        )
        fix_b = _sum_active_pipe_bytes(
            aic_rows, ("aic_fixpipe_time(us)",), ("aic_fixpipe_active_bw(GB/s)",)
        )
        if mte1_b is not None:
            pipe_bytes["mte1_pipe_bytes"] = mte1_b
        if fix_b is not None:
            pipe_bytes["fixpipe_total_bytes"] = fix_b
        domains["aic"] = _build_pipe_domain(
            "aic", aic_rows, _AIC_PIPE_SPECS, _AIC_BW_SPECS, _AIC_PIPE_SUM_COLUMNS
        )

    if aiv_rows:
        domains["aiv"] = _build_pipe_domain(
            "aiv", aiv_rows, _AIV_PIPE_SPECS, _AIV_BW_SPECS, _AIV_PIPE_SUM_COLUMNS
        )

    return domains, pipe_bytes


_L2_SPLIT_RATE_SPECS = (
    (
        "aic_read_hit_rate",
        ("aic_read_hit_rate(%)", "aic_l2_read_hit_rate"),
        (
            "aic_read_close_hit",
            "aic_read_close_miss",
            "aic_read_far_hit",
            "aic_read_far_miss",
        ),
    ),
    (
        "aic_write_hit_rate",
        ("aic_write_hit_rate(%)", "aic_l2_write_hit_rate"),
        (
            "aic_write_close_hit",
            "aic_write_close_miss",
            "aic_write_far_hit",
            "aic_write_far_miss",
        ),
    ),
    (
        "aiv_read_hit_rate",
        ("aiv_read_hit_rate(%)", "aiv_l2_read_hit_rate"),
        (
            "aiv_read_close_hit",
            "aiv_read_close_miss",
            "aiv_read_far_hit",
            "aiv_read_far_miss",
        ),
    ),
    (
        "aiv_write_hit_rate",
        ("aiv_write_hit_rate(%)", "aiv_l2_write_hit_rate"),
        (
            "aiv_write_close_hit",
            "aiv_write_close_miss",
            "aiv_write_far_hit",
            "aiv_write_far_miss",
        ),
    ),
)


def _requests_are_idle(row, req_aliases):
    """True when the row exposes request counters and all of them are zero."""
    requests = [pick_col(row, [alias]) for alias in req_aliases]
    present = [value for value in requests if value is not None]
    return bool(present) and sum(present) <= 0


def _l2_rate_if_active(rows, rate_aliases, req_aliases):
    values = []
    for row in rows:
        rate = pick_col(row, rate_aliases)
        if rate is None:
            continue
        if req_aliases and _requests_are_idle(row, req_aliases):
            continue
        values.append(rate)
    return stats_summary(values)


def _parse_l2_cache(l2_csv):
    rows = read_csv_rows(l2_csv)
    split_rates = {
        name: _l2_rate_if_active(rows, rate_aliases, req_aliases)
        for name, rate_aliases, req_aliases in _L2_SPLIT_RATE_SPECS
    }
    values = {
        "overall_hit_rate": _stat_by_aliases(
            rows, ("l2_cache_hit_rate", "cache_hit_rate", "hit_rate")
        ),
        "read_hit_rate": _stat_by_aliases(
            rows, ("read_cache_hit_rate", "l2_read_hit_rate", "read_hit_rate")
        ),
        "write_hit_rate": _stat_by_aliases(
            rows, ("write_cache_hit_rate", "l2_write_hit_rate", "write_hit_rate")
        ),
        "aic_read_hit_rate": split_rates["aic_read_hit_rate"],
        "aic_write_hit_rate": split_rates["aic_write_hit_rate"],
        "aiv_read_hit_rate": split_rates["aiv_read_hit_rate"],
        "aiv_write_hit_rate": split_rates["aiv_write_hit_rate"],
    }
    return {key: stat for key, stat in values.items() if stat is not None}


_RESOURCE_CONFLICT_SPECS = (
    (
        "aic_bank_group_conflict",
        (
            "aic_bankgroup_conflict_ratio",
            "bank_conflict_ratio",
            "vec_bankgroup_cflt_ratio",
        ),
    ),
    (
        "aiv_bank_group_conflict",
        (
            "aiv_vec_bankgroup_cflt_ratio",
            "aiv_bank_conflict_ratio",
            "vec_bank_cflt_ratio",
        ),
    ),
    ("aiv_bank_conflict", ("aiv_vec_bank_cflt_ratio", "ub_bank_conflict_ratio")),
    (
        "aiv_resc_conflict",
        (
            "aiv_vec_resc_cflt_ratio",
            "vec_resc_cflt_ratio",
            "resource_conflict_ratio",
        ),
    ),
    ("aiv_vec_ldu_conflict", ("aiv_vec_ldu_cflt_ratio",)),
    ("aiv_vec_stu_conflict", ("aiv_vec_stu_cflt_ratio",)),
    ("aiv_vec_sfu_conflict", ("aiv_vec_sfu_cflt_ratio",)),
)

_PIPE_WAIT_SPECS = (
    ("aic_cube_wait_ratio", ("aic_cube_wait_ratio",)),
    ("aic_mte1_wait_ratio", ("aic_mte1_wait_ratio",)),
    ("aic_mte2_wait_ratio", ("aic_mte2_wait_ratio",)),
    ("aic_mte3_wait_ratio", ("aic_mte3_wait_ratio",)),
    ("aiv_vec_wait_ratio", ("aiv_vec_wait_ratio",)),
    ("aiv_mte2_wait_ratio", ("aiv_mte2_wait_ratio",)),
    ("aiv_mte3_wait_ratio", ("aiv_mte3_wait_ratio",)),
)


def _parse_resource_conflict(conflict_csv):
    """Parse bank/resource conflict counters and hardware pipe wait counters."""
    rows = read_csv_rows(conflict_csv)
    return _stats_map(rows, _RESOURCE_CONFLICT_SPECS), _stats_map(
        rows, _PIPE_WAIT_SPECS
    )


_MEMORY_BW_STATS_SPECS = (
    ("gm_bw_gbs", ("gm_bw(GB/s)", "hbm_bw(GB/s)", "main_memory_bw(GB/s)")),
    ("aiv_main_mem_read_bw_gbs", ("aiv_main_mem_read_bw(GB/s)",)),
    ("aiv_main_mem_write_bw_gbs", ("aiv_main_mem_write_bw(GB/s)",)),
    ("aic_main_mem_read_bw_gbs", ("aic_main_mem_read_bw(GB/s)",)),
    ("aic_main_mem_write_bw_gbs", ("aic_main_mem_write_bw(GB/s)",)),
    ("aic_l1_read_bw_gbs", ("aic_l1_read_bw(GB/s)",)),
    ("aic_l1_write_bw_gbs", ("aic_l1_write_bw(GB/s)",)),
    ("gm_to_ub_bw_usage_pct", ("GM_to_UB_bw_usage_rate(%)",)),
    ("ub_to_gm_bw_usage_pct", ("UB_to_GM_bw_usage_rate(%)",)),
    ("gm_to_l1_bw_usage_pct", ("GM_to_L1_bw_usage_rate(%)",)),
    ("l0c_to_l1_bw_usage_pct", ("L0C_to_L1_bw_usage_rate(%)",)),
    ("l0c_to_gm_bw_usage_pct", ("L0C_to_GM_bw_usage_rate(%)",)),
)

_GM_READ_KB_ALIASES = (
    "gm_read_datas(KB)",
    "read_main_memory_datas(KB)",
    "aic_read_main_memory_datas(KB)",
    "aiv_read_main_memory_datas(KB)",
)

_GM_WRITE_KB_ALIASES = (
    "gm_write_datas(KB)",
    "write_main_memory_datas(KB)",
    "aic_write_main_memory_datas(KB)",
    "aiv_write_main_memory_datas(KB)",
)

# (hierarchy key, unit of the source column, column aliases)
_MEMORY_PATH_BYTE_SPECS = (
    ("gm_to_l1_bytes", "kb", ("GM_to_L1_datas(KB)",)),
    ("gm_to_ub_bytes", "kb", ("GM_to_UB_datas(KB)",)),
    ("ub_to_gm_bytes", "kb", ("UB_to_GM_datas(KB)",)),
    ("l0c_to_l1_bytes", "kb", ("L0C_to_L1_datas(KB)",)),
    ("l0c_to_gm_bytes", "kb", ("L0C_to_GM_datas(KB)",)),
    ("l1_read_bytes", "bw", ("aic_l1_read_bw(GB/s)",)),
    ("l1_write_bytes", "bw", ("aic_l1_write_bw(GB/s)",)),
)


def _sum_kb_column(rows, aliases):
    total = 0.0
    found = False
    for row in rows:
        value = pick_col(row, list(aliases))
        if value is not None:
            total += value * 1024.0
            found = True
    return round(total, 2) if found else None


def _sum_bw_bytes(rows, bw_aliases, fallback_time_aliases, task_duration):
    """Integrate active bandwidth over the task duration (or a per-row fallback time)."""
    total = 0.0
    found = False
    for row in rows:
        bw_gbs = pick_col(row, bw_aliases)
        if bw_gbs is None:
            continue
        time_us = (
            task_duration
            if (task_duration and task_duration > 0)
            else pick_col(row, fallback_time_aliases)
        )
        if time_us is not None and time_us > 0:
            total += bw_gbs * time_us * GIB_PER_US
            found = True
    return round(total, 2) if found else None


def _sum_scaled(values, scale):
    total = 0.0
    found = False
    for value in values:
        if value is not None:
            total += value * scale
            found = True
    return total, found


def _measured_gm_totals(rows):
    """Sum GM read/write bytes across all counters exposed by the Memory report."""
    read_kb = [pick_col(row, list(_GM_READ_KB_ALIASES)) for row in rows]
    write_kb = [pick_col(row, list(_GM_WRITE_KB_ALIASES)) for row in rows]
    read_b = [pick_col(row, ["gm_read_bytes", "hbm_read_bytes"]) for row in rows]
    write_b = [pick_col(row, ["gm_write_bytes", "hbm_write_bytes"]) for row in rows]
    read_kb_total, read_kb_found = _sum_scaled(read_kb, 1024.0)
    write_kb_total, write_kb_found = _sum_scaled(write_kb, 1024.0)
    read_b_total, read_b_found = _sum_scaled(read_b, 1.0)
    write_b_total, write_b_found = _sum_scaled(write_b, 1.0)
    read_bytes = read_kb_total + read_b_total
    write_bytes = write_kb_total + write_b_total
    return {
        "read_bytes": read_bytes,
        "write_bytes": write_bytes,
        "total_bytes": read_bytes + write_bytes,
        "has_data": read_kb_found or write_kb_found or read_b_found or write_b_found,
    }


def _memory_stats(rows, totals):
    has_data = totals["has_data"]
    stats = {
        "measured_gm_total_bytes": round(totals["total_bytes"], 2)
        if has_data
        else None,
        "measured_gm_read_bytes": round(totals["read_bytes"], 2) if has_data else None,
        "measured_gm_write_bytes": round(totals["write_bytes"], 2)
        if has_data
        else None,
    }
    for name, aliases in _MEMORY_BW_STATS_SPECS:
        stats[name] = _stat_by_aliases(rows, aliases)
    return stats


def _memory_hierarchy(rows, totals, task_us):
    hierarchy = {}
    if totals["has_data"]:
        hierarchy["gm_total_bytes"] = round(totals["total_bytes"], 2)
        hierarchy["gm_read_bytes"] = round(totals["read_bytes"], 2)
        hierarchy["gm_write_bytes"] = round(totals["write_bytes"], 2)
    for key, unit, aliases in _MEMORY_PATH_BYTE_SPECS:
        if unit == "kb":
            value = _sum_kb_column(rows, aliases)
        else:
            value = _sum_bw_bytes(rows, aliases, ("aic_time(us)",), task_us)
        if value is not None:
            hierarchy[key] = value
    return hierarchy


def _parse_memory(mem_csv, task_us):
    rows = read_csv_rows(mem_csv)
    totals = _measured_gm_totals(rows)
    return _memory_stats(rows, totals), _memory_hierarchy(rows, totals, task_us)


_MEMORY_L0_STATS_SPECS = (
    ("l0a_read_bw_gbs", ("aic_l0a_read_bw(GB/s)",)),
    ("l0a_write_bw_gbs", ("aic_l0a_write_bw(GB/s)",)),
    ("l0b_read_bw_gbs", ("aic_l0b_read_bw(GB/s)",)),
    ("l0b_write_bw_gbs", ("aic_l0b_write_bw(GB/s)",)),
    ("l0c_read_bw_cube_gbs", ("aic_l0c_read_bw_cube(GB/s)",)),
    ("l0c_write_bw_cube_gbs", ("aic_l0c_write_bw_cube(GB/s)",)),
)

_UB_VECTOR_READ_ALIASES = (
    "aiv_ub_read_bw_vector(GB/s)",
    "aiv_ub_read_bw(GB/s)",
    "ub_read_bw(GB/s)",
)

_UB_VECTOR_WRITE_ALIASES = (
    "aiv_ub_write_bw_vector(GB/s)",
    "aiv_ub_write_bw(GB/s)",
    "ub_write_bw(GB/s)",
)

_MEMORY_UB_STATS_SPECS = (
    ("ub_read_bw_vector_gbs", _UB_VECTOR_READ_ALIASES),
    ("ub_write_bw_vector_gbs", _UB_VECTOR_WRITE_ALIASES),
    ("ub_read_bw_gm_gbs", ("aiv_ub_read_bw_gm(GB/s)",)),
    ("ub_write_bw_gm_gbs", ("aiv_ub_write_bw_gm(GB/s)",)),
)

# (reuse ratio key, read-side hierarchy key, write-side hierarchy key)
_REUSE_RATIO_SPECS = (
    ("l1_reuse_l1_to_l0_over_gm_to_l1", "l1_to_l0_total_bytes", "gm_to_l1_bytes"),
    ("l0a_reuse_read_over_write", "l0a_to_cube_bytes", "l1_to_l0a_bytes"),
    ("l0b_reuse_read_over_write", "l0b_to_cube_bytes", "l1_to_l0b_bytes"),
)


def _sum_aic_bw_bytes(rows, aliases, task_us):
    return _sum_bw_bytes(rows, aliases, ("aic_time(us)",), task_us)


def _sum_aiv_bw_bytes(rows, aliases, task_us):
    return _sum_bw_bytes(rows, aliases, ("aiv_time(us)",), task_us)


def _parse_memory_l0(mem_l0_csv, task_us):
    """Parse the L1<->L0A/L0B/L0C traffic counters of the cube pipeline."""
    rows = read_csv_rows(mem_l0_csv)
    stats = _stats_map(rows, _MEMORY_L0_STATS_SPECS)
    l1_to_l0a_b = _sum_aic_bw_bytes(rows, ("aic_l0a_write_bw(GB/s)",), task_us)
    l1_to_l0b_b = _sum_aic_bw_bytes(rows, ("aic_l0b_write_bw(GB/s)",), task_us)
    l0a_to_cube_b = _sum_aic_bw_bytes(rows, ("aic_l0a_read_bw(GB/s)",), task_us)
    l0b_to_cube_b = _sum_aic_bw_bytes(rows, ("aic_l0b_read_bw(GB/s)",), task_us)
    l0c_read_cube_b = _sum_aic_bw_bytes(rows, ("aic_l0c_read_bw_cube(GB/s)",), task_us)
    l0c_write_cube_b = _sum_aic_bw_bytes(
        rows, ("aic_l0c_write_bw_cube(GB/s)",), task_us
    )
    hierarchy = {}
    for key, value in (
        ("l1_to_l0a_bytes", l1_to_l0a_b),
        ("l1_to_l0b_bytes", l1_to_l0b_b),
        ("l0a_to_cube_bytes", l0a_to_cube_b),
        ("l0b_to_cube_bytes", l0b_to_cube_b),
        ("l0c_to_cube_bytes", l0c_read_cube_b),
        ("cube_to_l0c_bytes", l0c_write_cube_b),
    ):
        if value is not None:
            hierarchy[key] = value
    if l1_to_l0a_b is not None or l1_to_l0b_b is not None:
        hierarchy["l1_to_l0_total_bytes"] = round(
            (l1_to_l0a_b or 0.0) + (l1_to_l0b_b or 0.0), 2
        )
    return stats, hierarchy


def _parse_memory_ub(mem_ub_csv, task_us):
    """Parse the UB<->Vector traffic counters of the vector pipeline."""
    rows = read_csv_rows(mem_ub_csv)
    stats = {
        name: _stat_by_aliases(rows, aliases)
        for name, aliases in _MEMORY_UB_STATS_SPECS
    }
    ub_to_vec_b = _sum_aiv_bw_bytes(rows, _UB_VECTOR_READ_ALIASES, task_us)
    vec_to_ub_b = _sum_aiv_bw_bytes(rows, _UB_VECTOR_WRITE_ALIASES, task_us)
    hierarchy = {}
    if ub_to_vec_b is not None:
        hierarchy["ub_to_vector_bytes"] = ub_to_vec_b
    if vec_to_ub_b is not None:
        hierarchy["vector_to_ub_bytes"] = vec_to_ub_b
    if ub_to_vec_b is not None or vec_to_ub_b is not None:
        hierarchy["ub_vector_total_bytes"] = round(
            (ub_to_vec_b or 0.0) + (vec_to_ub_b or 0.0), 2
        )
    return stats, hierarchy


def _apply_pipe_bytes_crosscheck(hierarchy, pipe_bytes):
    """Cross-check / fill on-chip volumes from PipeUtilization active BW * pipe time."""
    has_mte1 = "mte1_pipe_bytes" in pipe_bytes
    if "l1_to_l0_total_bytes" not in hierarchy and has_mte1:
        hierarchy["l1_to_l0_total_bytes"] = pipe_bytes["mte1_pipe_bytes"]
    elif has_mte1:
        hierarchy["mte1_pipe_bytes"] = pipe_bytes["mte1_pipe_bytes"]

    if "fixpipe_total_bytes" not in pipe_bytes:
        return
    fix_tot = pipe_bytes["fixpipe_total_bytes"]
    hierarchy["fixpipe_total_bytes"] = fix_tot
    l0c_known = (hierarchy.get("l0c_to_gm_bytes") or 0.0) + (
        hierarchy.get("l0c_to_l1_bytes") or 0.0
    )
    inferred_ub = max(0.0, fix_tot - l0c_known)
    if inferred_ub > 0:
        hierarchy["l0c_to_ub_inferred_bytes"] = round(inferred_ub, 2)


def _compute_reuse_ratios(hierarchy):
    """Compute reuse ratios across the memory hierarchy levels."""
    reuse = {}
    for name, numerator_key, denominator_key in _REUSE_RATIO_SPECS:
        numerator = hierarchy.get(numerator_key)
        denominator = hierarchy.get(denominator_key)
        if numerator and denominator and denominator > 0:
            reuse[name] = round(numerator / denominator, 3)
    return reuse


def _attach_hierarchy(extra, hierarchy):
    if not hierarchy:
        return
    reuse = _compute_reuse_ratios(hierarchy)
    if reuse:
        hierarchy["reuse_ratios"] = reuse
    extra["memory_hierarchy"] = hierarchy


_ARITHMETIC_STATS_SPECS = (
    ("cube_fp_ratio", ("aic_cube_fp_ratio", "aic_mac_fp16_ratio", "mac_fp16_ratio")),
    ("cube_int_ratio", ("aic_cube_int_ratio", "aic_mac_int8_ratio", "mac_int8_ratio")),
    ("vec_vf_ratio", ("aiv_vec_vf_ratio",)),
    ("vec_sfu_ratio", ("aiv_vec_sfu_ratio",)),
    ("vec_simt_vf_ratio", ("aiv_vec_simt_vf_ratio",)),
    ("vec_fp32_ratio", ("aiv_vec_fp32_ratio", "vec_fp32_ratio")),
    ("vec_fp16_ratio", ("aiv_vec_fp16_ratio", "vec_fp16_ratio")),
    ("vec_int32_ratio", ("aiv_vec_int32_ratio", "vec_int32_ratio")),
    ("vec_misc_ratio", ("aiv_vec_misc_ratio", "vec_misc_ratio")),
)

_OCCUPANCY_ALIASES = (
    "occupancy",
    "achieved_occupancy",
    "aiv_occupancy",
    "aic_occupancy",
)


def _parse_arithmetic(arith_csv):
    return _stats_map(read_csv_rows(arith_csv), _ARITHMETIC_STATS_SPECS)


def _parse_occupancy(occ_csv):
    rows = read_csv_rows(occ_csv)
    return {"achieved": _stat_by_aliases(rows, _OCCUPANCY_ALIASES)}


def _parse_roofline(roof_csv):
    rows = read_csv_rows(roof_csv)
    if not rows:
        return None
    return rows[:8]


def _parse_msopprof_extra(files, task_us, pipe_bytes):
    """Collect every optional domain report into the `extra` block."""
    extra = {}
    if files["L2Cache"]:
        extra["l2_cache"] = _parse_l2_cache(files["L2Cache"])
    if files["ResourceConflictRatio"]:
        conflicts, waits = _parse_resource_conflict(files["ResourceConflictRatio"])
        extra["resource_conflict"] = conflicts
        extra["pipe_wait"] = waits

    hierarchy = {}
    if files["Memory"]:
        extra["memory"], mem_hierarchy = _parse_memory(files["Memory"], task_us)
        hierarchy.update(mem_hierarchy)
    if files["MemoryL0"]:
        extra["memory_l0"], l0_hierarchy = _parse_memory_l0(files["MemoryL0"], task_us)
        hierarchy.update(l0_hierarchy)
    if files["MemoryUB"]:
        extra["memory_ub"], ub_hierarchy = _parse_memory_ub(files["MemoryUB"], task_us)
        hierarchy.update(ub_hierarchy)
    _apply_pipe_bytes_crosscheck(hierarchy, pipe_bytes)
    _attach_hierarchy(extra, hierarchy)

    if files["ArithmeticUtilization"]:
        extra["arithmetic"] = _parse_arithmetic(files["ArithmeticUtilization"])
    if files["Occupancy"]:
        extra["occupancy"] = _parse_occupancy(files["Occupancy"])
    if files["Roofline"]:
        roofline = _parse_roofline(files["Roofline"])
        if roofline is not None:
            extra["roofline_raw"] = roofline
    return extra


def parse_npu_compute_dir(report_dir: Path):
    summary_jsonl = find_file_case_insensitive(report_dir, ["summary.jsonl"])
    if not summary_jsonl:
        return None
    files_used = {
        "summary": {"path": str(summary_jsonl), "sha256": sha256_file(summary_jsonl)}
    }
    records = []
    for line in summary_jsonl.read_text(
        encoding="utf-8", errors="replace"
    ).splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    if not records:
        return None
    first = records[0]
    identity = {
        "source_format": "npu-compute",
        "op_name": first.get("kernel_name")
        or first.get("op_name")
        or first.get("name"),
        "op_type": first.get("op_type"),
        "task_duration_us": parse_float(
            first.get("duration_us") or first.get("task_duration_us")
        ),
        "block_dim": parse_float(first.get("block_dim")),
        "device_id": str(first.get("device_id"))
        if first.get("device_id") is not None
        else None,
        "current_freq_mhz": parse_float(
            first.get("freq_mhz") or first.get("current_freq")
        ),
    }
    return {
        "identity": identity,
        "files": files_used,
        "domains": {},
        "extra": {"npu_compute_records": records[:8]},
    }


_OP_SUMMARY_NAME_ALIASES = ("Op Name", "OP Name", "Kernel Name")

_OP_SUMMARY_AIC_SPECS = (
    ("cube", ("aic_mac_ratio", "mac_ratio")),
    ("scalar", ("aic_scalar_ratio", "scalar_ratio")),
    ("mte1", ("aic_mte1_ratio", "mte1_ratio")),
    ("mte2", ("aic_mte2_ratio", "mte2_ratio")),
    ("mte3", ("aic_mte3_ratio", "mte3_ratio")),
    ("fixpipe", ("aic_fixpipe_ratio", "fixpipe_ratio")),
)

_OP_SUMMARY_AIV_SPECS = (
    ("vector", ("aiv_vec_ratio", "vec_ratio")),
    ("scalar", ("aiv_scalar_ratio",)),
    ("mte2", ("aiv_mte2_ratio",)),
    ("mte3", ("aiv_mte3_ratio",)),
)


def _filter_kernel_rows(rows, kernel_filter):
    if not kernel_filter:
        return rows
    matched = [
        row
        for row in rows
        if kernel_filter in (pick_str(row, _OP_SUMMARY_NAME_ALIASES) or "")
    ]
    return matched or rows


def _op_summary_identity(row):
    return {
        "source_format": "op_summary",
        "op_name": pick_str(row, _OP_SUMMARY_NAME_ALIASES),
        "op_type": pick_str(row, ["Op Type", "OP Type"]),
        "task_duration_us": pick_col(row, ["Task Duration(us)", "Task Duration (us)"]),
        "block_dim": pick_col(row, ["Block Dim"]),
        "mix_block_dim": pick_col(row, ["Mix Block Dim"]),
        "device_id": pick_str(row, ["Device_id", "Device Id"]),
    }


def _op_summary_domain(row, time_us, specs):
    picked = {name: pick_col(row, list(aliases)) for name, aliases in specs}
    return {
        "time_us": stats_summary([time_us]),
        "pipe_ratios": {
            name: stats_summary([value])
            for name, value in picked.items()
            if value is not None
        },
        "pipe_ratio_sum": None,
        "active_bw_gbs": {},
    }


def _op_summary_domains(row):
    domains = {}
    aic_time_us = pick_col(row, ["aicore_time(us)"])
    aiv_time_us = pick_col(row, ["aiv_time(us)"])
    if aic_time_us is not None:
        domains["aic"] = _op_summary_domain(row, aic_time_us, _OP_SUMMARY_AIC_SPECS)
    if aiv_time_us is not None:
        domains["aiv"] = _op_summary_domain(row, aiv_time_us, _OP_SUMMARY_AIV_SPECS)
    return domains


def parse_op_summary_csv(csv_path: Path, kernel_filter=None):
    rows = read_csv_rows(csv_path)
    if not rows:
        return None
    rows = _filter_kernel_rows(rows, kernel_filter)
    row = rows[0]
    return {
        "identity": _op_summary_identity(row),
        "files": {
            "op_summary": {"path": str(csv_path), "sha256": sha256_file(csv_path)}
        },
        "domains": _op_summary_domains(row),
        "extra": {},
    }


def normalize_rate(v):
    """Normalize percentage or 0..1 ratio into 0..1."""
    if v is None:
        return None
    return v / 100.0 if v > 1.0 else v


_SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}

# (metric label, memory-hierarchy key) used in the query handoff summary
_METRIC_HIERARCHY_LABELS = (
    ("GM", "gm_total_bytes"),
    ("L1->L0", "l1_to_l0_total_bytes"),
    ("FixPipe", "fixpipe_total_bytes"),
    ("UB<->Vec", "ub_vector_total_bytes"),
)

_MTE_PIPE_KEYS = ("mte1", "mte2", "mte3", "fixpipe")

_DEFAULT_PIPE_FILE = "PipeUtilization.csv"


def _new_flags():
    return {"upgrade_pipeline": False, "inspect_sass": False}


def _domain_time_fields(time_stat):
    if not time_stat:
        return None, None, None
    return time_stat["max"], time_stat["mean"], time_stat["imbalance_max_over_mean"]


def _domain_pipe_means(domain):
    return {
        name: stat["mean"]
        for name, stat in domain.get("pipe_ratios", {}).items()
        if stat
    }


def _domain_top_pipe(pipe_means):
    if not pipe_means:
        return None, None
    return max(pipe_means.items(), key=lambda item: item[1])


def _domain_pipe_sum(domain, pipe_means):
    if domain.get("pipe_ratio_sum"):
        return domain["pipe_ratio_sum"]["mean"]
    return sum(pipe_means.values()) if pipe_means else None


def _domain_icache(domain):
    if not domain.get("icache_miss_rate"):
        return None
    return domain["icache_miss_rate"]["mean"]


def _summarize_domain(domain):
    time_max, time_mean, imbalance = _domain_time_fields(domain.get("time_us"))
    pipe_means = _domain_pipe_means(domain)
    top_pipe = _domain_top_pipe(pipe_means)
    pipe_sum = _domain_pipe_sum(domain, pipe_means)
    icache = _domain_icache(domain)
    return {
        "time_us_mean": time_mean,
        "time_us_max": time_max,
        "imbalance_max_over_mean": imbalance,
        "top_pipe": top_pipe[0],
        "top_pipe_ratio": round(top_pipe[1], 4) if top_pipe[1] is not None else None,
        "pipe_ratios_mean": {k: round(v, 4) for k, v in pipe_means.items()},
        "pipe_ratio_sum_mean": round(pipe_sum, 4) if pipe_sum is not None else None,
        "icache_miss_rate_mean": round(icache, 6) if icache is not None else None,
    }


def summarize_domains(domains):
    """Aggregate per-domain statistics and the slowest single-core time."""
    domain_summary = {}
    max_domain_us = 0.0
    for dname in ("aic", "aiv"):
        domain = domains.get(dname)
        if not domain:
            continue
        summary = _summarize_domain(domain)
        time_max = summary["time_us_max"]
        if time_max and time_max > max_domain_us:
            max_domain_us = time_max
        domain_summary[dname] = summary
    return domain_summary, max_domain_us


def _sol_limits(workload, hardware):
    return {
        "min_bytes": parse_float(workload.get("min_bytes")),
        "min_l1_to_l0_bytes": parse_float(workload.get("min_l1_to_l0_bytes")),
        "min_fixpipe_bytes": parse_float(workload.get("min_fixpipe_bytes")),
        "min_ub_vec_bytes": parse_float(workload.get("min_ub_vec_bytes")),
        "min_flops": parse_float(workload.get("min_flops")),
        "peak_hbm_gbs": parse_float(hardware.get("hbm_bw_gbs")),
        "peak_tflops": parse_float(hardware.get("peak_tflops")),
    }


def _sol_gm_bandwidth(sol, task_us, limits, extra):
    min_bytes = limits["min_bytes"]
    if not (task_us and min_bytes):
        return
    achieved_bw = (min_bytes / 1e9) / (task_us / 1e6)
    sol["achieved_effective_bw_gbs"] = round(achieved_bw, 3)
    peak_hbm_gbs = limits["peak_hbm_gbs"]
    if peak_hbm_gbs:
        sol["hbm_bw_sol"] = round(achieved_bw / peak_hbm_gbs, 4)
    measured_gm = extra.get("memory", {}).get("measured_gm_total_bytes")
    if measured_gm:
        sol["traffic_amplification"] = round(measured_gm / min_bytes, 3)


# (sol key, workload minimum-bytes key, measured hierarchy key)
_ONCHIP_AMPLIFICATION_SPECS = (
    (
        "l1_to_l0_traffic_amplification",
        "min_l1_to_l0_bytes",
        "l1_to_l0_total_bytes",
    ),
    ("fixpipe_traffic_amplification", "min_fixpipe_bytes", "fixpipe_total_bytes"),
    ("ub_vector_traffic_amplification", "min_ub_vec_bytes", "ub_vector_total_bytes"),
)


def _sol_onchip_amplification(sol, limits, hierarchy):
    for sol_key, limit_key, hierarchy_key in _ONCHIP_AMPLIFICATION_SPECS:
        minimum = limits[limit_key]
        measured = hierarchy.get(hierarchy_key)
        if minimum and measured:
            sol[sol_key] = round(measured / minimum, 3)


def _sol_compute(sol, task_us, limits):
    min_flops = limits["min_flops"]
    if not (task_us and min_flops):
        return
    achieved_tflops = (min_flops / 1e12) / (task_us / 1e6)
    sol["achieved_tflops"] = round(achieved_tflops, 4)
    peak_tflops = limits["peak_tflops"]
    if peak_tflops:
        sol["compute_sol"] = round(achieved_tflops / peak_tflops, 4)


def _sol_arithmetic_intensity(sol, limits):
    min_bytes = limits["min_bytes"]
    min_flops = limits["min_flops"]
    if not (min_bytes and min_flops):
        return
    intensity = min_flops / min_bytes
    sol["arithmetic_intensity_flops_per_byte"] = round(intensity, 4)
    peak_hbm_gbs = limits["peak_hbm_gbs"]
    peak_tflops = limits["peak_tflops"]
    if not (peak_hbm_gbs and peak_tflops):
        return
    ridge = (peak_tflops * 1e3) / peak_hbm_gbs  # FLOPs/Byte
    sol["ridge_point_flops_per_byte"] = round(ridge, 4)
    sol["roofline_expected_regime"] = (
        "compute_bound" if intensity >= ridge else "memory_bound"
    )


def compute_sol_metrics(task_us, workload, hardware, extra):
    """Theoretical SOL and traffic amplification, only when the caller supplies inputs."""
    sol = {}
    limits = _sol_limits(workload, hardware)
    hierarchy = extra.get("memory_hierarchy", {})
    _sol_gm_bandwidth(sol, task_us, limits, extra)
    _sol_onchip_amplification(sol, limits, hierarchy)
    _sol_compute(sol, task_us, limits)
    _sol_arithmetic_intensity(sol, limits)
    return sol


def _launch_gap_ratio(task_us, max_domain_us):
    if not task_us or max_domain_us <= 0:
        return None
    return max(0.0, (task_us - max_domain_us) / task_us)


def _launch_findings(task_us, max_domain_us, launch_gap_ratio):
    if launch_gap_ratio is None or launch_gap_ratio < 0.25:
        return []
    return [
        {
            "rank": 1,
            "category": "launch_or_dispatch_overhead",
            "severity": "high",
            "summary": (
                f"Task duration ({task_us:.2f} us) exceeds slowest core time "
                f"({max_domain_us:.2f} us) by {launch_gap_ratio * 100:.1f}%."
            ),
            "next_action": (
                "Check host dispatch, launch count, small-shape specialization, "
                "or fusion break-even."
            ),
        }
    ]


def _core_balance_findings(domain_summary):
    findings = []
    for dname, summary in domain_summary.items():
        imbalance = summary["imbalance_max_over_mean"]
        if not imbalance or imbalance < 1.15:
            continue
        findings.append(
            {
                "rank": 1,
                "category": f"{dname}_core_load_imbalance",
                "severity": "high" if imbalance >= 1.3 else "medium",
                "summary": (
                    f"{dname.upper()} core time max/mean = {imbalance:.3f} "
                    f"({summary['time_us_max']:.2f} vs "
                    f"{summary['time_us_mean']:.2f} us)."
                ),
                "next_action": (
                    "Rebalance block partition / tail waves / straggler work "
                    "distribution across cores."
                ),
            }
        )
    return findings


def _domain_pipe_context(dname, summary):
    ratios = summary["pipe_ratios_mean"]
    mte_ratios = [value for key, value in ratios.items() if key in _MTE_PIPE_KEYS]
    comp_key = "cube" if dname == "aic" else "vector"
    return {
        "ratios": ratios,
        "comp_ratio": ratios.get(comp_key),
        "max_mte": max(mte_ratios) if mte_ratios else 0.0,
        "scalar_ratio": ratios.get("scalar", 0.0),
        "pipe_sum": summary["pipe_ratio_sum_mean"],
    }


def _compute_bound_finding(dname, comp_ratio):
    return {
        "rank": 2,
        "category": f"{dname}_compute_bound",
        "severity": "high",
        "summary": (
            f"{dname.upper()} compute pipe ratio is high ({comp_ratio * 100:.1f}%)."
        ),
        "next_action": (
            "Reduce algorithmic ops, replace expensive math/transcendentals, inspect "
            "ArithmeticUtilization and --sass."
        ),
    }


def _memory_bound_finding(dname, context):
    top_mte = max(
        (
            (key, value)
            for key, value in context["ratios"].items()
            if key in _MTE_PIPE_KEYS
        ),
        key=lambda item: item[1],
    )[0]
    max_mte = context["max_mte"]
    return {
        "rank": 2,
        "category": f"{dname}_memory_mte_bound",
        "severity": "high",
        "summary": (
            f"{dname.upper()} {top_mte.upper()} pipe ratio is high "
            f"({max_mte * 100:.1f}%)."
        ),
        "next_action": (
            "Check traffic amplification, L2 hit rate, 32B/512B alignment, burst size, "
            "reuse/fusion, and double buffering."
        ),
    }


def _scalar_bound_finding(dname, scalar_ratio):
    return {
        "rank": 2,
        "category": f"{dname}_scalar_bound",
        "severity": "high",
        "summary": (
            f"{dname.upper()} scalar pipe ratio ({scalar_ratio * 100:.1f}%) dominates "
            "or rivals compute/MTE under low SOL."
        ),
        "next_action": (
            "Inspect npu-objdump --sass for scalar loops, address arithmetic, branches, "
            "or register spill."
        ),
    }


def _idle_or_sync_wait_finding(dname, summary, pipe_sum):
    top_ratio_pct = (summary["top_pipe_ratio"] or 0) * 100
    return {
        "rank": 2,
        "category": f"{dname}_low_sol_idle_or_sync_wait",
        "severity": "high",
        "summary": (
            f"{dname.upper()} is severely under-utilized: "
            f"top pipe={summary['top_pipe']} ({top_ratio_pct:.1f}%), "
            f"sum of all pipe ratios={pipe_sum * 100:.1f}% "
            f"(<65% -> >{(1 - pipe_sum) * 100:.1f}% unattributed "
            "idle/wait/SIMT stall)."
        ),
        "next_action": (
            "Escalate to Tier 2: check cross-core C/V wait or serial PIPE_ALL via "
            "PipeTimeline (+ integrity check), and check npu-objdump --sass for SIMT "
            "divergence/spill or coarse barriers."
        ),
    }


def _pipeline_serialization_finding(dname, summary, pipe_sum):
    top_ratio_pct = (summary["top_pipe_ratio"] or 0) * 100
    return {
        "rank": 2,
        "category": f"{dname}_pipeline_serialization_suspected",
        "severity": "medium",
        "summary": (
            f"{dname.upper()} pipe ratio sum is {pipe_sum * 100:.1f}% while peak "
            f"single pipe is {summary['top_pipe']} ({top_ratio_pct:.1f}%), suggesting "
            "limited overlap between MTE and compute."
        ),
        "next_action": (
            "Escalate to Tier 2 PipeTimeline to verify MTE/compute overlap and "
            "double-buffer slot release."
        ),
    }


def _scalar_dominates(scalar_ratio, comp_ratio, max_mte):
    if scalar_ratio >= 0.35:
        return True
    if scalar_ratio < 0.20:
        return False
    return scalar_ratio >= (comp_ratio or 0.0) and scalar_ratio >= max_mte


def _pipeline_serialization_suspected(pipe_sum, comp_ratio, max_mte):
    if pipe_sum is None or pipe_sum >= 1.15:
        return False
    return max(comp_ratio or 0.0, max_mte) < 0.55


def _low_sol_findings(dname, summary, context, flags):
    scalar_ratio = context["scalar_ratio"]
    if _scalar_dominates(scalar_ratio, context["comp_ratio"], context["max_mte"]):
        flags["inspect_sass"] = True
        return [_scalar_bound_finding(dname, scalar_ratio)]
    pipe_sum = context["pipe_sum"]
    if pipe_sum is not None and pipe_sum < 0.65:
        flags["upgrade_pipeline"] = True
        flags["inspect_sass"] = True
        return [_idle_or_sync_wait_finding(dname, summary, pipe_sum)]
    max_mte = context["max_mte"]
    if _pipeline_serialization_suspected(pipe_sum, context["comp_ratio"], max_mte):
        flags["upgrade_pipeline"] = True
        return [_pipeline_serialization_finding(dname, summary, pipe_sum)]
    return []


def _domain_saturation_findings(dname, summary, context, flags):
    comp_ratio = context["comp_ratio"]
    if comp_ratio is not None and comp_ratio >= 0.65:
        flags["inspect_sass"] = True
        return [_compute_bound_finding(dname, comp_ratio)]
    if context["max_mte"] >= 0.65:
        return [_memory_bound_finding(dname, context)]
    return _low_sol_findings(dname, summary, context, flags)


def _icache_findings(dname, summary, flags):
    icache = summary["icache_miss_rate_mean"]
    if not icache or icache < 0.05:
        return []
    flags["inspect_sass"] = True
    return [
        {
            "rank": 3,
            "category": f"{dname}_icache_miss",
            "severity": "medium",
            "summary": f"{dname.upper()} I-cache miss rate is {icache * 100:.2f}%.",
            "next_action": (
                "Reduce excessive unrolling or template code bloat in the hot kernel."
            ),
        }
    ]


def _single_pipe_dominance_findings(dname, summary):
    top_pipe = summary["top_pipe"]
    top_ratio = summary["top_pipe_ratio"]
    if not top_pipe or top_ratio is None or top_ratio < 0.70:
        return []
    other_pipes = [
        value
        for key, value in summary["pipe_ratios_mean"].items()
        if key != top_pipe and key != "scalar"
    ]
    second_max = max(other_pipes) if other_pipes else 0.0
    if second_max > 0.22:
        return []
    return [
        {
            "rank": 3,
            "category": f"{dname}_single_pipe_dominance_amdahl_gate",
            "severity": "medium",
            "summary": (
                f"{dname.upper()} is overwhelmingly dominated by {top_pipe} "
                f"({top_ratio * 100:.1f}%) while the next non-scalar pipe is only "
                f"{second_max * 100:.1f}%."
            ),
            "next_action": (
                "Pure overlap/double-buffering has a tight Amdahl ceiling here; "
                "prioritize directly cutting the dominant pipe's "
                "traffic/amplification or algorithmic work before micro-pipelining."
            ),
        }
    ]


def _domain_findings(dname, summary, pipe_file, flags):
    evidence = [
        {
            "path": pipe_file,
            "location": f"{dname}_aggregate",
            "detail": (
                f"{dname.upper()} mean_us={summary['time_us_mean']}, "
                f"max_us={summary['time_us_max']}, "
                f"ratios={summary['pipe_ratios_mean']}, "
                f"pipe_sum={summary['pipe_ratio_sum_mean']}"
            ),
        }
    ]
    context = _domain_pipe_context(dname, summary)
    findings = []
    findings.extend(_domain_saturation_findings(dname, summary, context, flags))
    findings.extend(_icache_findings(dname, summary, flags))
    findings.extend(_single_pipe_dominance_findings(dname, summary))
    return findings, evidence


def _invalid_duration_reasons(task_us):
    if task_us and task_us > 0:
        return []
    return [{"code": "invalid_task_duration", "detail": task_us}]


def _pipe_file_path(parsed):
    return parsed["files"].get("PipeUtilization", {}).get("path", _DEFAULT_PIPE_FILE)


def _collect_domain_findings(domain_summary, pipe_file, flags):
    findings, evidence = [], []
    for dname, summary in domain_summary.items():
        domain_findings, domain_evidence = _domain_findings(
            dname, summary, pipe_file, flags
        )
        findings.extend(domain_findings)
        evidence.extend(domain_evidence)
    return findings, evidence


class DiagnosisInput(NamedTuple):
    identity: dict
    sol: dict
    extra: dict
    reasons: list
    findings: list
    flags: dict
    evidence_items: list
    task_us: float


def _build_diagnosis(parsed, domain_summary, context):
    status = _diagnosis_status(context.reasons, domain_summary, context.extra)
    findings = context.findings
    primary = findings[0]["category"] if findings else "undetermined_need_more_pmu"
    return {
        "schema_version": SCHEMA_VERSION,
        "tool": "ascendc-pmu-analysis",
        "status": status,
        "reasons": context.reasons,
        "identity": context.identity,
        "files": parsed["files"],
        "domains": domain_summary,
        "sol": context.sol,
        "extra": context.extra,
        "top_down_diagnosis": {
            "primary_bottleneck": primary,
            "findings": findings,
            "upgrade_to_pipeline_trace": context.flags["upgrade_pipeline"],
            "inspect_sass_disassembly": context.flags["inspect_sass"],
        },
        "query_handoff": {
            "objective_metrics_summary": "; ".join(
                _metric_clauses(
                    context.task_us, domain_summary, context.extra, context.sol
                )
            ),
            "supporting_evidence": context.evidence_items,
            "note": "Objective hardware measurements only; no strategy names included.",
        },
    }


def diagnose(parsed, workload=None, hardware=None):
    identity = parsed["identity"]
    domains = parsed["domains"]
    extra = parsed["extra"]
    workload = workload or {}
    hardware = hardware or {}

    task_us = identity.get("task_duration_us")
    reasons = _invalid_duration_reasons(task_us)
    domain_summary, max_domain_us = summarize_domains(domains)
    launch_gap_ratio = _launch_gap_ratio(task_us, max_domain_us)
    sol = compute_sol_metrics(task_us, workload, hardware, extra)
    flags = _new_flags()

    findings = _launch_findings(task_us, max_domain_us, launch_gap_ratio)
    findings.extend(_core_balance_findings(domain_summary))

    domain_findings, evidence_items = _collect_domain_findings(
        domain_summary, _pipe_file_path(parsed), flags
    )
    findings.extend(domain_findings)

    secondary = _secondary_findings(parsed, sol, domain_summary, flags)
    findings.extend(secondary["findings"])
    evidence_items.extend(secondary["evidence"])

    findings.sort(
        key=lambda item: (_SEVERITY_ORDER.get(item["severity"], 3), item["rank"])
    )
    context = DiagnosisInput(
        identity, sol, extra, reasons, findings, flags, evidence_items, task_us
    )
    return _build_diagnosis(parsed, domain_summary, context)


def _stat_rate(stat):
    if not stat or stat["mean"] is None:
        return None
    return normalize_rate(stat["mean"])


def _l2_cache_findings(l2_stats, files):
    findings = []
    evidence = []
    path = files.get("L2Cache", {}).get("path", "L2Cache.csv")
    for key, stat in l2_stats.items():
        rate = _stat_rate(stat)
        if rate is None or rate >= 0.60:
            continue
        findings.append(
            {
                "rank": 2,
                "category": "l2_cache_low_hit_rate",
                "severity": "medium",
                "summary": f"L2 {key} is low ({rate * 100:.1f}%).",
                "next_action": (
                    "Improve spatial/temporal locality, tiling order (swizzle/panel "
                    "reuse), or cache/bypass policy."
                ),
            }
        )
        evidence.append(
            {"path": path, "location": key, "detail": f"mean={rate * 100:.2f}%"}
        )
    return findings, evidence


def _resource_conflict_findings(conflict_stats, files):
    findings = []
    evidence = []
    path = files.get("ResourceConflictRatio", {}).get(
        "path", "ResourceConflictRatio.csv"
    )
    for key, stat in conflict_stats.items():
        rate = _stat_rate(stat)
        if rate is None or rate < 0.15:
            continue
        findings.append(
            {
                "rank": 2,
                "category": "onchip_resource_or_bank_conflict",
                "severity": "high" if rate >= 0.30 else "medium",
                "summary": (
                    f"Resource/bank conflict {key} is elevated ({rate * 100:.1f}%)."
                ),
                "next_action": (
                    "Adjust UB/L1 buffer stride, alignment padding, or vector operand "
                    "layout."
                ),
            }
        )
        evidence.append(
            {"path": path, "location": key, "detail": f"mean={rate * 100:.2f}%"}
        )
    return findings, evidence


_WAIT_FOCUS_TOKENS = ("cube_wait", "vec_wait", "mte1_wait", "mte2_wait")


def _pipe_wait_findings(wait_stats, files, flags):
    findings = []
    evidence = []
    path = files.get("ResourceConflictRatio", {}).get(
        "path", "ResourceConflictRatio.csv"
    )
    for key, stat in wait_stats.items():
        rate = _stat_rate(stat)
        # Focus on primary compute/MTE wait ratios when elevated
        if rate is None or rate < 0.35:
            continue
        if not any(token in key for token in _WAIT_FOCUS_TOKENS):
            continue
        findings.append(
            {
                "rank": 2,
                "category": f"hardware_pipe_wait_{key}",
                "severity": "high" if rate >= 0.55 else "medium",
                "summary": f"Hardware wait counter {key} averages {rate * 100:.1f}%.",
                "next_action": (
                    "Inspect producer-consumer dependency or double-buffering overlap; "
                    "escalate to Tier 2 PipeTimeline if needed."
                ),
            }
        )
        evidence.append(
            {"path": path, "location": key, "detail": f"mean={rate * 100:.2f}%"}
        )
        flags["upgrade_pipeline"] = True
    return findings, evidence


def _arithmetic_findings(arithmetic, files, flags):
    findings = []
    evidence = []
    sfu_rate = _stat_rate(arithmetic.get("vec_sfu_ratio"))
    if sfu_rate is not None and sfu_rate >= 0.25:
        findings.append(
            {
                "rank": 3,
                "category": "aiv_sfu_transcendental_heavy",
                "severity": "medium",
                "summary": (
                    "AIV SFU (special function unit) ratio averages "
                    f"{sfu_rate * 100:.1f}%."
                ),
                "next_action": (
                    "Check transcendental/division/reciprocal ops; consider algebraic "
                    "reformulation or precision-safe approximations."
                ),
            }
        )
    simt_rate = _stat_rate(arithmetic.get("vec_simt_vf_ratio"))
    if simt_rate is not None and simt_rate >= 0.05:
        path = files.get("ArithmeticUtilization", {}).get(
            "path", "ArithmeticUtilization.csv"
        )
        evidence.append(
            {
                "path": path,
                "location": "aiv_vec_simt_vf_ratio",
                "detail": f"mean={simt_rate * 100:.2f}%",
            }
        )
        flags["inspect_sass"] = True
    return findings, evidence


def _traffic_amplification_findings(sol):
    tamp = sol.get("traffic_amplification")
    if tamp is None or tamp < 1.3:
        return []
    return [
        {
            "rank": 2,
            "category": "gm_traffic_amplification",
            "severity": "high" if tamp >= 1.8 else "medium",
            "summary": f"Measured GM traffic is {tamp:.2f}x theoretical minimum bytes.",
            "next_action": (
                "Eliminate redundant GM round-trips (fusion/on-chip residency), fix "
                "unaligned/strided loads, or improve tile reuse."
            ),
        }
    ]


# (bandwidth-usage column, owning domain, owning MTE pipe)
_BW_PIPE_OWNERS = (
    ("gm_to_ub_bw_usage_pct", "aiv", "mte2"),
    ("ub_to_gm_bw_usage_pct", "aiv", "mte3"),
    ("gm_to_l1_bw_usage_pct", "aic", "mte2"),
)


def _low_active_bw_triggered(mte_busy, pct, amplified, low_cores):
    """Per-core GM BW is naturally low on a full chip; only flag a busy MTE with a cause."""
    if not mte_busy or pct >= 40.0:
        return False
    return amplified or low_cores


def _bw_efficiency_summary(bw_key, pct, tamp, block_dim, amplified):
    if amplified:
        cause = f" and {tamp:.2f}x GM traffic amplification"
    else:
        cause = f" (block_dim={int(block_dim)})"
    return (
        f"{bw_key} averages {pct:.1f}% with busy MTE{cause}"
        " (memory-latency / small-burst / non-contiguous access)."
    )


def _active_bw_findings(memory_stats, domain_summary, sol, identity, files):
    findings = []
    evidence = []
    tamp = sol.get("traffic_amplification")
    block_dim = identity.get("block_dim")
    path = files.get("Memory", {}).get("path", "Memory.csv")
    for bw_key, owner_dom, owner_pipe in _BW_PIPE_OWNERS:
        stat = memory_stats.get(bw_key)
        if not stat or stat["mean"] is None:
            continue
        pct = stat["mean"]
        owner = domain_summary.get(owner_dom)
        mte_busy = bool(
            owner and owner["pipe_ratios_mean"].get(owner_pipe, 0.0) >= 0.35
        )
        amplified = tamp is not None and tamp >= 1.5
        low_cores = block_dim is not None and block_dim <= 16
        if not _low_active_bw_triggered(mte_busy, pct, amplified, low_cores):
            continue
        findings.append(
            {
                "rank": 2,
                "category": f"mte_low_active_bw_efficiency_{bw_key}",
                "severity": "high" if pct < 25.0 else "medium",
                "summary": _bw_efficiency_summary(
                    bw_key, pct, tamp, block_dim, amplified
                ),
                "next_action": (
                    "Increase burst/coalesced transfer size, fix alignment/stride, or "
                    "hide latency via wider prefetch/batching."
                ),
            }
        )
        evidence.append(
            {"path": path, "location": bw_key, "detail": f"mean={pct:.2f}%"}
        )
    return findings, evidence


def _l1_l0_amplification_findings(sol):
    l1_l0_amp = sol.get("l1_to_l0_traffic_amplification")
    if l1_l0_amp is None or l1_l0_amp < 1.3:
        return []
    return [
        {
            "rank": 2,
            "category": "l1_to_l0_mte1_traffic_amplification",
            "severity": "high" if l1_l0_amp >= 1.8 else "medium",
            "summary": (
                f"Measured L1->L0A/L0B traffic is {l1_l0_amp:.2f}x "
                "theoretical minimum bytes."
            ),
            "next_action": (
                "Increase M/N/K L0 tile reuse or adjust L1->L0 tiling order to avoid "
                "redundant MTE1 reloads."
            ),
        }
    ]


def _aic_pressure_findings(sol, hierarchy, domain_summary):
    """L1->L0A/L0B (MTE1) and L0C output (FixPipe) pressure on the cube pipeline."""
    aic_summary = domain_summary.get("aic")
    if not aic_summary:
        return []
    l1_l0_amp = sol.get("l1_to_l0_traffic_amplification")
    mte1_ratio = aic_summary["pipe_ratios_mean"].get("mte1", 0.0)
    fix_ratio = aic_summary["pipe_ratios_mean"].get("fixpipe", 0.0)
    findings = []
    if mte1_ratio >= 0.40 and (l1_l0_amp is None or l1_l0_amp < 1.3):
        l1_l0_mb = (hierarchy.get("l1_to_l0_total_bytes") or 0.0) / (1024 * 1024)
        findings.append(
            {
                "rank": 2,
                "category": "l1_to_l0_mte1_pressure",
                "severity": "high" if mte1_ratio >= 0.60 else "medium",
                "summary": (
                    f"AIC MTE1 (L1->L0A/L0B) pipe ratio is {mte1_ratio * 100:.1f}% "
                    f"(total L1->L0 volume={l1_l0_mb:.2f} MiB)."
                ),
                "next_action": (
                    "Check L0A/L0B double buffering, K-tile depth, and L1->L0 fractal "
                    "layout/reuse."
                ),
            }
        )
    if fix_ratio >= 0.35:
        fix_mb = (hierarchy.get("fixpipe_total_bytes") or 0.0) / (1024 * 1024)
        ub_mb = (hierarchy.get("l0c_to_ub_inferred_bytes") or 0.0) / (1024 * 1024)
        findings.append(
            {
                "rank": 2,
                "category": "fixpipe_l0c_output_pressure",
                "severity": "high" if fix_ratio >= 0.55 else "medium",
                "summary": (
                    f"AIC FixPipe (L0C output) pipe ratio is {fix_ratio * 100:.1f}% "
                    f"(total={fix_mb:.2f} MiB, "
                    f"inferred L0C->UB={ub_mb:.2f} MiB)."
                ),
                "next_action": (
                    "Check L0C queue depth, output tile granularity, and FixPipe->UB/GM "
                    "handoff overlap."
                ),
            }
        )
    return findings


_CV_AIC_WAIT_KEYS = (
    "aic_cube_wait_ratio",
    "aic_mte1_wait_ratio",
    "aic_mte2_wait_ratio",
)
_CV_AIV_WAIT_KEYS = ("aiv_vec_wait_ratio", "aiv_mte2_wait_ratio", "aiv_mte3_wait_ratio")


def _max_wait_rate(wait_stats, keys):
    if not wait_stats:
        return 0.0
    rates = [
        normalize_rate(wait_stats[key]["mean"]) or 0.0
        for key in keys
        if key in wait_stats and wait_stats[key] and wait_stats[key]["mean"] is not None
    ]
    return max(rates) if rates else 0.0


def _cv_wait_findings(wait_stats, flags):
    """Mutual Cube-Vector stall: both AIC and AIV wait on each other simultaneously."""
    aic_wait_max = _max_wait_rate(wait_stats, _CV_AIC_WAIT_KEYS)
    aiv_wait_max = _max_wait_rate(wait_stats, _CV_AIV_WAIT_KEYS)
    if aic_wait_max < 0.45 or aiv_wait_max < 0.45:
        return []
    flags["upgrade_pipeline"] = True
    return [
        {
            "rank": 1,
            "category": "cv_mutual_pipeline_wait",
            "severity": "high",
            "summary": (
                "Mix kernel shows mutual Cube-Vector stall: "
                f"AIC max wait={aic_wait_max * 100:.1f}% "
                f"and AIV max wait={aiv_wait_max * 100:.1f}% simultaneously."
            ),
            "next_action": (
                "Increase C/V pipeline slot depth, break ping-pong handoff serialization, "
                "and inspect Tier 2 PipeTimeline for C<->V sync bubbles."
            ),
        }
    ]


def _cv_imbalance_findings(aic_summary, aiv_summary):
    t_aic = aic_summary.get("time_us_mean") or 0.0
    t_aiv = aiv_summary.get("time_us_mean") or 0.0
    if t_aic <= 0 or t_aiv <= 0:
        return []
    ratio_cv = max(t_aic, t_aiv) / min(t_aic, t_aiv)
    if ratio_cv < 1.25:
        return []
    slower = "AIV" if t_aiv > t_aic else "AIC"
    return [
        {
            "rank": 2,
            "category": f"cv_domain_imbalance_{slower.lower()}_slower",
            "severity": "medium",
            "summary": (
                f"{slower} domain is {ratio_cv:.2f}x slower than the partner domain "
                f"(AIC={t_aic:.2f} us vs AIV={t_aiv:.2f} us)."
            ),
            "next_action": (
                f"Focus optimization on the critical {slower} domain or rebalance "
                "C/V tile work."
            ),
        }
    ]


def _extra_source_findings(parsed, sol, domain_summary, flags):
    """Secondary bottleneck checks that read standalone report sections."""
    files = parsed["files"]
    extra = parsed["extra"]
    findings = []
    evidence = []

    l2_findings, l2_evidence = _l2_cache_findings(extra.get("l2_cache", {}), files)
    findings.extend(l2_findings)
    evidence.extend(l2_evidence)

    conflict_findings, conflict_evidence = _resource_conflict_findings(
        extra.get("resource_conflict", {}), files
    )
    findings.extend(conflict_findings)
    evidence.extend(conflict_evidence)

    wait_stats = extra.get("pipe_wait", {})
    wait_findings, wait_evidence = _pipe_wait_findings(wait_stats, files, flags)
    findings.extend(wait_findings)
    evidence.extend(wait_evidence)

    arithmetic_findings, arithmetic_evidence = _arithmetic_findings(
        extra.get("arithmetic", {}), files, flags
    )
    findings.extend(arithmetic_findings)
    evidence.extend(arithmetic_evidence)

    findings.extend(_traffic_amplification_findings(sol))
    return findings, evidence, wait_stats


def _memory_and_cv_findings(parsed, sol, domain_summary, wait_stats, flags):
    """Active-BW efficiency, on-chip hierarchy pressure and C/V coupling checks."""
    findings = []
    evidence = []
    bw_findings, bw_evidence = _active_bw_findings(
        parsed["extra"].get("memory", {}),
        domain_summary,
        sol,
        parsed["identity"],
        parsed["files"],
    )
    findings.extend(bw_findings)
    evidence.extend(bw_evidence)

    hierarchy = parsed["extra"].get("memory_hierarchy", {})
    findings.extend(_l1_l0_amplification_findings(sol))
    findings.extend(_aic_pressure_findings(sol, hierarchy, domain_summary))

    aic_summary = domain_summary.get("aic")
    aiv_summary = domain_summary.get("aiv")
    if aic_summary and aiv_summary:
        findings.extend(_cv_wait_findings(wait_stats, flags))
        findings.extend(_cv_imbalance_findings(aic_summary, aiv_summary))
    return findings, evidence


def _secondary_findings(parsed, sol, domain_summary, flags):
    findings, evidence, wait_stats = _extra_source_findings(
        parsed, sol, domain_summary, flags
    )
    memory_findings, memory_evidence = _memory_and_cv_findings(
        parsed, sol, domain_summary, wait_stats, flags
    )
    findings.extend(memory_findings)
    evidence.extend(memory_evidence)
    return {"findings": findings, "evidence": evidence}


def _domain_metric_clauses(domain_summary):
    clauses = []
    for dname, summary in domain_summary.items():
        ratios = summary["pipe_ratios_mean"]
        if not ratios:
            continue
        parts = ", ".join(
            f"{key}={value * 100:.1f}%"
            for key, value in ratios.items()
            if value >= 0.01
        )
        pipe_sum_pct = (summary["pipe_ratio_sum_mean"] or 0) * 100
        clauses.append(
            f"{dname.upper()}({summary['time_us_mean']:.1f}us, "
            f"sum={pipe_sum_pct:.1f}%: {parts})"
        )
    return clauses


def _hierarchy_metric_clause(hierarchy):
    if not hierarchy:
        return None
    parts = []
    for label, key in _METRIC_HIERARCHY_LABELS:
        value = hierarchy.get(key)
        if value:
            parts.append(f"{label}={value / (1024 * 1024):.2f}MiB")
    if not parts:
        return None
    return "MemVol(" + ", ".join(parts) + ")"


def _rate_metric_parts(stats, minimum=None):
    parts = []
    for key, stat in stats.items():
        rate = _stat_rate(stat)
        if rate is None:
            continue
        if minimum is not None and rate < minimum:
            continue
        parts.append(f"{key}={rate * 100:.1f}%")
    return parts


def _sol_metric_clauses(sol):
    clauses = []
    if sol.get("hbm_bw_sol") is not None:
        clauses.append(f"HBM_SOL={sol['hbm_bw_sol'] * 100:.1f}%")
    if sol.get("traffic_amplification") is not None:
        clauses.append(f"GM_traffic_amp={sol['traffic_amplification']:.2f}x")
    l1_l0_amp = sol.get("l1_to_l0_traffic_amplification")
    if l1_l0_amp is not None:
        clauses.append(f"L1_L0_amp={l1_l0_amp:.2f}x")
    return clauses


def _metric_clauses(task_us, domain_summary, extra, sol):
    """Build a clean, strategy-name-free objective summary for AOA query.json."""
    clauses = []
    if task_us:
        clauses.append(f"Task Duration {task_us:.2f} us")
    clauses.extend(_domain_metric_clauses(domain_summary))
    hierarchy_clause = _hierarchy_metric_clause(extra.get("memory_hierarchy", {}))
    if hierarchy_clause:
        clauses.append(hierarchy_clause)
    l2_parts = _rate_metric_parts(extra.get("l2_cache", {}))
    if l2_parts:
        clauses.append("L2(" + ", ".join(l2_parts) + ")")
    wait_parts = _rate_metric_parts(extra.get("pipe_wait", {}), minimum=0.15)
    if wait_parts:
        clauses.append("Wait(" + ", ".join(wait_parts) + ")")
    clauses.extend(_sol_metric_clauses(sol))
    return clauses


def _diagnosis_status(reasons, domain_summary, extra):
    if reasons:
        return "rejected"
    if domain_summary or extra:
        return "qualified"
    return "insufficient_evidence"


def load_one(path_str: str, kernel_filter=None):
    target = Path(path_str)
    if not target.exists():
        raise FileNotFoundError(f"Path not found: {target}")
    parsed = None
    if target.is_dir():
        parsed = parse_msopprof_dir(target) or parse_npu_compute_dir(target)
    elif target.is_file() and target.suffix.lower() == ".csv":
        parsed = parse_op_summary_csv(target, kernel_filter=kernel_filter)
    if parsed is None:
        raise ValueError(f"Unrecognized profiling directory or CSV: {target}")
    return parsed


def _to_mib(value):
    if value is None:
        return None
    return round(value / (1024 * 1024), 3)


def _side_item(path, diag):
    """Flatten one diagnosed kernel into a per-kernel compare row plus its totals."""
    duration_us = diag["identity"].get("task_duration_us") or 0.0
    memory = diag["extra"].get("memory") or {}
    hierarchy = diag["extra"].get("memory_hierarchy") or {}
    values = {
        "gm": memory.get("measured_gm_total_bytes"),
        "l1_to_l0": hierarchy.get("l1_to_l0_total_bytes"),
        "fixpipe": hierarchy.get("fixpipe_total_bytes"),
        "ub_vec": hierarchy.get("ub_vector_total_bytes"),
    }
    item = {
        "path": str(path),
        "op_name": diag["identity"].get("op_name"),
        "task_duration_us": round(duration_us, 4),
        "gm_total_mb": _to_mib(values["gm"]),
        "l1_to_l0_mb": _to_mib(values["l1_to_l0"]),
        "fixpipe_mb": _to_mib(values["fixpipe"]),
        "ub_vec_mb": _to_mib(values["ub_vec"]),
        "primary_bottleneck": diag["top_down_diagnosis"]["primary_bottleneck"],
        "domains": diag["domains"],
    }
    return item, values, duration_us


def _accumulate_side(totals, has, values):
    for key, value in values.items():
        if value is None:
            continue
        totals[key] += value
        has[key] = True


def aggregate_side(paths, workload=None, hardware=None, kernel_filter=None):
    items = []
    total_us = 0.0
    totals = {"gm": 0.0, "l1_to_l0": 0.0, "fixpipe": 0.0, "ub_vec": 0.0}
    has = {key: False for key in totals}
    for path in paths:
        parsed = load_one(path, kernel_filter=kernel_filter)
        diag = diagnose(parsed, workload=workload, hardware=hardware)
        item, values, duration_us = _side_item(path, diag)
        total_us += duration_us
        _accumulate_side(totals, has, values)
        items.append(item)
    min_bytes = parse_float((workload or {}).get("min_bytes"))
    return {
        "kernel_count": len(items),
        "total_duration_us": round(total_us, 4),
        "total_gm_mb": _to_mib(totals["gm"]) if has["gm"] else None,
        "total_l1_to_l0_mb": _to_mib(totals["l1_to_l0"]) if has["l1_to_l0"] else None,
        "total_fixpipe_mb": _to_mib(totals["fixpipe"]) if has["fixpipe"] else None,
        "total_ub_vec_mb": _to_mib(totals["ub_vec"]) if has["ub_vec"] else None,
        "traffic_amplification": round(totals["gm"] / min_bytes, 3)
        if (has["gm"] and min_bytes)
        else None,
        "kernels": items,
    }


_COMPARE_DEFAULT_NOTE = (
    "Compare per-kernel durations and multi-level traffic counters to verify whether "
    "the targeted mechanism changed."
)


def _duration_speedup(before, after):
    if after["total_duration_us"] <= 0:
        return None
    return round(before["total_duration_us"] / after["total_duration_us"], 4)


def _traffic_ratio(before, after, key):
    before_value = before.get(key)
    after_value = after.get(key)
    if not before_value or after_value is None or before_value <= 0:
        return None
    return round(after_value / before_value, 4)


def _traffic_reduced(ratio, speedup):
    if ratio is None or ratio > 0.80:
        return False
    return speedup is not None and speedup >= 1.05


def _traffic_unchanged(gm_ratio, min_onchip_ratio, speedup):
    if gm_ratio is None or gm_ratio < 0.95:
        return False
    if min_onchip_ratio is not None and min_onchip_ratio < 0.95:
        return False
    return speedup is not None and speedup < 1.15


def _subkernel_overhead_dominates(before, after, speedup):
    if after["kernel_count"] <= before["kernel_count"]:
        return False
    return speedup is not None and speedup < 1.0


def _compare_verdict(before, after, speedup, gm_ratio, min_onchip_ratio):
    if _traffic_reduced(gm_ratio, speedup):
        note = (
            f"Total GM traffic dropped to {gm_ratio * 100:.1f}% of before "
            f"while speeding up {speedup:.3f}x."
        )
        return "traffic_reduced_and_faster", note
    if _traffic_reduced(min_onchip_ratio, speedup):
        note = (
            "On-chip memory traffic (L1->L0/FixPipe/UB) dropped to "
            f"{min_onchip_ratio * 100:.1f}% while speeding up {speedup:.3f}x."
        )
        return "onchip_traffic_reduced_and_faster", note
    if _traffic_unchanged(gm_ratio, min_onchip_ratio, speedup):
        note = (
            "Neither GM nor on-chip (L1->L0/FixPipe/UB) traffic dropped materially; "
            "redesign to eliminate duplicate transfers."
        )
        return "traffic_not_reduced_check_side_effects", note
    if _subkernel_overhead_dominates(before, after, speedup):
        slowest = max(after["kernels"], key=lambda item: item["task_duration_us"])
        note = (
            f"Candidate is slower ({speedup:.3f}x); inspect dominant sub-kernel "
            f"{slowest['op_name']} ({slowest['task_duration_us']} us) before "
            "discarding the architecture."
        )
        return "multi_kernel_overhead_dominates_subkernel", note
    if speedup is not None and speedup >= 1.05:
        note = (
            f"Total duration improved {speedup:.3f}x; "
            "verify on uninstrumented AB/BA paired runs."
        )
        return "faster_check_mechanism", note
    return "inconclusive", _COMPARE_DEFAULT_NOTE


def compare_profiles(
    before_paths, after_paths, workload=None, hardware=None, kernel_filter=None
):
    before = aggregate_side(
        before_paths, workload=workload, hardware=hardware, kernel_filter=kernel_filter
    )
    after = aggregate_side(
        after_paths, workload=workload, hardware=hardware, kernel_filter=kernel_filter
    )
    speedup = _duration_speedup(before, after)
    gm_ratio = _traffic_ratio(before, after, "total_gm_mb")
    l1_l0_ratio = _traffic_ratio(before, after, "total_l1_to_l0_mb")
    fix_ratio = _traffic_ratio(before, after, "total_fixpipe_mb")
    ubv_ratio = _traffic_ratio(before, after, "total_ub_vec_mb")

    onchip_ratios = [r for r in (l1_l0_ratio, fix_ratio, ubv_ratio) if r is not None]
    min_onchip_ratio = min(onchip_ratios) if onchip_ratios else None
    verdict, note = _compare_verdict(before, after, speedup, gm_ratio, min_onchip_ratio)

    return {
        "schema_version": SCHEMA_VERSION,
        "tool": "ascendc-pmu-compare",
        "before": before,
        "after": after,
        "delta": {
            "speedup": speedup,
            "duration_delta_us": round(
                after["total_duration_us"] - before["total_duration_us"], 4
            ),
            "gm_mb_ratio_after_over_before": gm_ratio,
            "l1_to_l0_ratio_after_over_before": l1_l0_ratio,
            "fixpipe_ratio_after_over_before": fix_ratio,
            "ub_vec_ratio_after_over_before": ubv_ratio,
            "verdict": verdict,
            "note": note,
        },
    }


def _build_arg_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "input_paths",
        nargs="+",
        help=(
            "msOpProf OPPROF_* dir(s), npu-compute dir, or op_summary CSV "
            "(multiple paths allowed with --compare-before)"
        ),
    )
    parser.add_argument(
        "--compare-before",
        help="Comma-separated before PMU path(s) to diff against positional after path(s)",
    )
    parser.add_argument(
        "--workload", help="Optional JSON file with {min_bytes, min_flops}"
    )
    parser.add_argument(
        "--hardware", help="Optional JSON file with {hbm_bw_gbs, peak_tflops}"
    )
    parser.add_argument(
        "--kernel", help="Optional kernel name substring filter for op_summary CSV"
    )
    parser.add_argument("--format", choices=["json", "markdown"], default="json")
    parser.add_argument("--out", help="Optional output file path")
    return parser


def _load_optional_json(path_str):
    if not path_str:
        return None
    return json.loads(Path(path_str).read_text(encoding="utf-8"))


def _render_payload(payload, output_format, markdown_formatter):
    if output_format == "markdown":
        return markdown_formatter(payload)
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _write_payload(text, out_path):
    if out_path:
        Path(out_path).write_text(text + "\n", encoding="utf-8")
        return
    emit_payload(text)


class CliFailure(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _fail(exc):
    emit_error(json.dumps({"status": "error", "message": str(exc)}))
    raise CliFailure(1 if isinstance(exc, FileNotFoundError) else 2)


def _load_one_or_exit(path_str, kernel_filter=None):
    try:
        return load_one(path_str, kernel_filter=kernel_filter)
    except (FileNotFoundError, ValueError) as exc:
        return _fail(exc)


def _compare_or_exit(before_paths, after_paths, workload, hardware, kernel_filter):
    try:
        return compare_profiles(
            before_paths,
            after_paths,
            workload=workload,
            hardware=hardware,
            kernel_filter=kernel_filter,
        )
    except (FileNotFoundError, ValueError) as exc:
        return _fail(exc)


def _run_compare(args, workload, hardware):
    before_paths = [p.strip() for p in args.compare_before.split(",") if p.strip()]
    comp = _compare_or_exit(
        before_paths, args.input_paths, workload, hardware, args.kernel
    )
    text = _render_payload(comp, args.format, format_compare_markdown)
    _write_payload(text, args.out)


def _run_single(args, workload, hardware):
    parsed = _load_one_or_exit(args.input_paths[0], kernel_filter=args.kernel)
    result = diagnose(parsed, workload=workload, hardware=hardware)
    text = _render_payload(result, args.format, format_markdown)
    _write_payload(text, args.out)
    if result["status"] in ("rejected", "insufficient_evidence"):
        return 2
    return 0


def main():
    configure_output()
    args = _build_arg_parser().parse_args()
    workload = _load_optional_json(args.workload)
    hardware = _load_optional_json(args.hardware)

    try:
        if args.compare_before:
            _run_compare(args, workload, hardware)
            return 0
        return _run_single(args, workload, hardware)
    except CliFailure as failure:
        return failure.code


if __name__ == "__main__":
    raise SystemExit(main())
