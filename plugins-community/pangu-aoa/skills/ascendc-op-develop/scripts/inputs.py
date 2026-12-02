# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Public synthetic inputs and independent NumPy references for both demos."""

import numpy as np

SENTINEL = -777
BASE = 64  # FP32 elements, 256 bytes


def samples(seed, *shapes):
    rng = np.random.default_rng(seed)
    return tuple(rng.integers(-4, 5, size=shape).astype(np.float16) for shape in shapes)


def fix_case(m, n, pitch, dual, seed, sub=0):
    a, b = samples(seed, (m, 16), (16, n))
    c = a.astype(np.float32) @ b.astype(np.float32)
    gm = np.full(m * pitch + 2 * BASE, SENTINEL, np.float32)
    gm_start, gm_end = BASE, BASE + m * pitch
    gm[gm_start:gm_end].reshape(m, pitch)[:, :n] = c
    ub = np.full((2, gm.size), SENTINEL, np.float32)
    rows = m // 2 if dual else m
    for v in range(2):
        if dual or v == sub:
            sub_start, sub_end = BASE, BASE + rows * pitch
            case_start, case_end = v * rows, (v + 1) * rows
            ub[v, sub_start:sub_end].reshape(rows, pitch)[:, :n] = (
                c[case_start:case_end] if dual else c
            )
    return (a, b), (gm, ub)


def handoff_case(rounds, tail, seed, scale=None):
    a, b, d = samples(seed, (rounds, 32, 16), (16, 32), (32, 16))
    c = a.astype(np.float32) @ b.astype(np.float32)
    u = ((scale if scale is not None else 2) * c).astype(np.float16)
    y = u.astype(np.float32) @ d.astype(np.float32)
    y[-1, tail:] = SENTINEL
    u[-1, tail:] = SENTINEL
    return (a, b, d), (c, y) if scale is None else (c, u, y)
