# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# SPDX-License-Identifier: CANN-2.0
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# the CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You should not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""NumPy-only implementation of the TTK cross_check decision metrics."""

import math
import sys


CHUNK_SIZE = 1_048_576
LEVEL_LIMITS = {
    "L0": (10.0, 2.0, 2.0),
    "L1": (5.0, 1.5, 1.5),
    "L2": (2.0, 1.2, 1.2),
}
RATIO_NAMES = ("mare", "mere", "rmse")
LIMIT_KEYS = tuple(name + "_ratio" for name in RATIO_NAMES)
STRICT_PRECISION_LEVELS = (*LEVEL_LIMITS, "CUSTOM")
SMALL_VALUE = {
    "float16": (2**-11, 2**-16),
    "bfloat16": (2**-8, 2**-16),
    "float32": (2**-14, 2**-30),
}


def resolve_limits(level, custom=None):
    if level not in STRICT_PRECISION_LEVELS:
        raise ValueError("strict_precision_level must be L0, L1, L2 or CUSTOM")
    if level != "CUSTOM":
        if custom is not None:
            raise ValueError("strict_precision_limits requires level CUSTOM")
        return LEVEL_LIMITS[level]
    if not isinstance(custom, dict) or set(custom) != set(LIMIT_KEYS):
        raise ValueError(
            "strict_precision_limits requires exactly " + ", ".join(LIMIT_KEYS)
        )
    values = tuple(custom[k] for k in LIMIT_KEYS)
    for key, value in zip(LIMIT_KEYS, values):
        if type(value) not in (int, float) or not 1 <= value <= sys.float_info.max:
            raise ValueError(f"{key} must be a finite number >= 1.0")
    return values


def _carrier_dtype(array, dtype):
    import numpy as np

    if array.dtype.name == "bfloat16" or (
        dtype == "bfloat16" and array.dtype == np.dtype("V2")
    ):
        return np.dtype("float32")
    if array.dtype.kind != "f" or array.dtype.itemsize not in (2, 4, 8):
        raise ValueError(f"unsupported precision artifact dtype {array.dtype}")
    return array.dtype


def _decode_chunk(array, dtype):
    import numpy as np

    # np.save stores an unregistered BF16 dtype as an opaque two-byte element.
    if dtype == "bfloat16" and array.dtype == np.dtype("V2"):
        return (array.view("<u2").astype(np.uint32) << 16).view(np.float32)
    return array


def _fold(values, dtype):
    import numpy as np

    if dtype != "bfloat16":
        return values.astype(dtype).astype(values.dtype)

    # Round directly from the carrier precision (including FP64) to nearest
    # even on the BF16 grid. The smallest BF16 subnormal is 2**-133.
    folded = values.copy()
    finite = np.isfinite(values)
    finite_values = values[finite].astype(np.float64)
    _, exponent = np.frexp(finite_values)
    step_exponent = np.maximum(exponent - 8, -133)
    rounded = np.ldexp(np.rint(np.ldexp(finite_values, -step_exponent)), step_exponent)
    overflow = np.abs(rounded) >= 2.0**128
    rounded[overflow] = np.copysign(np.inf, rounded[overflow])
    folded[finite] = rounded
    return folded


def _safe_div(num, den, floor):
    if math.isnan(num) or math.isnan(den):
        return math.inf
    if math.isinf(num):
        return 1.0 if math.isinf(den) else math.inf
    if num == den == 0:
        return 1.0
    return num / max(den, floor)


def _equal_or_nan(candidate, reference):
    import numpy as np

    return (candidate == reference) | (np.isnan(candidate) & np.isnan(reference))


class _Errors:
    """Chunkwise error statistics for one implementation against the CPU reference."""

    def __init__(self):
        self.peak = -math.inf
        self.total = self.squares = 0.0
        self.count = self.small_errors = 0
        self.has_finite = False

    def update_large(self, values, reference, denominator):
        import numpy as np

        if not reference.size:
            return
        delta = values - reference
        relative = np.abs(delta) / denominator
        self.count += reference.size
        self.peak = max(self.peak, float(relative.max()))
        self.total += float(relative.sum(dtype=np.float64))
        self.squares += float(np.square(delta.astype(np.float64)).sum())
        self.has_finite |= bool(np.isfinite(relative).any())

    def metrics(self):
        return self.peak, self.total / self.count, math.sqrt(self.squares / self.count)


def _special_errors(target, golden, baseline, mask, dtype):
    import numpy as np

    if not mask.any():
        return 0
    target, golden, baseline = target[mask], golden[mask], baseline[mask]
    finite = np.isfinite(target)
    # Classify before folding: a finite golden can overflow the output grid.
    golden_match = (finite & np.isfinite(golden) & (target == _fold(golden, dtype))) | (
        ~finite & _equal_or_nan(target, golden)
    )
    return int(np.count_nonzero(~(golden_match | _equal_or_nan(target, baseline))))


def _measure(arrays, dtype, floor, atol, result):
    import numpy as np

    candidate, golden, baseline = arrays
    carriers = [_carrier_dtype(a, dtype) for a in arrays]
    wrong_bfloat = candidate.dtype.name == "bfloat16" and dtype != "bfloat16"
    if wrong_bfloat or (carriers[0].itemsize == 2 and dtype != "float16"):
        return {**result, "reason": "candidate carrier does not match declared dtype"}
    work_dtype = np.result_type(np.float32, *carriers)
    check_grid = candidate.dtype.name != dtype and candidate.dtype != np.dtype("V2")
    observed, original = _Errors(), _Errors()
    bad_special = 0
    with np.errstate(over="ignore", invalid="ignore", divide="ignore", under="ignore"):
        for start in range(0, candidate.size, CHUNK_SIZE):
            block = slice(start, start + CHUNK_SIZE)
            target = _decode_chunk(candidate.flat[block], dtype).astype(
                carriers[0], copy=False
            )
            if check_grid and not np.all(_equal_or_nan(target, _fold(target, dtype))):
                return {
                    **result,
                    "reason": "candidate values are not representable in declared dtype",
                }
            target = target.astype(work_dtype, copy=False)
            ref = _decode_chunk(golden.flat[block], dtype).astype(
                work_dtype, copy=False
            )
            base = _decode_chunk(baseline.flat[block], dtype).astype(
                work_dtype, copy=False
            )
            finite = np.isfinite(target) & np.isfinite(ref) & np.isfinite(base)
            bad_special += _special_errors(target, ref, base, ~finite, dtype)
            small = finite & (np.abs(ref) < floor)
            large = finite & ~small
            small_ref = ref[small]
            large_ref = ref[large]
            denominator = np.abs(large_ref) + 1e-7
            for errors, values in ((observed, target), (original, base)):
                errors.small_errors += int(
                    np.count_nonzero(np.abs(values[small] - small_ref) > atol)
                )
                errors.update_large(values[large], large_ref, denominator)
    return _verdict(result, observed, original, bad_special)


def _verdict(result, observed, original, bad_special):
    limits = result["config"]
    ratios = dict.fromkeys(RATIO_NAMES)
    if original.has_finite:
        for key, num, den in zip(RATIO_NAMES, observed.metrics(), original.metrics()):
            ratios[key] = _safe_div(num, den, limits["small_value"])
    small_ratio = observed.small_errors / max(original.small_errors, 1)
    exceeded = [
        name
        for name, ratio in ratios.items()
        if ratio is not None and ratio > limits[name]
    ]
    reason = None
    if bad_special:
        reason = "NaN/Inf mismatch"
    elif small_ratio > 2.0:
        reason = "small-value error-count ratio exceeded"
    elif exceeded:
        reason = "ratio exceeded: " + ", ".join(exceeded)
    return {
        **result,
        "passed": reason is None,
        "reason": reason,
        "result": {
            **{
                name: "inf" if ratio == math.inf else ratio
                for name, ratio in ratios.items()
            },
            "large_count": observed.count,
            "special_mismatch_count": bad_special,
            "small_err_cnt_target": observed.small_errors,
            "small_err_cnt_third": original.small_errors,
            "small_err_ratio": small_ratio,
        },
    }


def compare(candidate, golden, baseline, dtype, level, custom=None):
    """Compare equal-shaped arrays using declared output precision and TTK presets.

    Candidate values must be representable in the declared dtype. Golden and baseline preserve their
    stored precision. Golden is folded to the output grid only for finite
    equality in the NaN/Inf path.
    """
    import numpy as np

    if dtype not in SMALL_VALUE:
        raise ValueError(
            f"unsupported cross_check dtype or level: {dtype!r}, {level!r}"
        )
    floor, atol = SMALL_VALUE[dtype]
    limits = dict(zip(RATIO_NAMES, resolve_limits(level, custom)))
    result = {
        "standard": "cross_check",
        "dtype": dtype,
        "level": level,
        "config": {**limits, "small_value": floor, "small_value_atol": atol},
        "passed": False,
    }
    if candidate is None or golden is None or baseline is None:
        return {**result, "reason": "missing comparison operand"}
    candidate, golden, baseline = arrays = tuple(
        np.asarray(a) for a in (candidate, golden, baseline)
    )
    if candidate.shape != golden.shape or candidate.shape != baseline.shape:
        return {
            **result,
            "reason": "shape mismatch",
            "shapes": [list(a.shape) for a in arrays],
        }
    return _measure(arrays, dtype, floor, atol, result)
