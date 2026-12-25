#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Require one attributable Host rejection per negative ID."""

import pytest
from dsl_rejection_controls import verify_binding, verify_pairs
from dsl_result import check_result, comparison_failures, host_reason, read_results

ERROR = "ACLNN_EXECUTE_FAILED: errno[161002] Trial host validation failed: x.dtype"


@pytest.mark.parametrize(
    "status,detail",
    [
        ("PASS", ERROR),
        ("SKIP", ERROR),
        ("FAIL", "GOLDEN_FAILURE"),
        ("FAIL", ERROR + "_extra"),
        ("FAIL", ERROR + " | errno[100000] missing kernel"),
    ],
)
def test_rejection(put, status, detail):
    source = put("input.csv", "testcase_name,api_name\nx,aclnnTrial")
    put(
        "input.rejections.csv",
        "testcase_name,invalid_factor,control_id,expected_reason\nx,tensor_dtypes[0],a,x.dtype",
    )
    header = "testcase_name,api_name,precision_status,precision\nx,aclnnTrial,"
    result = put("result.csv", header + "FAIL," + ERROR)
    assert check_result(result, cases=source, opkit="Trial", negative=True)
    put(result, header + status + "," + detail)
    with pytest.raises(ValueError):
        check_result(result, cases=source, opkit="Trial", negative=True)


def test_host_diagnostic():
    message = ERROR + " | errno[561102] ReleaseTo(executor)"
    assert host_reason(message, "Trial") == "x.dtype"
    assert host_reason(message, "Other") is None
    compound = "x.dtype == f16 || x.dtype == bf16"
    assert host_reason(message.replace("x.dtype", compound), "Trial") == compound


def test_missing_plog_is_never_a_verdict(put):
    from dsl_result import NO_PLOG

    source = put("input.csv", "testcase_name,api_name\nx,aclnnTrial")
    put(
        "input.rejections.csv",
        "testcase_name,invalid_factor,control_id,expected_reason\nx,tensor_view_shapes[0],a,!q",
    )
    header = "testcase_name,api_name,precision_status,precision\nx,aclnnTrial,"
    for status, reason, probe in [
        ("FAIL", NO_PLOG, None),
        ("FAIL", NO_PLOG, lambda *a: None),
        ("FAIL", "GOLDEN_FAILURE", lambda *a: "!q"),
        ("FAIL", ERROR, lambda *a: "!q"),
        ("SKIP", NO_PLOG, lambda *a: "!q"),
    ]:
        result = put("result.csv", header + f'{status},"{reason}"')
        with pytest.raises(ValueError):
            check_result(
                result, cases=source, opkit="Trial", negative=True, null_probe=probe
            )


@pytest.mark.parametrize(
    "rows",
    [
        "",
        "x,aclnnTrial,PASS\nx,aclnnTrial,PASS",
        "other,aclnnTrial,PASS",
        "x,aclnnOther,PASS",
        "x,aclnnTrial,SKIP",
    ],
)
def test_positive_requires_exact_ids_and_api(put, rows):
    source = put("input.csv", "testcase_name,api_name\nx,aclnnTrial")
    result = put("result.csv", "testcase_name,api_name,precision_status\n" + rows)
    with pytest.raises(ValueError):
        check_result(result, cases=source, opkit="Trial")


@pytest.mark.parametrize(
    "columns,row",
    [
        ("status,status", "PASS,PASS"),
        ("precision_status,status", "PASS,FAIL"),
        ("status", "PASS,FAIL"),
    ],
)
def test_ambiguous_results(put, columns, row):
    with pytest.raises(ValueError):
        read_results(put("r.csv", f"testcase_name,{columns}\nx,{row}"))


def test_view_control():
    base = dict(
        tensor_view_shapes="((2,3),(2,3))",
        tensor_view_strides="((3,1),(3,1))",
        tensor_storage_shapes="((2,3),(2,3))",
    )
    case = dict(
        base, tensor_view_strides="((3,1),(4,1))", tensor_storage_shapes="((2,3),(2,4))"
    )
    factors = {"bad": dict(invalid_factor="tensor_view_strides[1]", control_id="ok")}
    verify_pairs({"bad": case}, {"ok": base}, factors)
    for invalid in [
        base,
        dict(case, attributes="{'dim':2}"),
        dict(case, tensor_storage_shapes="((2,4),(2,4))"),
    ]:
        with pytest.raises(ValueError, match="expected only"):
            verify_pairs({"bad": invalid}, {"ok": base}, factors)
    with pytest.raises(ValueError, match="control_id"):
        verify_binding(factors, {"bad": dict(factors["bad"], control_id="other")})


def test_tensor_list_members():
    base = dict(
        tensor_view_shapes="(((2,),(3,)),(2,))",
        tensor_dtypes="(('float32','float32'),'float32')",
    )
    factors = {"bad": dict(invalid_factor="tensor_dtypes[0][1]", control_id="ok")}
    case = dict(base, tensor_dtypes="(('float32','int32'),'float32')")
    verify_pairs({"bad": case}, {"ok": base}, factors)
    case["tensor_dtypes"] = "(('int32',),'float32')"
    with pytest.raises(ValueError, match="explicit list members"):
        verify_pairs({"bad": case}, {"ok": base}, factors)


@pytest.mark.parametrize("count", ["", "2"])
def test_scalar_signature(count):
    factors = {
        "bad": dict(
            invalid_factor="scalar_dtypes[0]", control_id="ok", scalar_count=count
        )
    }
    with pytest.raises(ValueError, match="scalar_count|explicit scalar"):
        verify_pairs(
            {"bad": {"scalar_dtypes": "('int32',)"}},
            {"ok": {"scalar_dtypes": "('float32',)"}},
            factors,
        )


@pytest.mark.parametrize(
    "mode,standard",
    [
        ("mixed", "binary_equal"),
        ("mixed", "mix_tolerance"),
        ("cross_check", "cross_check"),
    ],
)
def test_non_adjudicable_failure(mode, standard):
    # No mixed numeric evidence, discrete mismatch or failed second comparison.
    rules = {"x": [{"mixed": standard, "cross_check": "cross_check", "level": "L1"}]}
    metrics = {0: {"standard": standard, "pass": False}}
    rows = {"x": dict(precision_status="FAIL", precision_metrics=repr(metrics))}
    reason = "cross_check failed" if mode == "cross_check" else "not eligible"
    with pytest.raises(ValueError, match=reason):
        comparison_failures(rows, rules, mode)


def test_nonfinite_mismatch_goes_to_cross_check_even_above_ratio():
    limits = {"required_matched_ratio": 0.99}
    rule = dict(
        mixed="mix_tolerance", cross_check="cross_check", level="L1", limits=limits
    )
    settings = {"case": [rule, rule]}
    ok = {
        "standard": "mix_tolerance",
        "pass": True,
        "matched_ratio": 1,
        "max_abs_error": 0,
        "max_abs_error_limit": 0.01,
        **limits,
    }
    mismatch = {
        **ok,
        "matched_ratio": 0.999,
        "max_abs_error": None,
        "reason": "NaN/Inf mismatch",
        "pass": False,
    }
    row = dict(precision_status="FAIL", precision_metrics=repr({0: ok, 1: mismatch}))
    assert comparison_failures({"case": row}, settings) == ["case"]
    cross = {"standard": "cross_check", "pass": True, "level": "L1"}
    row.update(precision_status="PASS", precision_metrics=repr({0: cross, 1: cross}))
    assert comparison_failures({"case": row}, settings, "cross_check") == []
    bad = {**cross, "pass": False, "reason": "NaN/Inf mismatch"}
    row.update(precision_status="FAIL", precision_metrics=repr({0: cross, 1: bad}))
    with pytest.raises(
        ValueError, match="case output 1: cross_check failed .*NaN/Inf mismatch"
    ):
        comparison_failures({"case": row}, settings, "cross_check")


@pytest.mark.parametrize(
    "evidence",
    [
        {"reason": "NaN/Inf mismatch"},
        {"max_abs_error": None},
        {"max_abs_error_limit": None},
        {"matched_ratio": 0.88},
        {"max_abs_error": 2.0, "max_abs_error_limit": 0.1},
    ],
)
def test_mixed_status_cannot_override_metrics(evidence):
    limits = {"required_matched_ratio": 0.99}
    rule = {"mixed": "mix_tolerance", "limits": limits}
    actual = {
        "standard": "mix_tolerance",
        "pass": True,
        "matched_ratio": 1,
        "max_abs_error": 0.01,
        "max_abs_error_limit": 0.1,
        **limits,
        **evidence,
    }
    row = dict(precision_status="PASS", precision_metrics=repr({0: actual}))
    with pytest.raises(ValueError, match="PASS contradicts"):
        comparison_failures({"x": row}, {"x": [rule]})


@pytest.mark.parametrize(
    "mode,standard", [("mixed", "mix_tolerance"), ("cross_check", "cross_check")]
)
def test_minimal_metrics_only_for_empty_outputs(mode, standard):
    rule = {
        "mixed": "mix_tolerance",
        "cross_check": "cross_check",
        "level": "L1",
        "limits": {"rtol": 0.001},
    }
    rows = {
        "a": dict(
            precision_status="PASS",
            precision_metrics=repr({0: dict(standard=standard, **{"pass": True})}),
        )
    }
    with pytest.raises(
        ValueError, match="missing mixed metrics|wrong cross_check level"
    ):
        comparison_failures(rows, {"a": [rule]}, mode)
    assert not comparison_failures(rows, {"a": [dict(rule, empty=True)]}, mode)
