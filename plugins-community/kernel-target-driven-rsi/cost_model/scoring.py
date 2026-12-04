# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""CANN Bench Eq. 3/4 for a complete, correct single-operator prediction.

All values use nanoseconds. Official cases have equal weight, independently
of the weights used for the diagnostic mean latency.
"""

from math import fsum, isfinite


def validate_anchors(anchors, names):
    if set(anchors) != set(names):
        raise ValueError("score anchors must cover every case exactly")
    for baseline, hardware in anchors.values():
        if (
            any(
                type(x) not in (int, float) or not isfinite(x)
                for x in (baseline, hardware)
            )
            or hardware <= 0
        ):
            raise ValueError(
                "score anchors require finite baseline and positive hardware timings"
            )


def official_score(times, anchors):
    validate_anchors(anchors, times)
    scores = []
    for name, time in times.items():
        if time is None:
            return None
        if not isfinite(time) or time <= 0:
            return None
        baseline, hardware = anchors[name]
        if baseline <= 0:
            baseline = max(10 * hardware, 10000)  # official fallback: max(10*H, 10 us)
        denominator = time + baseline - 2 * hardware
        if denominator <= 0:
            return None
        scores.append((baseline - hardware) / denominator)
    return 50 + 50 * fsum(scores) / len(scores) if scores else None
