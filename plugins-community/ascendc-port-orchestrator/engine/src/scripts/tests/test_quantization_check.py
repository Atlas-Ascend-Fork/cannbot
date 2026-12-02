# ----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# ----------------------------------------------------------------------------------------------------------

"""Regression tests for quantization input dtype detection."""

from pathlib import Path
import sys

import numpy as np
import pytest

_SCRIPTS = (
    Path(__file__).resolve().parents[1]
    / "orchestrator"
    / "precision"
    / "cannbot_standard"
    / "scripts"
)
sys.path.insert(0, str(_SCRIPTS))

from quantization_check import check_quantization  # noqa: E402


@pytest.mark.parametrize(
    "input_dtype",
    ["float16", "float32", "half", "fp16", "fp32", "bf16", "bfloat16", "fp8", "fp4"],
)
def test_float_dtype_alias_is_recognized(input_dtype):
    result = check_quantization(
        np.array([10], dtype=np.int8),
        np.array([10], dtype=np.int8),
        input_dtype=input_dtype,
    )

    assert result["is_float_input"] is True
    assert result["scenario"] == "float_input_int_output"


@pytest.mark.parametrize("input_dtype", ["int8", "uint8", "int32"])
def test_integer_input_uses_integer_scenario(input_dtype):
    result = check_quantization(
        np.array([10], dtype=np.int8),
        np.array([10], dtype=np.int8),
        input_dtype=input_dtype,
    )

    assert result["is_float_input"] is False
    assert result["is_int_input"] is True
    assert result["scenario"] == "int_input_int_output"
    assert result["comparison_method"] == "not_applicable"
    assert result["is_pass"] is False
