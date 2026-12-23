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

"""Offline cross_check decision vectors."""

import json
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(
    0,
    str(
        Path(__file__).resolve().parents[1]
        / "skills/ops-perf-optimize-workflow/scripts"
    ),
)

import strict_precision


@pytest.mark.parametrize("dtype", ["float16", "float32", "bfloat16"])
@pytest.mark.parametrize("level,passed", [("L0", True), ("L1", True), ("L2", False)])
def test_level_presets(dtype, level, passed):
    result = strict_precision.compare([1.375], [1.0], [1.25], dtype, level)
    assert result["passed"] is passed
    for name in ("mare", "mere", "rmse"):
        assert result["result"][name] == 1.5


@pytest.mark.parametrize(
    "dtype,floor,atol",
    [
        ("float16", 2**-11, 2**-16),
        ("bfloat16", 2**-8, 2**-16),
        ("float32", 2**-14, 2**-30),
    ],
)
def test_dtype_floor_and_small_error_count(dtype, floor, atol):
    result = strict_precision.compare(
        [0.5 + floor, atol, 2 * atol, 2 * atol],
        [0.5, 0.0, 0.0, 0.0],
        [0.5, 0.0, 0.0, 0.0],
        dtype,
        "L2",
    )
    assert result["result"]["rmse"] == 1.0
    assert result["result"]["small_err_cnt_target"] == 2
    result = strict_precision.compare([2 * atol] * 3, [0.0] * 3, [0.0] * 3, dtype, "L0")
    assert not result["passed"]
    assert result["result"]["small_err_ratio"] == 3


def test_special_values_and_direct_bfloat16_rounding():
    golden = 1 + 2**-8 + 2**-30
    candidate = [1 + 2**-7, np.inf, np.nan, -np.inf]
    baseline = [np.nan, -np.inf, np.nan, -np.inf]
    assert strict_precision.compare(
        candidate, [golden, np.inf, 1.0, np.inf], baseline, "bfloat16", "L2"
    )["passed"]
    result = strict_precision.compare(
        candidate, [golden, -np.inf, 1.0, np.inf], baseline, "bfloat16", "L2"
    )
    assert not result["passed"]
    assert result["result"]["special_mismatch_count"] == 1


def test_nan_inf_classification_uses_unfolded_golden():
    result = strict_precision.compare([np.inf], [1e5], [-np.inf], "float16", "L2")
    assert not result["passed"]


def test_bfloat16_opaque_npy_carrier(tmp_path):
    path = tmp_path / "candidate.npy"
    np.save(path, np.array([0x3F80, 0xFF80, 0x7FC0], dtype="<u2").view("V2"))
    result = strict_precision.compare(
        np.load(path, allow_pickle=False),
        [1.0, -np.inf, np.nan],
        [1.0, 0.0, 0.0],
        "bfloat16",
        "L2",
    )
    assert result["passed"]


def test_chunk_aggregation_and_overflow(monkeypatch):
    max_float = np.finfo(np.float32).max
    args = (
        np.array([1.375, -max_float, 2.0], dtype=np.float32),
        np.array([1.0, max_float, 2.0], dtype=np.float32),
        np.array([1.25, max_float, 2.0], dtype=np.float32),
        "float32",
        "L2",
    )
    expected = strict_precision.compare(*args)
    monkeypatch.setattr(strict_precision, "CHUNK_SIZE", 1)
    assert strict_precision.compare(*args) == expected
    assert not expected["passed"]
    assert expected["result"]["mare"] == "inf"
    json.dumps(expected, allow_nan=False)


def test_entire_baseline_relative_error_invalid():
    max_float = np.finfo(np.float32).max
    result = strict_precision.compare(
        np.array([max_float], dtype=np.float32),
        np.array([max_float], dtype=np.float32),
        np.array([-max_float], dtype=np.float32),
        "float32",
        "L2",
    )
    assert result["passed"]
    assert result["result"]["mare"] is None


def test_empty_mismatched_and_missing_operands():
    assert strict_precision.compare([], [], [], "float32", "L2")["passed"]
    assert not strict_precision.compare([], [], None, "float32", "L2")["passed"]
    assert not strict_precision.compare([[1.0]], [1.0], [1.0], "float32", "L2")[
        "passed"
    ]


@pytest.mark.parametrize(
    "dtype,candidate",
    [("float16", np.float32(1 + 2**-15)), ("bfloat16", np.float32(1 + 2**-12))],
)
def test_declared_dtype_rejects_off_grid_candidate(dtype, candidate):
    result = strict_precision.compare([candidate], [1.0], [1.0], dtype, "L2")
    assert not result["passed"]
    assert (
        result["reason"] == "candidate values are not representable in declared dtype"
    )


@pytest.mark.parametrize("value", [0.99, float("nan"), float("inf"), True, "2", None])
def test_invalid_custom_limits(value):
    limits = {"mare_ratio": value, "mere_ratio": 1.0, "rmse_ratio": 1.0}
    with pytest.raises(ValueError, match="mare_ratio"):
        strict_precision.resolve_limits("CUSTOM", limits)


def test_custom_limits_require_three_named_metrics():
    for invalid in (None, {}, {"mare_ratio": 1, "mere_ratio": 1, "rmse": 1}):
        with pytest.raises(ValueError, match="requires exactly"):
            strict_precision.resolve_limits("CUSTOM", invalid)
    with pytest.raises(ValueError, match="requires level CUSTOM"):
        strict_precision.resolve_limits(
            "L2", dict.fromkeys(strict_precision.LIMIT_KEYS, 1)
        )


def test_menu_matches_comparator_presets():
    import re

    guide = (
        Path(strict_precision.__file__).parents[1] / "references/request-intake.md"
    ).read_text()
    rows = re.findall(r"^\| \*{0,2}(L[012])（[^|]+\|(.+)$", guide, re.MULTILINE)
    assert [level for level, _ in rows] == ["L2", "L1", "L0"]
    for level, cells in rows:
        assert (
            tuple(map(float, re.findall(r"([0-9.]+) 倍", cells)))
            == strict_precision.LEVEL_LIMITS[level]
        )


def _diagnosis(cause, candidate, golden, baseline=None, dtype="float32"):
    args = candidate, golden, golden if baseline is None else baseline, dtype, "L2"
    result = strict_precision.compare(*args, diagnose=True)
    assert not result["passed"]
    json.dumps(result, allow_nan=False)
    diagnosis = result["diagnosis"]
    assert diagnosis["primary_cause"] == cause
    assert diagnosis["patterns"][:1] == ([cause] if cause else [])
    return diagnosis["evidence"]


def test_diagnosis_is_opt_in_and_failure_only(monkeypatch):
    monkeypatch.setattr(strict_precision, "_diagnose", lambda *_: pytest.fail())
    args = ([1.0], [1.0], "float32", "L2")
    passed = strict_precision.compare([1.0], *args)
    assert passed["passed"] and "diagnosis" not in passed
    assert strict_precision.compare([1.0], *args, diagnose=True) == passed
    for candidate, diagnose in ((None, True), ([[2.0]], True), ([2.0], False)):
        result = strict_precision.compare(candidate, *args, diagnose=diagnose)
        assert not result["passed"] and "diagnosis" not in result


def test_special_diagnosis_respects_baseline_and_fold(monkeypatch):
    monkeypatch.setattr(strict_precision, "CHUNK_SIZE", 1)
    candidate = [[np.nan, 1.0], [np.inf, np.nan]]
    golden = [[1.0, 1.00001], [1e5, 0.0]]
    base = [[np.nan, np.inf], [0.0, 1.0]]
    ev = _diagnosis("nonfinite_mismatch", candidate, golden, base, "float16")
    assert ev == dict(
        first_bad_index=[1, 0], bad_count=2, new_inf_count=1, new_nan_count=1
    )


@pytest.mark.parametrize("value", [0.0, 2.0])
def test_constant_output(value):
    golden = np.arange(16, dtype=np.float16)
    args = "constant_or_zero_output", np.full_like(golden, value), golden
    assert _diagnosis(*args, dtype="float16")["output"] == value


def test_tail_across_chunks(monkeypatch):
    golden = np.ones((16, 5), dtype=np.float32).T
    candidate = golden.copy(order="F")
    candidate[:, -2:] = 0
    candidate[1, -1] = candidate[3, -1] = 4
    args = "tail_concentration", candidate, golden
    ev = _diagnosis(*args)
    monkeypatch.setattr(strict_precision, "CHUNK_SIZE", 7)
    assert _diagnosis(*args) == ev
    assert (ev["axis"], ev["tail_fraction"], ev["worst_index"]) == (1, 1, [1, 15])


@pytest.mark.parametrize(
    "rows,period",
    [(slice(2, None, 8), 8), (slice(1, None, 5), 5), ([1, 5, 17, 25, 49], None)],
)
def test_bfloat16_stride(monkeypatch, rows, period):
    monkeypatch.setattr(strict_precision, "CHUNK_SIZE", 5)
    golden = np.full((64, 3), 0x3F80, dtype="<u2")
    baseline = golden.copy()
    if period == 5:
        baseline[63] = 0x4200
    candidate = baseline.copy()
    candidate[rows] = 0x4000
    arrays = (a.view("V2") for a in (candidate, golden, baseline))
    ev = _diagnosis("periodic_stride" if period else None, *arrays, "bfloat16")
    if period:
        assert (ev["axis"], ev["period"], ev["hit_ratio"]) == (0, period, 1)


def test_stride_stays_within_rows(monkeypatch):
    monkeypatch.setattr(strict_precision, "CHUNK_SIZE", 3)
    golden = np.ones((8, 8))
    candidate = golden.copy()
    candidate[np.arange(8), [1, 1, 1, 1, 1, 0, 2, 4]] = 2
    _diagnosis(None, candidate, golden)
    golden = np.ones((2, 16))
    candidate = golden.copy()
    candidate[0, :6:2] = candidate[1, 8:14:2] = 2
    assert _diagnosis("periodic_stride", candidate, golden)["period"] == 2


@pytest.mark.parametrize(
    "value,output,region",
    [(70000, 65504, "large"), (2**-13, 0, "small"), (16, 15, "large"), (0, 2, "small")],
)
def test_magnitude_concentration(value, output, region):
    golden = np.ones(32)
    golden[[1, 7, 10, 24]] = value
    candidate = np.where(golden == value, output, golden)
    ev = _diagnosis(f"{region}_value_concentration", candidate, golden, dtype="float16")
    assert ev["bad_count"] == 4 and ev[f"{region}_fraction"] == 1


def test_new_small_errors_only():
    golden = np.array([-(2**-55), 0, 0, 0, 0, 1000], dtype=np.float32)
    baseline = np.array([0, 0, 0, 0, 0.5, 1001], dtype=np.float32)
    candidate = np.array([2**-30, *([2**-29] * 3), 1, 1001.125], dtype=np.float32)
    ev = _diagnosis("small_value_concentration", candidate, golden, baseline)
    assert ev["bad_count"] == 3 and ev["worst_index"] == [1]


def test_relative_peak_prevents_false_rounding():
    signs = np.array([1.0, -1.0] * 4)
    golden = np.r_[2**-10, np.full(8, 1024.0)]
    baseline = np.r_[2**-10, 1024 + signs / 4]
    candidate = np.r_[2**-9, 1024 + signs * 9 / 32]
    ev = _diagnosis(None, candidate, golden, baseline)
    assert ev["worst_index"] == [0] and ev["bad_count"] == 1
    # With only RMSE failing, the low absolute error still rules out rounding.
    args = np.r_[candidate, 2**-10], np.r_[golden, 2**-10], np.r_[golden, 2**-9]
    assert _diagnosis(None, *args)["bad_count"] == 8


def test_bias_excludes_old_errors_and_tolerates_roundoff(monkeypatch):
    ev = _diagnosis(None, [2.0, 0, 2, 0, 1088], [1.0] * 4 + [1024], [1.0] * 4 + [1088])
    assert ev["bias_ratio"] == 0
    args = "systematic_bias", [1.0] * 19 + [0.0], [0.1] * 19 + [0.9]
    for size in (20, 5):
        monkeypatch.setattr(strict_precision, "CHUNK_SIZE", size)
        assert _diagnosis(*args)["bias_ratio"] == pytest.approx(0.9)


def test_rounding_and_inconclusive_errors():
    golden = np.arange(1, 17, dtype=np.float32)
    signs = np.array([1, -1, -1, 1, 1, 1, -1, -1] * 2, dtype=np.float32)
    _diagnosis("unstructured_rounding", golden + signs * 2**-12, golden)
    _diagnosis(None, golden + signs, golden)
