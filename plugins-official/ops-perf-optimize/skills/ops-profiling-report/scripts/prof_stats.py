# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Statistics for finite observations. Selection and missing counts live at the caller."""

import math
import re
import statistics

DEFAULT_STATS = ("n", "min", "max", "mean", "median", "std", "p25", "p75", "p95")


def _percentile_rank(key):
    if key == "median":
        return 50
    match = re.fullmatch(r"p(\d{1,3})", key)
    if match and int(match[1]) <= 100:
        return int(match[1])
    return None


def _percentile(ordered, rank):
    i, rem = divmod((len(ordered) - 1) * rank, 100)
    left = ordered[i]
    if not rem:
        return left
    right = ordered[i + 1]
    if isinstance(left, int) and isinstance(right, int):
        # Keep integral cycle quantiles exact even above 2**53.
        numerator = (100 - rem) * left + rem * right
        integral, fraction = divmod(numerator, 100)
        return numerator / 100 if fraction else integral
    return (1 - rem / 100) * left + (rem / 100) * right


def summarize(values, stats=None):
    """Compute requested statistics, with sample deviation and type-7 percentiles."""
    data = list(values)
    n = len(data)
    ordered = None
    functions = {
        "min": min,
        "max": max,
        "mean": statistics.mean,
        "sum": sum,
        "std": statistics.stdev,
    }
    out = {}
    for key in DEFAULT_STATS if stats is None else stats:
        if key in ("n", "count"):
            out[key] = n
            continue
        rank = _percentile_rank(key)
        function = functions.get(key)
        if rank is None and function is None:
            raise ValueError(f"unknown statistic: {key}")
        if not n or (key == "std" and n == 1):
            out[key] = None
            continue
        try:
            if rank is not None:
                ordered = ordered or sorted(data)
                result = _percentile(ordered, rank)
            else:
                result = function(data)
            out[key] = result if math.isfinite(result) else None
        except OverflowError:
            out[key] = None
    return out
