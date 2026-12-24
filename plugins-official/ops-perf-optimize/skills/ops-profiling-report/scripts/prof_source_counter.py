# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Decode per-PC npu-compute metrics without combining counts across instructions."""

import math
import sqlite3

FIELDS = (
    "instructions_executed",
    "active_threads",
    "avg_cache_lines_num",
    "avg_cache_line_utilization",
    "ub_bank_conflict",
)
MEAN = "mean_active_threads_per_warp_execution"
UTILIZATION = "avg_cache_line_utilization"


def _producer_units(db, has_units):
    raw = {}
    conflicts = set()
    issues = []
    if not has_units:
        return raw, conflicts, issues
    try:
        for key, unit in db.execute("SELECT field_name, unit FROM FieldUnitMap"):
            if key not in FIELDS:
                continue
            if unit is not None and not isinstance(unit, str):
                conflicts.add(key)
                continue
            if raw.setdefault(key, unit) != unit:
                conflicts.add(key)
    except sqlite3.Error as exc:
        issues.append(f"FieldUnitMap: {exc}")
        raw.clear()
    for key in sorted(conflicts):
        raw.pop(key, None)
        issues.append(f"invalid or conflicting units for {key}")
    return raw, conflicts, issues


def metadata(db, has_units):
    """Preserve producer values. No implicit scaling of cache utilization."""
    raw, conflicts, issues = _producer_units(db, has_units)
    utilization = "unknown"
    if UTILIZATION in raw:
        unit = raw[UTILIZATION]
        if unit in (None, "", "ratio"):
            utilization = "ratio"
        elif unit == "%":
            utilization = "%"
        else:
            issues.append(f"unknown cache utilization unit {unit!r}")
    units = {
        "instructions_executed": "SIMT warp executions or scalar basic-block executions",
        "active_threads": "cumulative SIMT thread participations",
        MEAN: "active threads per SIMT warp execution",
        "avg_cache_lines_num": "cache lines per valid GM access sample",
        UTILIZATION: utilization,
        "ub_bank_conflict": "peak UB bank conflict at this PC (SIMT or SIMD VF)",
    }
    for key in FIELDS:
        if key == UTILIZATION:
            continue
        if raw.get(key) not in (None, "", "count"):
            issues.append(f"unexpected {key} unit {raw[key]!r}")
            conflicts.add(key)
        if key in conflicts:
            units[key] = "unknown"
    if conflicts.intersection(("instructions_executed", "active_threads")):
        units[MEAN] = "unknown"
    return {"producer_units": raw, "unit_issues": issues, "units": units}


def counter_values(values, failures, units):
    """Keep SQL NULL distinct from a real zero and flag invalid fields locally."""
    result = {}
    invalid = []
    for key, value in values.items():
        if value is not None:
            valid = (
                isinstance(value, int) and not isinstance(value, bool) and value >= 0
            )
            if key in ("avg_cache_lines_num", UTILIZATION) and isinstance(value, float):
                valid = math.isfinite(value) and value >= 0
            if not valid:
                invalid.append(key)
                value = None
        result[key] = value
    if invalid:
        failures["invalid_values"] += 1
    if all(value is None for value in result.values()):
        failures["no_valid_values"] += 1
        return {}
    if invalid:
        result["invalid_fields"] = invalid
    count = result.get("instructions_executed")
    active = result.get("active_threads")
    # Only this SIMT-specific field supports a warp interpretation. A missing
    # value does not prove that a basic block is scalar.
    result[MEAN] = (
        active / count
        if units[MEAN] != "unknown" and active is not None and count
        else None
    )
    return result


def instruction_key(pc, counters, counts):
    """Prioritize applicable counters, including measured zeros, then raw PC."""
    row = counters.get(pc, {})
    if any(row.get(key) is not None for key in FIELDS[2:]):
        return 0, pc
    if row.get("active_threads") is not None:
        return 1, pc
    return (2 if pc in counts else 3), pc
