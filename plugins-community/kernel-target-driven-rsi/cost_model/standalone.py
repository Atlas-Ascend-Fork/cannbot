# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Case definitions for Ascend C projects with their own evaluation harness."""

from math import isfinite

from .graph import DTYPE_BYTES


SCORING_BASELINE_RATIO = 0.7


def _is_supported_standalone_case(shapes, dtypes, case):
    if (
        not isinstance(shapes, list)
        or not isinstance(dtypes, list)
        or len(shapes) != len(dtypes)
    ):
        return False
    if any(
        (
            not isinstance(s, list) or any((type(d) is not int or d < 0 for d in s))
            for s in shapes
        )
    ) or any((not isinstance(d, str) or d not in DTYPE_BYTES for d in dtypes)):
        return False
    return isinstance(case.get("attrs", {}), dict)


def case_definitions(cases):
    """Validate the ordered workload shared by modeling and device evaluation."""
    if not isinstance(cases, list) or not cases:
        raise ValueError("standalone cases must be a nonempty array")
    indexed = {}
    for case in cases:
        if not isinstance(case, dict):
            raise ValueError("each standalone case must be an object")
        name = case.get("case_id")
        if not isinstance(name, str) or not name.strip() or name in indexed:
            raise ValueError("standalone case IDs must be unique nonempty strings")
        shapes, dtypes = case.get("input_shape"), case.get("dtype")
        if not _is_supported_standalone_case(shapes, dtypes, case):
            raise ValueError(f"{name}: invalid input_shape, dtype or attrs")
        baseline, target = case.get("baseline_us"), case.get("target_us")
        if (
            any(
                type(v) not in (int, float) or not isfinite(v) or v <= 0
                for v in (baseline, target)
            )
            or SCORING_BASELINE_RATIO * baseline <= target
        ):
            raise ValueError(
                f"{name}: require finite 0.7 * baseline_us > target_us > 0"
            )
        indexed[name] = case
    return indexed


def score_anchors_ns(cases):
    return {
        case["case_id"]: (
            SCORING_BASELINE_RATIO * case["baseline_us"] * 1000,
            case["target_us"] * 1000,
        )
        for case in cases
    }


def validate_projection_platform(platform, soc, dsl):
    if platform is None:
        return
    supported = soc == "Ascend310P3" and dsl == "ascend-c"
    if not supported or not isinstance(platform, str) or not platform.strip():
        raise ValueError("projection_310p3_platform requires a platform directory and Ascend C on Ascend310P3")
