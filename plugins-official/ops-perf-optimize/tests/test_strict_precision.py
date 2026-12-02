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
