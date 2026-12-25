#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""AscendC 950 TestSpec selection and TTK stage validation."""

from types import SimpleNamespace

import dsl_check_precision as check
import pytest
from dsl_check_generated import validate_positive_signature


def spec(category, outputs, **semantics):
    return dict(
        op=dict(category=category),
        outputs=[dict(name=k) for k in outputs],
        dtype_policy=dict(
            supported_combinations=[dict(inputs={"x": "float32"}, outputs=outputs)]
        ),
        numerical_tolerance=dict(
            output_semantics=semantics, per_dtype={v: {} for v in outputs.values()}
        ),
    )


@pytest.mark.parametrize("kind", ["compute", "copy", "select", "cast", "accumulate"])
@pytest.mark.parametrize("dtype", ["float16", "bfloat16", "float32"])
def test_same_float_routing(kind, dtype):
    data = spec("Broadcast", dict(y=dtype, i="int64"), y=kind, i="index")
    assert check.golden_settings(data) == {
        dtype: dict(standard="cross_check", level="L1"),
        "int64": dict(standard="binary_equal"),
    }
    data["cross_check"] = dict(level="L2")
    assert check.golden_settings(data)[dtype]["level"] == "L2"


@pytest.mark.parametrize(
    "semantics",
    [
        {},
        {"y": "select"},
        {"y": "compute", "i": None},
        {"y": "compute", "i": "index", "other": "copy"},
    ],
)
def test_every_output_requires_semantics(semantics):
    with pytest.raises(ValueError, match="output_semantics"):
        check.golden_settings(
            spec("Broadcast", dict(y="float32", i="int64"), **semantics)
        )


def test_quant_and_index():
    data = spec(
        "Quantization", dict(y="int8", index="int32"), y="quantize", index="index"
    )
    assert check.golden_settings(data) == dict(
        int8=dict(standard="quant"), int32=dict(standard="binary_equal")
    )


def test_tensor_signature():
    data = spec("Elementwise", dict(y="float32"), y="compute")
    data["inputs"] = [
        dict(name="x", rank_range=[1, 2], dtype_set=["float16", "float32"])
    ]
    case = SimpleNamespace(
        testcase_name="x",
        output_tensor_indexes=(1,),
        output_inplace_indexes=(),
        tensor_view_shapes=((4,), (4,)),
        tensor_dtypes=("float32", "float32"),
    )
    validate_positive_signature(case, data)
    case.tensor_dtypes = ("float16", "float32")
    with pytest.raises(ValueError, match="combination"):
        validate_positive_signature(case, data)
    case.tensor_view_shapes = ((), ())
    with pytest.raises(ValueError, match="rank"):
        validate_positive_signature(case, data)


def test_cross_check_needs_independent_oracle():
    declared = check.golden_settings(
        spec("LayoutTransform", dict(y="float32"), y="copy")
    )
    resolver = SimpleNamespace(
        resolve_golden=lambda: lambda x: [x],
        resolve_compare=lambda: None,
        resolve_pre_compare=lambda: None,
        resolve_tolerance=lambda: declared,
        resolve_third_party=lambda: None,
    )
    with pytest.raises(ValueError, match="third_party"):
        check.verify_golden(resolver, declared)

    def resolve_third_party():
        return {"torch": "torch.clone"}

    def pre_compare(a, b):
        return (a.round(), b.round())

    def resolve_pre_compare():
        return pre_compare

    resolver.resolve_third_party = resolve_third_party
    check.verify_golden(resolver, declared)
    resolver.resolve_pre_compare = resolve_pre_compare
    with pytest.raises(ValueError, match="pre_compare"):
        check.verify_golden(resolver, declared)
