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

    idx = np.flatnonzero(mask)
    if not idx.size:
        return idx
    target, golden, baseline = target[idx], golden[idx], baseline[idx]
    finite = np.isfinite(target)
    # Classify before folding: a finite golden can overflow the output grid.
    golden_match = (finite & np.isfinite(golden) & (target == _fold(golden, dtype))) | (
        ~finite & _equal_or_nan(target, golden)
    )
    return idx[~(golden_match | _equal_or_nan(target, baseline))]


def _chunks(arrays, dtype):
    import numpy as np

    work = np.result_type(np.float32, *(_carrier_dtype(a, dtype) for a in arrays))
    for start in range(0, arrays[0].size, CHUNK_SIZE):
        block = slice(start, start + CHUNK_SIZE)
        target, ref, base = (
            _decode_chunk(a.flat[block], dtype).astype(work, copy=False) for a in arrays
        )
        finite = np.isfinite(target) & np.isfinite(ref) & np.isfinite(base)
        yield start, target, ref, base, finite


def _on_grid(target, carrier, dtype):
    import numpy as np

    values = target.astype(carrier, copy=False)
    return np.all(_equal_or_nan(values, _fold(values, dtype)))


def _measure(arrays, dtype, floor, atol, result, evidence):
    import numpy as np

    candidate = arrays[0]
    carriers = [_carrier_dtype(a, dtype) for a in arrays]
    wrong_bfloat = candidate.dtype.name == "bfloat16" and dtype != "bfloat16"
    if wrong_bfloat or (carriers[0].itemsize == 2 and dtype != "float16"):
        return {
            **result,
            "reason": "candidate carrier does not match declared dtype",
        }, []
    check_grid = candidate.dtype.name != dtype and candidate.dtype != np.dtype("V2")
    observed, original = _Errors(), _Errors()
    bad_special = new_nan = new_inf = 0
    with np.errstate(over="ignore", invalid="ignore", divide="ignore", under="ignore"):
        for start, target, ref, base, finite in _chunks(arrays, dtype):
            if check_grid and not _on_grid(target, carriers[0], dtype):
                return {
                    **result,
                    "reason": "candidate values are not representable in declared dtype",
                }, []
            bad = _special_errors(target, ref, base, ~finite, dtype)
            record_bad = evidence is not None and bad.size
            if record_bad and not bad_special:
                first = np.unravel_index(start + bad[0], candidate.shape)
            if record_bad:
                new_nan += int(np.isnan(target[bad]).sum())
                new_inf += int(np.isinf(target[bad]).sum())
            bad_special += bad.size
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
    if evidence is not None and bad_special:
        evidence.update(
            first_bad_index=list(map(int, first)),
            bad_count=bad_special,
            new_nan_count=new_nan,
            new_inf_count=new_inf,
        )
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
        exceeded = ["special"]
    elif small_ratio > 2.0:
        reason = "small-value error-count ratio exceeded"
        exceeded = ["small"]
    elif exceeded:
        reason = "ratio exceeded: " + ", ".join(exceeded)
    verdict = {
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
    return verdict, exceeded


def compare(candidate, golden, baseline, dtype, level, custom=None, *, diagnose=False):
    """Compare equal-shaped arrays using declared output precision and TTK presets.

    Candidate values must be representable in the declared dtype. Golden and baseline preserve their
    stored precision. Golden is folded to the output grid only for finite
    equality in the NaN/Inf path. Set diagnose=True to explain failures only.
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
    evidence = {} if diagnose else None
    result, failed = _measure(arrays, dtype, floor, atol, result, evidence)
    if diagnose and not result["passed"]:
        result["diagnosis"] = _diagnose(arrays, dtype, failed, evidence)
    return result


class _AxisErrors:
    """Count tail hits and repeated (gap, phase) pairs in C order."""

    def __init__(self, shape, axis):
        import numpy as np

        self.size = shape[axis]
        start = axis + 1
        self.stride = math.prod(shape[start:])
        self.tail = self.steps = self.high = 0
        self.low = self.size
        self.previous = self.outer = -1
        # Only track periods up to 256 to bound memory per axis.
        limit = min(self.size, 257)
        self.hits = np.zeros((limit, limit), dtype=np.int64)

    def update(self, indices):
        import numpy as np

        outer, coords = divmod(indices // self.stride, self.size)
        self.tail += int(np.count_nonzero(coords >= self.size * 3 // 4))
        self.low = min(self.low, int(coords.min()))
        self.high = max(self.high, int(coords.max()))
        gaps = np.diff(coords, prepend=self.previous)
        gaps[np.diff(outer, prepend=self.outer) != 0] = 0
        self.previous, self.outer = int(coords[-1]), int(outer[-1])
        self.steps += int(np.count_nonzero(gaps > 0))
        valid = (gaps >= 2) & (gaps < len(self.hits))
        periods = gaps[valid]
        np.add.at(self.hits, (periods, coords[valid] % periods), 1)


def _spatial_patterns(axes, count, evidence):
    if count < 3 or not axes:
        return []
    axis = max(axes, key=lambda i: axes[i].tail)
    fraction = axes[axis].tail / count
    if fraction >= 0.8:
        evidence.update(axis=axis, tail_fraction=fraction)
        return ["tail_concentration"]

    best = 0
    for axis, stats in axes.items():
        if stats.steps < 2:
            continue
        period, phase = divmod(int(stats.hits.argmax()), len(stats.hits))
        ratio = int(stats.hits[period, phase]) / stats.steps
        if ratio >= 0.9 and ratio > best and stats.high - stats.low >= 2 * period:
            evidence.update(axis=axis, period=period, phase=phase, hit_ratio=ratio)
            best = ratio
    return ["periodic_stride"] if best else []


def _regressions(arrays, dtype, failed):
    """Score regressions in the region responsible for the gate failure."""
    import numpy as np

    floor, atol = SMALL_VALUE[dtype]
    for start, target, ref, base, finite in _chunks(arrays, dtype):
        if not finite.any():
            continue
        # Match the gate's working precision before accumulating in FP64.
        magnitude = np.abs(ref)
        delta = target - ref
        error = np.abs(delta)
        original = np.abs(base - ref)
        if "small" in failed:
            eligible = (
                finite & (magnitude < floor) & (error > atol) & (original <= atol)
            )
        else:
            eligible = finite & (magnitude >= floor) & (error > original)
        error[~eligible] = 0
        relative = np.divide(
            error, magnitude + 1e-7, out=np.zeros_like(error), where=eligible
        )
        score = relative if "mare" in failed or "mere" in failed else error
        yield start, target, ref, finite, delta, error, score, relative.max()


def _regression_summary(arrays, dtype, failed, floor, patterns, evidence):
    import numpy as np

    shape = arrays[0].shape
    first, constant = None, True
    ref_low, ref_high = math.inf, -math.inf
    peak = relative = 0.0
    total = 0
    for start, target, ref, finite, _, _, score, rel in _regressions(
        arrays, dtype, failed
    ):
        if first is None:
            first = float(target[0])
        constant = constant and np.all(target == first)
        golden = ref[finite]
        ref_low = min(ref_low, float(golden.min()))
        ref_high = max(ref_high, float(golden.max()))
        total += golden.size
        relative = max(relative, float(rel))
        pos = score.argmax()
        if score[pos] > peak:
            peak = float(score[pos])
            worst = start + pos

    if not peak:
        return None
    evidence["worst_index"] = list(map(int, np.unravel_index(worst, shape)))
    scale = max(abs(ref_low), abs(ref_high))
    if (
        total == arrays[0].size
        and constant
        and ref_high - ref_low > max(floor, scale * 0.01)
    ):
        patterns.append("constant_or_zero_output")
        evidence.update(output=first, reference_range=[ref_low, ref_high])
    return peak, relative, scale, total


def _finite_patterns(arrays, dtype, failed, evidence):
    import numpy as np

    shape = arrays[0].shape
    floor, atol = SMALL_VALUE[dtype]
    patterns = []
    summary = _regression_summary(arrays, dtype, failed, floor, patterns, evidence)
    if summary is None:
        return []
    peak, relative, scale, total = summary

    axes = {i: _AxisErrors(shape, i) for i, size in enumerate(shape) if size >= 4}
    count = large = population = 0
    signed = absolute = 0.0
    # The small-value gate counts every new threshold crossing.
    for start, _, ref, finite, delta, error, score, _ in _regressions(
        arrays, dtype, failed
    ):
        magnitude = np.abs(ref)
        population += int(np.count_nonzero(finite & (magnitude >= scale / 8)))
        idx = np.flatnonzero(score if "small" in failed else score >= peak * 0.1)
        if not idx.size:
            continue
        count += idx.size
        signed += float(delta[idx].sum(dtype=np.float64))
        absolute += float(error[idx].sum(dtype=np.float64))
        large += int(np.count_nonzero(magnitude[idx] >= scale / 2))
        idx += start
        for stats in axes.values():
            stats.update(idx)

    evidence["bad_count"] = count
    patterns.extend(_spatial_patterns(axes, count, evidence))
    if "small" in failed:
        patterns.append("small_value_concentration")
        evidence.update(small_fraction=1.0, small_threshold=floor, small_atol=atol)
    elif scale >= 1 and population <= total / 4 and large >= count * 0.8:
        patterns.append("large_value_concentration")
        evidence.update(large_fraction=large / count, large_threshold=scale / 2)
    if count >= 3 and count >= total / 2 and math.isfinite(absolute):
        bias = abs(signed) / absolute
        evidence["bias_ratio"] = bias
        if bias >= 0.9 - 1e-12:
            patterns.append("systematic_bias")
        tolerance = {"float16": 0.004, "bfloat16": 0.032, "float32": 0.001}
        if not patterns and count >= 8 and relative <= tolerance.get(dtype):
            patterns.append("unstructured_rounding")
            evidence["max_relative_error"] = relative
    return patterns


def _diagnose(arrays, dtype, failed, evidence):
    import numpy as np

    with np.errstate(over="ignore", invalid="ignore", under="ignore"):
        if "special" in failed:
            patterns = ["nonfinite_mismatch"]
        elif failed:
            patterns = _finite_patterns(arrays, dtype, failed, evidence)
        else:
            patterns = []
    return {
        "primary_cause": patterns[0] if patterns else None,
        "patterns": patterns,
        "evidence": evidence,
    }
