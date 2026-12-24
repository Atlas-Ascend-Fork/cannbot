# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------


"""Compact distributions of block/sub-block rows by observed instruction counts."""

import re
from collections import defaultdict
from itertools import groupby
from statistics import mean

from prof_block_source import MAX_ROWS
from prof_blocks import query
from prof_stats import summarize as statistics

# Engine time is local to the row. Keep ratios in the producer's original scale.
_VECTOR = ("aiv_time(us)", "aiv_vec_ratio", "aiv_mte2_ratio", "aiv_mte3_ratio")
_COUNTERS = {
    "aic_cube_total_instr_number": (
        "aic_time(us)",
        "aic_cube_ratio",
        "aic_mte2_ratio",
        "aic_mte3_ratio",
        "GM_to_L1_datas(KB)",
        "aic_mte2_active_bw(GB/s)",
        "aic_read_hit_rate(%)",
    ),
    "aiv_simt_instructions": (
        *_VECTOR,
        "aiv_simt_instruction_per_cycle",
        "aiv_vec_simt_vf_ratio",
        "write_main_memory_datas(KB)",
    ),
    "aiv_simd_instructions": (*_VECTOR, "aiv_simd_instruction_per_cycle"),
}


def _ranges(rows):
    """Keep numeric block IDs separate for each sub-block, including vector0/1."""
    ids = defaultdict(list)
    for row in rows:
        sub = row["sub_block_id"]
        ids[str(sub) if sub is not None else "-"].append(row["block_id"])
    result = {}
    for name, numbers in ids.items():
        parts = []
        for _, group in groupby(enumerate(sorted(numbers)), key=lambda v: v[1] - v[0]):
            if len(parts) == 32:
                parts.append("…")
                break
            values = [v for _, v in group]
            first, last = values[0], values[-1]
            parts.append(str(first) if first == last else f"{first}-{last}")
        result[name] = ",".join(parts)
    return result


def _numbers(rows, field):
    return [
        v for row in rows if isinstance(v := row["values"].get(field), (int, float))
    ]


def _stats(rows, field):
    values = _numbers(rows, field)
    if not values:
        return None
    return [len(values), min(values), float(f"{mean(values):.8g}"), max(values)]


def _pipe_stats(rows, columns):
    result = {}
    for name in columns:
        if re.fullmatch(r"ai[cv]?_mte[123]_time(?:\([^)]+\))?", name):
            values = _numbers(rows, name)
            result[name] = [
                len(values),
                sum(v > 0 for v in values),
                min(values, default=None),
                max(values, default=None),
            ]
    return result


def _partition(rows, counter):
    positive, zero = [], []
    missing = invalid = 0
    for row in rows:
        count = row["values"].get(counter)
        if count is None:
            missing += 1
        elif not isinstance(count, (int, float)) or count < 0:
            invalid += 1
        elif count == 0:
            zero.append(row)
        else:
            positive.append(row)
    return positive, zero, missing, invalid


def summarize(path, *, member=None):
    """One row per joined key. Counts describe fields, not core utilization labels."""
    data = query(path, member=member, columns="*", limit=MAX_ROWS)
    result = {k: data[k] for k in ("member", "status", "issues", "candidate_count")}
    if data["candidates"]:
        result["candidates"] = data["candidates"][:20]
    rows = data.get("rows", [])
    result["pipe_stats_order"] = ["valid", "positive", "min", "max"]
    result["pipe_stats"] = _pipe_stats(rows, data.get("selected_columns", ()))
    if not rows:
        return result
    activity = {}
    result.update(
        rows=len(rows), stats_order=["n", "min", "mean", "max"], activity=activity
    )
    for counter, signals in _COUNTERS.items():
        if counter not in data["selected_columns"]:
            continue
        positive, zero, missing, invalid = _partition(rows, counter)
        group = {
            "positive": len(positive),
            "zero": len(zero),
            "missing": missing,
            "positive_blocks": _ranges(positive),
        }
        if positive:
            group["positive_sum"] = statistics(_numbers(positive, counter), ("sum",))[
                "sum"
            ]
        activity[counter] = group
        if invalid:
            group["invalid"] = invalid
            result["issues"].append(f"{counter}: {invalid} invalid count(s)")
            result["status"] = "partial"
        columns = [
            key for key in (counter, *signals) if key in data["selected_columns"]
        ]
        group["columns"] = columns
        for name, subset in (("positive", positive), ("zero", zero)):
            if subset:
                group[name + "_stats"] = [_stats(subset, col) for col in columns]
    if not activity and not result["pipe_stats"]:
        result.update(status="missing_columns", expected=list(_COUNTERS))
    return result


def compact(result):
    """Keep both populations and their engine times. Leave extended zero-group detail to the full view."""
    for group in result.get("activity", {}).values():
        columns = group.get("columns", [])
        if "zero_stats" in group:
            group["zero_time"] = {
                key: values
                for key, values in zip(columns, group.pop("zero_stats"))
                if key in ("aic_time(us)", "aiv_time(us)") and values
            }
        if not group.get("positive_stats"):
            group.pop("columns", None)
