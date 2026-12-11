#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""check_onnx_source.py 回归测试（纯本地证据，不需要 CANN/NPU）。"""

import csv
import importlib.util
import json
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_SPEC = importlib.util.spec_from_file_location(
    "check_onnx_source", str(_HERE.parent / "scripts" / "check_onnx_source.py")
)
cos = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(cos)

HASH = "a" * 64


def _write_result(path, names, column="eager_kernel_details"):
    details = json.dumps([{"name": name} for name in names])
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["testcase_name", column, "precision_status"])
        writer.writerow(["case", details, "PASS"])


def _write_log(path, names):
    path.write_text(
        "".join(f"Aicore kernel generate bin_name: {name}\n" for name in names),
        encoding="utf-8",
    )


def _write_columns(path, columns, values):
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["testcase_name"] + columns)
        writer.writerow(["case"] + values)


def _write_vendor(path, payload):
    meta = path / "op_impl" / "ai_core" / "kernel" / "ascend910" / "abs" / "meta.json"
    meta.parent.mkdir(parents=True)
    meta.write_text(json.dumps(payload), encoding="utf-8")


def _args(
    tmp_path,
    optype="Abs",
    unique=False,
    result="result.csv",
    log="ttk.log",
    vendor="vendor",
):
    args = [
        "--result",
        str(tmp_path / result),
        "--log",
        str(tmp_path / log),
        "--vendor",
        str(tmp_path / vendor),
        "--optype",
        optype,
    ]
    if unique:
        args.append("--unique-optype")
    return args


def test_unique_optype_pass(tmp_path):
    _write_result(tmp_path / "result.csv", ["AbsCustom"])
    _write_log(tmp_path / "ttk.log", ["te_abs_custom_" + HASH])
    _write_vendor(tmp_path / "vendor", {"kernelName": "AbsCustom_abcdefghi"})
    assert cos.main(_args(tmp_path, optype="AbsCustom", unique=True)) == 0


def test_unique_optype_bare_metadata_is_not_proven(tmp_path):
    _write_result(tmp_path / "result.csv", ["AbsCustom"])
    _write_log(tmp_path / "ttk.log", ["te_abs_custom_" + HASH])
    _write_vendor(tmp_path / "vendor", {"kernelName": "AbsCustom"})
    assert cos.main(_args(tmp_path, optype="AbsCustom", unique=True)) == 2


def test_unique_optype_without_result_evidence_is_not_proven(tmp_path):
    _write_result(tmp_path / "result.csv", ["Abs"])
    _write_log(tmp_path / "ttk.log", ["AbsCustom_abcdefghi"])
    _write_vendor(tmp_path / "vendor", {"kernelName": "AbsCustom_abcdefghi"})
    assert cos.main(_args(tmp_path, optype="AbsCustom", unique=True)) == 2


def test_unique_optype_token_boundary_rejects_substrings(tmp_path):
    _write_vendor(tmp_path / "vendor", {"kernelName": "AbsCustom_abcdefghi"})
    _write_log(tmp_path / "ttk.log", [])
    for name in ("AbsCustomized", "MyAbsCustom", "AbsCustom2"):
        _write_result(tmp_path / "result.csv", [name])
        assert cos.main(_args(tmp_path, optype="AbsCustom", unique=True)) == 2


def test_unique_optype_token_boundary_accepts_delimited_name(tmp_path):
    _write_result(tmp_path / "result.csv", ["model/AbsCustom/kernel"])
    _write_log(tmp_path / "ttk.log", [])
    _write_vendor(tmp_path / "vendor", {"kernelName": "AbsCustom_abcdefghi"})
    assert cos.main(_args(tmp_path, optype="AbsCustom", unique=True)) == 0


def test_builtin_generic_vendor_metadata_is_not_proven(tmp_path):
    _write_result(tmp_path / "result.csv", ["Abs"])
    _write_log(tmp_path / "ttk.log", ["te_abs_" + HASH + "_AicoreKernel"])
    _write_vendor(tmp_path / "vendor", {"kernelName": "Abs"})
    assert cos.main(_args(tmp_path, optype="Abs")) == 2


def test_normal_metadata_match_pass(tmp_path):
    _write_result(tmp_path / "result.csv", ["Abs"])
    _write_log(tmp_path / "ttk.log", ["te_abs_" + HASH + "_AicoreKernel"])
    _write_vendor(
        tmp_path / "vendor", {"kernelName": "te_abs_" + HASH + "_AicoreKernel"}
    )
    assert cos.main(_args(tmp_path, optype="Abs")) == 0


def test_normal_metadata_match_pass_on_result_evidence(tmp_path):
    _write_result(tmp_path / "result.csv", ["Abs_abcdefghi"])
    _write_log(tmp_path / "ttk.log", [])
    _write_vendor(tmp_path / "vendor", {"kernelName": "Abs_abcdefghi"})
    assert cos.main(_args(tmp_path, optype="Abs")) == 0


def test_normal_metadata_bin_file_name_is_used(tmp_path):
    _write_result(tmp_path / "result.csv", ["Abs"])
    _write_log(tmp_path / "ttk.log", ["Abs_kernel_abcdefgh"])
    _write_vendor(tmp_path / "vendor", {"binFileName": "Abs_kernel_abcdefgh"})
    assert cos.main(_args(tmp_path, optype="Abs")) == 0


def test_normal_metadata_kernel_list_is_used(tmp_path):
    _write_result(tmp_path / "result.csv", ["Abs_abcdefghi"])
    _write_log(tmp_path / "ttk.log", [])
    _write_vendor(
        tmp_path / "vendor", {"kernelList": [{"kernelName": "Abs_abcdefghi"}]}
    )
    assert cos.main(_args(tmp_path, optype="Abs")) == 0


def test_sha256_metadata_is_parsed_but_does_not_prove(tmp_path):
    _write_result(tmp_path / "result.csv", ["Abs"])
    _write_log(tmp_path / "ttk.log", ["Abs"])
    _write_vendor(tmp_path / "vendor", {"sha256": HASH})
    assert cos.main(_args(tmp_path, optype="Abs")) == 2


def test_normal_metadata_token_boundary_rejects_glued_substring(tmp_path):
    entry = "te_abs_" + HASH + "_AicoreKernel"
    _write_result(tmp_path / "result.csv", ["Abs"])
    _write_log(tmp_path / "ttk.log", ["X" + entry])
    _write_vendor(tmp_path / "vendor", {"kernelName": entry})
    assert cos.main(_args(tmp_path, optype="Abs")) == 2


def test_result_evidence_scans_all_kernel_details_columns(tmp_path):
    _write_columns(
        tmp_path / "result.csv",
        ["eager_kernel_details", "graph_dyn_kernel_details", "other"],
        [
            json.dumps([{"name": "Unrelated_aaaaaaaa"}]),
            json.dumps([{"kernel_name": "AbsCustom"}]),
            json.dumps([{"name": "Unrelated_bbbbbbbb"}]),
        ],
    )
    _write_log(tmp_path / "ttk.log", [])
    _write_vendor(tmp_path / "vendor", {"kernelName": "AbsCustom_abcdefghi"})
    assert cos.main(_args(tmp_path, optype="AbsCustom", unique=True)) == 0


def test_non_kernel_details_columns_are_ignored(tmp_path):
    _write_columns(
        tmp_path / "result.csv",
        ["eager_kernel_details", "other"],
        [
            json.dumps([{"name": "Unrelated_aaaaaaaa"}]),
            json.dumps([{"name": "AbsCustom"}]),
        ],
    )
    _write_log(tmp_path / "ttk.log", [])
    _write_vendor(tmp_path / "vendor", {"kernelName": "AbsCustom_abcdefghi"})
    assert cos.main(_args(tmp_path, optype="AbsCustom", unique=True)) == 2


def test_result_evidence_falls_back_to_name_regex(tmp_path):
    with open(tmp_path / "result.csv", "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["testcase_name", "eager_kernel_details"])
        writer.writerow(["case", '[{"name": "AbsCustom", "total": 1.0}'])
    _write_log(tmp_path / "ttk.log", [])
    _write_vendor(tmp_path / "vendor", {"kernelName": "AbsCustom_abcdefghi"})
    assert cos.main(_args(tmp_path, optype="AbsCustom", unique=True)) == 0


def test_missing_vendor_directory_is_environment_defect(tmp_path):
    _write_result(tmp_path / "result.csv", ["AbsCustom"])
    _write_log(tmp_path / "ttk.log", ["AbsCustom_abcdefghi"])
    assert cos.main(_args(tmp_path, optype="AbsCustom", unique=True)) == 1
    assert cos.main(_args(tmp_path, optype="AbsCustom")) == 1


def test_missing_op_impl_metadata_is_environment_defect(tmp_path):
    (tmp_path / "vendor").mkdir()
    _write_result(tmp_path / "result.csv", ["AbsCustom"])
    _write_log(tmp_path / "ttk.log", ["AbsCustom_abcdefghi"])
    assert cos.main(_args(tmp_path, optype="AbsCustom", unique=True)) == 1
    assert cos.main(_args(tmp_path, optype="AbsCustom")) == 1


def test_empty_op_impl_metadata_is_environment_defect(tmp_path):
    (tmp_path / "vendor" / "op_impl").mkdir(parents=True)
    _write_result(tmp_path / "result.csv", ["AbsCustom"])
    _write_log(tmp_path / "ttk.log", ["AbsCustom_abcdefghi"])
    assert cos.main(_args(tmp_path, optype="AbsCustom")) == 1


def test_missing_required_argument_is_environment_defect(tmp_path):
    _write_vendor(tmp_path / "vendor", {"kernelName": "Abs_abcdefghi"})
    args = _args(tmp_path)
    args = args[: args.index("--result")] + args[args.index("--result") + 2:]
    assert cos.main(args) == 1


def test_missing_log_file_is_environment_defect(tmp_path):
    _write_result(tmp_path / "result.csv", ["Abs_abcdefghi"])
    _write_vendor(tmp_path / "vendor", {"kernelName": "Abs_abcdefghi"})
    assert cos.main(_args(tmp_path, optype="Abs")) == 1


def test_empty_evidence_is_environment_defect(tmp_path):
    _write_result(tmp_path / "result.csv", [])
    _write_log(tmp_path / "ttk.log", [])
    _write_vendor(tmp_path / "vendor", {"kernelName": "Abs_abcdefghi"})
    assert cos.main(_args(tmp_path, optype="Abs")) == 1
