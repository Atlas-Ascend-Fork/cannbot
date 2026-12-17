#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""parse_result 门禁与分层统计回归测试。"""

import csv
import json
import os
import subprocess
import sys

import pytest

import parse_result as pr  # noqa: E402  # 需 PYTHONPATH 指向 skill 根

FIX = os.path.join(os.path.dirname(__file__), "fixtures")


def _write(tmp_path, rows, header):
    path = tmp_path / "r.csv"
    with open(path, "w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)
    return str(path)


def test_all_pass_gate_ok(tmp_path):
    path = _write(
        tmp_path,
        [["c1", "PASS"], ["c2", "PASS"]],
        ["testcase_name", "precision_status"],
    )
    stats = pr.summarize(path)
    assert (stats["total"], stats["pass"], stats["fail"], stats["skip"]) == (2, 2, 0, 0)


def test_any_fail_gate_fail(tmp_path):
    path = _write(
        tmp_path,
        [["c1", "PASS"], ["c2", "FAIL"]],
        ["testcase_name", "precision_status"],
    )
    assert pr.main([path]) == 1


def test_skip_counts_and_fails_gate(tmp_path):
    path = _write(
        tmp_path,
        [["c1", "PASS"], ["c2", "SKIP"]],
        ["testcase_name", "precision_status"],
    )
    assert pr.summarize(path)["skip"] == 1
    assert pr.main([path]) == 1


def test_empty_is_fail(tmp_path):
    path = _write(tmp_path, [], ["testcase_name", "precision_status"])
    assert pr.main([path]) == 1


def test_smoke_accepts_one_pass_or_precision_fail(tmp_path):
    path = _write(tmp_path, [["c1", "PASS"]], ["testcase_name", "precision_status"])
    assert pr.main([path, "--smoke"]) == 0
    path = _write(tmp_path, [["c1", "FAIL"]], ["testcase_name", "precision_status"])
    assert pr.main([path, "--smoke"]) == 0


def test_smoke_rejects_infrastructure_status_or_wrong_count(tmp_path):
    path = _write(
        tmp_path, [["c1", "GOLDEN_FAILURE"]], ["testcase_name", "precision_status"]
    )
    assert pr.main([path, "--smoke"]) == 1
    path = _write(
        tmp_path,
        [["c1", "PASS"], ["c2", "PASS"]],
        ["testcase_name", "precision_status"],
    )
    assert pr.main([path, "--smoke"]) == 1


def test_expect_total_mismatch_fails(tmp_path):
    path = _write(tmp_path, [["c1", "PASS"]], ["testcase_name", "precision_status"])
    assert pr.main([path, "--expect-total", "2"]) == 1


def test_real_fixture_parses(tmp_path):
    stats = pr.summarize(os.path.join(FIX, "result_sample.csv"))
    assert stats["total"] >= 1


def _negative_row(
    tmp_path, calls, status="FAIL", precision="ACLNN_EXECUTE_FAILED: no plog"
):
    header = [
        "testcase_name",
        "api_name",
        "precision_status",
        "precision",
        "observed_api_calls",
    ]
    return _write(
        tmp_path, [["c1", "aclnnExample", status, precision, json.dumps(calls)]], header
    )


@pytest.mark.parametrize("code", [161001, 161002, 561001, 561002, 561103])
def test_negative_gate_accepts_workspace_rejection(tmp_path, code):
    calls = [{"api": "aclnnExampleGetWorkspaceSize", "return_code": code}]
    path = _negative_row(tmp_path, calls)
    assert pr.main([path, "--negative", "--expect-total", "1"]) == 0


def test_negative_gate_accept_codes_override(tmp_path):
    calls = [{"api": "aclnnExampleGetWorkspaceSize", "return_code": 561103}]
    path = _negative_row(tmp_path, calls)
    assert pr.main([path, "--negative", "--accept-codes", "161001,161002"]) == 1
    assert pr.main([path, "--negative", "--accept-codes", "161002,561103"]) == 0


@pytest.mark.parametrize("raw", ["", "0", "-1", "161002,0", "abc"])
def test_parse_accept_codes_rejects_invalid_values(raw):
    with pytest.raises(ValueError):
        pr.parse_accept_codes(raw)


def test_negative_gate_cli_rejects_empty_accept_codes(tmp_path):
    calls = [{"api": "aclnnExampleGetWorkspaceSize", "return_code": 161002}]
    path = _negative_row(tmp_path, calls)
    assert pr.main([path, "--negative", "--accept-codes="]) != 0
    assert pr.main([path, "--negative", "--accept-codes", ""]) != 0
    proc = subprocess.run(
        [sys.executable, pr.__file__, path, "--negative", "--accept-codes="],
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0


def test_negative_gate_logs_verify_code_and_failure_reason(tmp_path, caplog):
    header = [
        "testcase_name",
        "api_name",
        "precision_status",
        "precision",
        "observed_api_calls",
    ]
    path = _write(
        tmp_path,
        [
            [
                "c_l0",
                "aclnnExample",
                "FAIL",
                "ACLNN_EXECUTE_FAILED: no plog",
                json.dumps(
                    [{"api": "aclnnExampleGetWorkspaceSize", "return_code": 561103}]
                ),
            ],
            [
                "c_missing",
                "aclnnExample",
                "FAIL",
                "ACLNN_EXECUTE_FAILED: init error 507033",
                json.dumps([]),
            ],
        ],
        header,
    )
    with caplog.at_level("INFO"):
        assert pr.main([path, "--negative", "--expect-total", "2"]) == 1
    text = caplog.text
    assert "c_missing (no observed API call)" in text
    assert "561103(ACLNN_ERR_INNER_NULLPTR)=1" in text
    assert "VERIFY CODE" in text
    assert "c_l0=561103" in text


@pytest.mark.parametrize(
    "calls",
    [
        [],
        [{"api": "aclnnOtherGetWorkspaceSize", "return_code": 161002}],
        [{"api": "aclnnExampleGetWorkspaceSize", "return_code": 0}],
        [{"api": "aclnnExampleGetWorkspaceSize", "return_code": 361001}],
        [{"api": "aclnnExampleGetWorkspaceSize", "return_code": 561003}],
        [{"api": "aclnnExampleGetWorkspaceSize", "return_code": 561107}],
        [
            {"api": "aclnnExampleGetWorkspaceSize", "return_code": 0},
            {"api": "aclnnExample", "return_code": 561103},
        ],
    ],
)
def test_negative_gate_rejects_ambiguous_or_infra_results(tmp_path, calls):
    assert pr.main([_negative_row(tmp_path, calls), "--negative"]) == 1


@pytest.mark.parametrize(
    "status,precision",
    [
        ("SKIPPED", ""),
        ("PASS", "100%"),
        ("FAIL", "GOLDEN_FAILURE"),
        ("FAIL", "ACLNN_EXECUTE_FAILED: [ERROR] OpName:[aclnnExample_0] errno[161002]"),
    ],
)
def test_negative_gate_cannot_borrow_a_plog_error(tmp_path, status, precision):
    assert pr.main([_negative_row(tmp_path, [], status, precision), "--negative"]) == 1


def test_golden_failure_does_not_prove_rejection(tmp_path):
    calls = [{"api": "aclnnExampleGetWorkspaceSize", "return_code": 161002}]
    assert (
        pr.main(
            [_negative_row(tmp_path, calls, precision="GOLDEN_FAILURE"), "--negative"]
        )
        == 1
    )


def test_negative_gate_unexpected_pass_fails(tmp_path):
    path = _write(
        tmp_path,
        [["c1", "NO_OUTPUT"], ["c2", "PASS"]],
        ["testcase_name", "precision_status"],
    )
    assert pr.main([path, "--negative"]) == 1


def test_negative_gate_empty_fails(tmp_path):
    path = _write(tmp_path, [], ["testcase_name", "precision_status"])
    assert pr.main([path, "--negative"]) == 1


def test_negative_gate_requires_full_expected_count(tmp_path):
    calls = [{"api": "aclnnExampleGetWorkspaceSize", "return_code": 161002}]
    path = _negative_row(tmp_path, calls)
    assert pr.main([path, "--negative", "--expect-total", "1"]) == 0
    assert pr.main([path, "--negative", "--expect-total", "2"]) == 1


def _write_layer_csvs(directory):
    os.makedirs(directory, exist_ok=True)
    levels = [
        ("l0", "functional", ["op_L0_001", "op_L0_002"]),
        ("l1", "functional", ["op_L1_001"]),
    ]
    for level, suffix, names in levels:
        path = os.path.join(directory, f"aclnnOp_{level}_{suffix}.csv")
        with open(path, "w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["testcase_name"])
            writer.writerows([[name] for name in names])
    return directory


def test_by_layer_counts(tmp_path):
    directory = _write_layer_csvs(str(tmp_path / "tc"))
    path = _write(
        tmp_path,
        [["op_L0_001", "PASS"], ["op_L0_002", "FAIL"], ["op_L1_001", "PASS"]],
        ["testcase_name", "precision_status"],
    )
    assert pr.by_layer(path, directory) == []


def test_by_layer_resolves_dup_suffix(tmp_path):
    directory = _write_layer_csvs(str(tmp_path / "tc"))
    path = _write(
        tmp_path,
        [["op_L0_001", "PASS"], ["op_L0_001_aclnnOp_dup0", "FAIL"]],
        ["testcase_name", "precision_status"],
    )
    assert pr.by_layer(path, directory) == []


def test_by_layer_unmapped_reported(tmp_path):
    directory = _write_layer_csvs(str(tmp_path / "tc"))
    path = _write(
        tmp_path, [["ghost_case", "FAIL"]], ["testcase_name", "precision_status"]
    )
    assert pr.by_layer(path, directory) == ["ghost_case"]


def test_failure_words_containing_pass_tokens_do_not_pass(tmp_path):
    for status in ("NOT_PASS", "NOT_OK", "UNSUCCESSFUL", "PASS_WITH_FAILURE"):
        path = _write(
            tmp_path, [["bad", status]], ["testcase_name", "precision_status"]
        )
        assert pr.classify({"precision_status": status}) == "fail"
        assert pr.main([path]) == 1


def test_known_status_tokens_still_accept_case_and_whitespace():
    for value in ("PASS", " passed ", "True", "SUCCESS", "OK"):
        assert pr.classify({"status": value}) == "pass"
    for value in ("SKIP", " skipped ", "SOC_NOT_SUPPORT", "NOT_SUPPORT", "DISABLED"):
        assert pr.classify({"precision_status": value}) == "skip"
