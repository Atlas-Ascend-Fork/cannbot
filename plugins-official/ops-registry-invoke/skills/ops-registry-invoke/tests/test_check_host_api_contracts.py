# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Unit tests for check_host_api_contracts.py."""

from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "check_host_api_contracts.py"
SPEC = importlib.util.spec_from_file_location("check_host_api_contracts", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules["check_host_api_contracts"] = MODULE
SPEC.loader.exec_module(MODULE)


def _write_files(root: Path, files: dict[str, str]) -> Path:
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return root


class TestCheckHostApiContracts(unittest.TestCase):
    def test_infershape_bare_op_loge_catches_pre_setter_and_allows_setter_or_structured(self) -> None:
        findings = self._run_case(
            {
                "op_host/sample_infershape.cpp": (
                    "ge::graphStatus Infer(gert::InferShapeContext* ctx) {\n"
                    "    if (bad) {\n"
                    "        OP_LOGE(ctx->GetNodeName(), \"invalid input\");\n"
                    "        return ge::GRAPH_FAILED;\n"
                    "    }\n"
                    "    return ctx->SetOutputDataType(0, ge::DT_FLOAT);\n"
                    "}\n"
                ),
                "op_graph/sample_graph_infer.cpp": (
                    "ge::graphStatus InferDt(gert::InferDataTypeContext* ctx) {\n"
                    "    if (bad2) {\n"
                    "        REPORT_INPUT_ERROR(ctx->GetNodeName(), \"E10001\");\n"
                    "        OP_LOGE(ctx->GetNodeName(), \"extra log\");\n"
                    "        return ge::GRAPH_FAILED;\n"
                    "    }\n"
                    "    const auto ret = ctx->SetOutputDataType(0, ge::DT_FLOAT);\n"
                    "    if (ret != ge::GRAPH_SUCCESS) {\n"
                    "        OP_LOGE(ctx, \"failed to set output dtype\");\n"
                    "        return ret;\n"
                    "    }\n"
                    "    return ge::GRAPH_SUCCESS;\n"
                    "}\n"
                ),
            }
        )
        self.assertEqual([(f.check, f.line) for f in findings], [("infershape_bare_op_loge", 3)])

    def test_aclnn_duplicate_report_catches_ret_alias_and_cross_file_allows_positive_branch(self) -> None:
        findings = self._run_case(
            {
                "op_api/l0_helper.cpp": (
                    "bool CheckL0(const aclTensor* x) {\n"
                    "    OP_CHECK_NULL_WITH_CONTEXT(x, return false);\n"
                    "    return true;\n"
                    "}\n"
                ),
                "op_api/aclnn_sample.cpp": (
                    "aclnnStatus CheckParams(const aclTensor* x, const aclTensor* y) {\n"
                    "    CHECK_COND(CheckL0(x), ACLNN_ERR_PARAM_INVALID, \"dup1\");\n"
                    "    auto ok = CheckL0(x);\n"
                    "    if (!ok) {\n"
                    "        OP_LOGE(ACLNN_ERR_PARAM_INVALID, \"dup2\");\n"
                    "        return ACLNN_ERR_PARAM_INVALID;\n"
                    "    }\n"
                    "    if (CheckL0(x)) {\n"
                    "        if (y == nullptr) { OP_LOGE(ACLNN_ERR_PARAM_NULLPTR, \"y null\"); }\n"
                    "    }\n"
                    "    CHECK_RET(CheckL0(x), ACLNN_ERR_PARAM_INVALID);\n"
                    "    if (!CheckL0(x)) {\n"
                    "        OP_LOGE_WITHOUT_REPORT(ACLNN_ERR_PARAM_INVALID, \"ok\");\n"
                    "        return ACLNN_ERR_PARAM_INVALID;\n"
                    "    }\n"
                    "    return ACLNN_SUCCESS;\n"
                    "}\n"
                ),
            }
        )
        self.assertEqual([(f.check, f.line) for f in findings], [
            ("aclnn_duplicate_error_report", 2),
            ("aclnn_duplicate_error_report", 4),
        ])

    def test_opdef_proto_and_host_dtype_multiline_and_non_reject_routing(self) -> None:
        findings = self._run_case(
            {
                "op_host/sample_def.cpp": (
                    "class Sample : public OpDef {\n"
                    "    Sample() {\n"
                    '        this->Input("axes").DataType({ge::DT_INT32, ge::DT_INT64});\n'
                    "    }\n"
                    "};\n"
                ),
                "op_graph/sample_proto.h": (
                    "REG_OP(Sample)\n"
                    "    .INPUT(axes, TensorType({DT_INT32 /*, DT_INT64 */}))\n"
                    "    .OP_END_FACTORY_REG(Sample)\n"
                ),
                "op_host/arch35/sample_tiling.cpp": (
                    "if (axesDesc->GetDataType() != ge::DT_INT32 &&\n"
                    "    axesDesc->GetDataType() != ge::DT_INT64) {\n"
                    "    return ge::GRAPH_FAILED;\n"
                    "}\n"
                    "if (axesDesc->GetDataType() != ge::DT_INT32) {\n"
                    "    needCast = true;\n"
                    "}\n"
                    "if (axesDesc->GetDataType() != ge::DT_INT32 ||\n"
                    "    axesDesc->GetDataType() != ge::DT_INT64) {\n"
                    "    return ge::GRAPH_FAILED;\n"
                    "}\n"
                ),
            }
        )
        self.assertEqual(
            {(f.check, f.line) for f in findings},
            {("opdef_proto_dtype_mismatch", 2), ("host_single_dtype_rejection", 8)},
        )

    def test_ops_info_patch_ignores_readonly_and_respects_per_soc_configs(self) -> None:
        clean = self._run_case(
            {
                "op_host/sample_def.cpp": (
                    "class Sample : public OpDef {\n"
                    "    Sample() {\n"
                    "        OpAICoreConfig cfg910;\n"
                    "        cfg910.DynamicShapeSupportFlag(true);\n"
                    '        this->AICore().AddConfig("ascend910b", cfg910);\n'
                    "        OpAICoreConfig cfg950;\n"
                    "        cfg950.DynamicShapeSupportFlag(false);\n"
                    '        this->AICore().AddConfig("ascend950", cfg950);\n'
                    "    }\n"
                    "};\n"
                ),
                "CMakeLists.txt": "install(FILES aic-ascend950-ops-info.json DESTINATION share)\n",
                "op_host/check.py": 'assert entry["dynamicShapeSupport"]["flag"] == "true"\n',
                "op_host/inspect.sh": "grep dynamicShapeSupport aic-ascend950-ops-info.json\n",
            },
            vendor_files={
                "op_impl/ai_core/tbe/config/ascend910b/aic-ascend910b-ops-info.json": json.dumps(
                    {"Sample": {"dynamicShapeSupport": {"flag": "true"}}}
                ),
                "op_impl/ai_core/tbe/config/ascend950/aic-ascend950-ops-info.json": json.dumps(
                    {"Sample": {"dynamicShapeSupport": {"flag": "false"}}}
                ),
            },
        )
        self.assertEqual(clean, [])

    def test_ops_info_patch_catches_cmake_script_and_soc_mismatch(self) -> None:
        findings = self._run_case(
            {
                "op_host/sample_def.cpp": (
                    "class Sample : public OpDef {\n"
                    "    Sample() {\n"
                    "        OpAICoreConfig cfg;\n"
                    "        cfg.DynamicShapeSupportFlag(false);\n"
                    '        this->AICore().AddConfig("ascend950", cfg);\n'
                    "    }\n"
                    "};\n"
                ),
                "cmake/patch_hook.cmake": (
                    'execute_process(COMMAND python3 patch.py aic-ascend950-ops-info.json)\n'
                ),
                "op_host/tools/patch.py": (
                    'with open(p, "w") as f:\n'
                    '    entry["dynamicShapeSupport"] = {"flag": "true"}\n'
                    "    json.dump(data, f)\n"
                ),
            },
            vendor_files={
                "op_impl/ai_core/tbe/config/ascend950/aic-ascend950-ops-info.json": json.dumps(
                    {"Sample": {"dynamicShapeSupport": {"flag": "true"}}}
                ),
            },
        )
        self.assertEqual(len(findings), 3)
        self.assertTrue(all(f.check == "ops_info_capability_patch" for f in findings))

    def test_r2_reassigned_vars_unbraced_if_and_parenthesized_or(self) -> None:
        findings = self._run_case(
            {
                "op_host/sample_def.cpp": 'this->Input("axes").DataType({ge::DT_INT32, ge::DT_INT64});\n',
                "op_host/sample_infershape.cpp": (
                    "ge::graphStatus Infer(gert::InferShapeContext* ctx) {\n"
                    "    auto ret = ctx->SetOutputDataType(0, ge::DT_FLOAT);\n"
                    "    ret = ValidateInput(ctx);\n"
                    '    if (ret != ge::GRAPH_SUCCESS) { OP_LOGE(ctx, "bad"); return ret; }\n'
                    "    if (axesDesc->GetDataType() != ge::DT_INT32) return ge::GRAPH_FAILED;\n"
                    "    if (x == nullptr || (axesDesc->GetDataType() != ge::DT_INT32 &&\n"
                    "        axesDesc->GetDataType() != ge::DT_INT64)) { return ge::GRAPH_FAILED; }\n"
                    "    if (axesDesc->GetDataType() != ge::DT_INT32) {\n"
                    "        if (ubSize < 1024) { return ge::GRAPH_FAILED; }\n"
                    "        needCast = true;\n"
                    "    }\n"
                    "    return ge::GRAPH_SUCCESS;\n"
                    "}\n"
                ),
                "op_api/aclnn_sample.cpp": (
                    'bool CheckA(const aclTensor* x) { OP_LOGE(ACLNN_ERR_PARAM_INVALID, "a"); return false; }\n'
                    "bool Other(const aclTensor* x) { return x != nullptr; }\n"
                    "aclnnStatus CheckParams(const aclTensor* x) {\n"
                    "    auto ok = CheckA(x);\n"
                    '    CHECK_COND(ok, ACLNN_ERR_PARAM_INVALID, "dup");\n'
                    "    ok = Other(x);\n"
                    '    if (!ok) { OP_LOGE(ACLNN_ERR_PARAM_INVALID, "ok"); return ACLNN_ERR_PARAM_INVALID; }\n'
                    "    return ACLNN_SUCCESS;\n"
                    "}\n"
                ),
            }
        )
        self.assertEqual(
            {(f.check, f.line) for f in findings},
            {
                ("infershape_bare_op_loge", 4),
                ("host_single_dtype_rejection", 5),
                ("aclnn_duplicate_error_report", 5),
            },
        )

    def test_r2_cmake_sed_readonly_shell_and_exact_soc_match(self) -> None:
        findings = self._run_case(
            {
                "op_host/sample_def.cpp": (
                    "class Sample : public OpDef {\n"
                    "    Sample() {\n"
                    "        OpAICoreConfig c1; c1.DynamicShapeSupportFlag(true);\n"
                    '        this->AICore().AddConfig("ascend910", c1);\n'
                    "        OpAICoreConfig c2; c2.DynamicShapeSupportFlag(false);\n"
                    '        this->AICore().AddConfig("ascend910b", c2);\n'
                    "    }\n"
                    "};\n"
                ),
                "cmake/hook.cmake": 'execute_process(COMMAND sed -i "s/false/true/" aic-ascend950-ops-info.json)\n',
                "op_host/read.sh": (
                    "grep dynamicShapeSupport aic-ascend950-ops-info.json >/dev/null\n"
                    "jq -e . aic-ascend950-ops-info.json\n"
                ),
            },
            vendor_files={
                "op_impl/ai_core/tbe/config/ascend910/aic-ascend910-ops-info.json": json.dumps(
                    {"Sample": {"dynamicShapeSupport": {"flag": "true"}}}
                ),
                "op_impl/ai_core/tbe/config/ascend910b/aic-ascend910b-ops-info.json": json.dumps(
                    {"Sample": {"dynamicShapeSupport": {"flag": "false"}}}
                ),
            },
        )
        self.assertEqual([(f.check, f.line) for f in findings], [("ops_info_capability_patch", 1)])

    def test_r3_nested_and_ternary_and_negation_dtype_checks(self) -> None:
        findings = self._run_case(
            {
                "op_host/sample_def.cpp": (
                    "class Sample : public OpDef {\n"
                    '    this->Input("axes").DataType({ge::DT_INT32, ge::DT_INT64, ge::DT_INT16});\n'
                    "};\n"
                ),
                "op_host/sample_tiling.cpp": (
                    "ge::graphStatus Tiling(gert::TilingContext* ctx) {\n"
                    "    if (axesDesc->GetDataType() != ge::DT_INT32 && "
                    "(axesDesc->GetDataType() != ge::DT_INT64 && axesDesc->GetDataType() != ge::DT_INT16)) {\n"
                    "        return ge::GRAPH_FAILED;\n"
                    "    }\n"
                    "    if (flag ? (axesDesc->GetDataType() != ge::DT_INT32) "
                    ": (axesDesc->GetDataType() != ge::DT_INT64)) {\n"
                    "        return ge::GRAPH_FAILED;\n"
                    "    }\n"
                    "    if (!(axesDesc->GetDataType() != ge::DT_INT32)) { return ge::GRAPH_FAILED; }\n"
                    "    return ge::GRAPH_SUCCESS;\n"
                    "}\n"
                ),
            }
        )
        self.assertEqual(findings, [])

    def test_r3_eq_comparison_not_assignment_and_cmake_custom_command(self) -> None:
        findings = self._run_case(
            {
                "op_host/sample_infershape.cpp": (
                    "ge::graphStatus Infer(gert::InferShapeContext* ctx) {\n"
                    "    auto ret = ctx->SetOutputDataType(0, ge::DT_FLOAT);\n"
                    "    if (ret == ge::GRAPH_SUCCESS) return ge::GRAPH_SUCCESS;\n"
                    "    if (ret != ge::GRAPH_SUCCESS) { OP_LOGE(ctx->GetNodeName(), \"set fail\"); "
                    "return ge::GRAPH_FAILED; }\n"
                    "    return ge::GRAPH_SUCCESS;\n"
                    "}\n"
                ),
                "op_api/aclnn_sample.cpp": (
                    "bool CheckA(const aclTensor* x) { OP_LOGE(ACLNN_ERR_PARAM_INVALID, \"bad\"); return false; }\n"
                    "aclnnStatus CheckParams(const aclTensor* x) {\n"
                    "    auto ok = CheckA(x);\n"
                    "    bool isOk = (ok == true);\n"
                    "    if (!ok) { OP_LOGE(ACLNN_ERR_PARAM_INVALID, \"dup\"); return ACLNN_ERR_PARAM_INVALID; }\n"
                    "    return isOk ? ACLNN_SUCCESS : ACLNN_ERR_PARAM_INVALID;\n"
                    "}\n"
                ),
                "CMakeLists.txt": (
                    "add_custom_command(TARGET cust_optiling POST_BUILD\n"
                    "    COMMAND python3 -c \"import json\" aic-ascend950-ops-info.json)\n"
                    "add_custom_command(TARGET cust_optiling POST_BUILD\n"
                    "    COMMAND python3 -c \"import json; "
                    "json.dump({}, open('aic-ascend950-ops-info.json', 'w'))\")\n"
                ),
            }
        )
        self.assertEqual(
            [(f.check, f.path, f.line) for f in findings],
            [
                ("aclnn_duplicate_error_report", "op_api/aclnn_sample.cpp", 5),
                ("ops_info_capability_patch", "CMakeLists.txt", 3),
            ],
        )

    def test_review_op_error_check_macros_tuple_return_and_static_isolation(self) -> None:
        findings = self._run_case(
            {
                "op_api/l0_multi.cpp": (
                    "static bool CheckShape(const aclTensor* x) {\n"
                    "    OP_CHECK_DTYPE_NOT_SUPPORT(x, kList, return false);\n"
                    "    return true;\n"
                    "}\n"
                    "std::tuple<const aclTensor*, const aclTensor*> L0Op(const aclTensor* x) {\n"
                    "    OP_CHECK_SHAPE_NOT_EQUAL(x, x, return {nullptr, nullptr});\n"
                    "    return {x, x};\n"
                    "}\n"
                    "bool PublicWrap(const aclTensor* x) { return CheckShape(x); }\n"
                ),
                "op_api/aclnn_multi.cpp": (
                    "static bool CheckShape(const aclTensor* x) { return x != nullptr; }\n"
                    "static bool QuietHelper(const aclTensor* x) {\n"
                    '    OP_CHECK(x != nullptr, OP_LOGE_WITHOUT_REPORT(ACLNN_ERR_INNER, "q"), return false);\n'
                    "    return true;\n"
                    "}\n"
                    "aclnnStatus CheckParams(const aclTensor* x, const aclTensor* out) {\n"
                    '    CHECK_COND(CheckShape(x), ACLNN_ERR_PARAM_INVALID, "local static ok");\n'
                    '    CHECK_COND(QuietHelper(x), ACLNN_ERR_PARAM_INVALID, "non-reporting OP_CHECK ok");\n'
                    '    CHECK_COND(PublicWrap(x), ACLNN_ERR_PARAM_INVALID, "dup public");\n'
                    "    auto tup = L0Op(x);\n"
                    '    CHECK_COND(std::get<0>(tup) != nullptr, ACLNN_ERR_INNER, "dup std::get");\n'
                    "    auto [v0, v1] = L0Op(x);\n"
                    "    CHECK_RET(v0 != nullptr, ACLNN_ERR_INNER);\n"
                    '    CHECK_COND(v0->GetDataType() == out->GetDataType(), ACLNN_ERR_PARAM_INVALID, "prop ok");\n'
                    '    CHECK_COND(IsContiguous(v1), ACLNN_ERR_PARAM_INVALID, "helper arg ok");\n'
                    '    CHECK_COND(v1 != nullptr, ACLNN_ERR_INNER, "dup binding");\n'
                    "    return ACLNN_SUCCESS;\n"
                    "}\n"
                ),
            }
        )
        self.assertEqual(
            [(f.check, f.path, f.line) for f in findings],
            [
                ("aclnn_duplicate_error_report", "op_api/aclnn_multi.cpp", 9),
                ("aclnn_duplicate_error_report", "op_api/aclnn_multi.cpp", 11),
                ("aclnn_duplicate_error_report", "op_api/aclnn_multi.cpp", 16),
            ],
        )

    def test_review_infershape_op_check_yoda_and_basic_block_structured_errors(self) -> None:
        findings = self._run_case(
            {
                "op_host/sample_infershape.cpp": (
                    "ge::graphStatus Infer(gert::InferShapeContext* ctx, int mode) {\n"
                    "    auto ret = ctx->SetOutputDataType(0, ge::DT_FLOAT);\n"
                    '    if (ge::GRAPH_SUCCESS != ret) { OP_LOGE(ctx, "yoda ok"); return ret; }\n'
                    '    OP_CHECK_IF(ge::GRAPH_SUCCESS != ret, OP_LOGE(ctx, "macro ok"), return ret);\n'
                    '    OP_CHECK(ret == ge::GRAPH_SUCCESS, OP_LOGE(ctx, "op_check ok"), return ret);\n'
                    "    if (mode == 0) { return ge::GRAPH_SUCCESS; } else {\n"
                    '        REPORT_INPUT_ERROR(ctx, "E1"); OP_LOGE(ctx, "else ok"); return ge::GRAPH_FAILED;\n'
                    "    }\n"
                    "    switch (mode) {\n"
                    '        case ge::DT_FLOAT: REPORT_INPUT_ERROR(ctx, "E1"); return ge::GRAPH_FAILED;\n'
                    '        case ge::DT_INT32: REPORT_INPUT_ERROR(ctx, "E2"); '
                    'OP_LOGE(ctx, "ok"); return ge::GRAPH_FAILED;\n'
                    '        default: OP_LOGE(ctx, "bare default"); return ge::GRAPH_FAILED;\n'
                    "    }\n"
                    '    OP_CHECK_IF(mode < 0, OP_LOGE(ctx, "bare macro before tail"), return ge::GRAPH_FAILED);\n'
                    '    REPORT_INPUT_ERROR(ctx, "E3"); OP_LOGE(ctx, "tail ok"); return ge::GRAPH_FAILED;\n'
                    "}\n"
                ),
            }
        )
        self.assertEqual(
            [(f.check, f.line) for f in findings],
            [("infershape_bare_op_loge", 12), ("infershape_bare_op_loge", 14)],
        )

    def test_review_dtype_pairing_and_get_input_desc_index_binding(self) -> None:
        findings = self._run_case(
            {
                "op_host/sample_def.cpp": (
                    "class Sample : public OpDef {\n"
                    "    Sample() {\n"
                    '        this->Input("x1").ParamType(REQUIRED).DataType({ge::DT_FLOAT, ge::DT_FLOAT16});\n'
                    '        this->Input("bias").ParamType(OPTIONAL).DataType({ge::DT_FLOAT, ge::DT_FLOAT16});\n'
                    '        this->Input("y").ParamType(REQUIRED).DataType({ge::DT_FLOAT, ge::DT_FLOAT16});\n'
                    "    }\n"
                    "};\n"
                ),
                "op_host/sample_tiling.cpp": (
                    "ge::graphStatus Tiling(gert::TilingContext* ctx) {\n"
                    "    auto inputDesc = ctx->GetInputDesc(0);\n"
                    "    auto optDesc = ctx->GetOptionalInputDesc(1);\n"
                    "    auto afterOpt = ctx->GetInputDesc(2);\n"
                    "    if (inputDesc->GetDataType() != ge::DT_FLOAT) { return ge::GRAPH_FAILED; }\n"
                    "    if (optDesc->GetDataType() != ge::DT_FLOAT) { return ge::GRAPH_FAILED; }\n"
                    "    if (afterOpt->GetDataType() != ge::DT_FLOAT) { return ge::GRAPH_FAILED; }\n"
                    "    if (inputDesc->GetDataType() != ge::DT_FLOAT &&\n"
                    "        optDesc->GetDataType() != ge::DT_FLOAT16) { return ge::GRAPH_FAILED; }\n"
                    "    return ge::GRAPH_SUCCESS;\n"
                    "}\n"
                ),
            }
        )
        self.assertEqual(
            [(f.check, f.line) for f in findings],
            [("host_single_dtype_rejection", 5), ("host_single_dtype_rejection", 6)],
        )

    def test_review_ops_info_readonly_cmake_python_shell_vs_real_mutations(self) -> None:
        findings = self._run_case(
            {
                "CMakeLists.txt": (
                    "execute_process(COMMAND jq -e . aic-ascend950-ops-info.json)\n"
                    "execute_process(COMMAND python3 ro_check.py aic-ascend950-ops-info.json)\n"
                    'execute_process(COMMAND bash -c "grep dynamicShapeSupport aic-ascend950-ops-info.json > a.log")\n'
                    'file(WRITE aic-ascend950-ops-info.json "{}")\n'
                ),
                "op_host/ro_check.py": (
                    'flag = entry["dynamicShapeSupport"]["flag"]\n'
                    'Path("summary.log").write_text(f"dynamicShapeSupport={flag}\\n")\n'
                ),
                "op_host/mut_update.py": (
                    'with open(p, "w") as f:\n'
                    '    entry["dynamicShapeSupport"]["flag"] = "true"\n'
                    "    json.dump(data, f)\n"
                ),
                "op_host/ro.sh": (
                    "grep dynamicShapeSupport aic-ascend950-ops-info.json > check.log\n"
                    "grep dynamicShapeSupport aic-ascend950-ops-info.json | tee check.log\n"
                    "python3 ro_check.py aic-ascend950-ops-info.json\n"
                ),
                "op_host/mut.sh": (
                    "jq '.a=1' aic-ascend950-ops-info.json > tmp && mv tmp aic-ascend950-ops-info.json\n"
                ),
            }
        )
        self.assertEqual(
            {(f.check, f.path, f.line) for f in findings},
            {
                ("ops_info_capability_patch", "CMakeLists.txt", 4),
                ("ops_info_capability_patch", "op_host/mut_update.py", 2),
                ("ops_info_capability_patch", "op_host/mut.sh", 1),
            },
        )

    def test_review_anon_ns_alias_python_shell_var_and_inline_input_desc(self) -> None:
        findings = self._run_case(
            {
                "op_api/a.cpp": (
                    "namespace { bool LocalHelper(const aclTensor* x) { OP_CHECK_NOTNULL(x); return true; } }\n"
                    "aclnnStatus CheckA(const aclTensor* x, int i, bool* arr) {\n"
                    '    CHECK_COND(LocalHelper(x), ACLNN_ERR_PARAM_INVALID, "same file dup");\n'
                    "    arr[i] = LocalHelper(x);\n"
                    '    CHECK_COND(i != 0, ACLNN_ERR_PARAM_INVALID, "array index ok");\n'
                    "    return ACLNN_SUCCESS; }\n"
                ),
                "op_api/b.cpp": (
                    "namespace { bool LocalHelper(const aclTensor* x) { return x != nullptr; } }\n"
                    "aclnnStatus CheckB(const aclTensor* x) {\n"
                    '    CHECK_COND(LocalHelper(x), ACLNN_ERR_PARAM_INVALID, "cross file isolated");\n'
                    "    return ACLNN_SUCCESS; }\n"
                ),
                "op_host/sample_def.cpp": (
                    'class Sample : public OpDef { Sample() { this->Input("x").ParamType(REQUIRED); '
                    'this->Input("x").DataType({ge::DT_FLOAT, ge::DT_FLOAT16}); } };\n'
                ),
                "op_host/sample_tiling.cpp": (
                    "ge::graphStatus Tiling(gert::TilingContext* ctx) {\n"
                    "    if (ctx->GetInputDesc(0)->GetDataType() != ge::DT_FLOAT) { return ge::GRAPH_FAILED; }\n"
                    "    return ge::GRAPH_SUCCESS; }\n"
                ),
                "op_host/alias_mut.py": (
                    'with open(p, "w") as f:\n'
                    '    cap = entry["dynamicShapeSupport"]\n'
                    '    cap["flag"] = "true"\n'
                    "    json.dump(data, f)\n"
                ),
                "op_host/var_mut.sh": (
                    "F=aic-ascend950-ops-info.json\n"
                    'sed -i "s/false/true/" "$F"\n'
                ),
            }
        )
        self.assertEqual(
            {(f.check, f.path, f.line) for f in findings},
            {
                ("aclnn_duplicate_error_report", "op_api/a.cpp", 3),
                ("host_single_dtype_rejection", "op_host/sample_tiling.cpp", 2),
                ("ops_info_capability_patch", "op_host/alias_mut.py", 3),
                ("ops_info_capability_patch", "op_host/var_mut.sh", 2),
            },
        )

    def test_r4_nested_else_unbraced_if_multi_opdef_and_op_check_polarity(self) -> None:
        findings = self._run_case(
            {
                "op_host/s_infershape.cpp": (
                    "ge::graphStatus Infer(gert::InferShapeContext* ctx, bool c, bool s, int d) {\n"
                    "    if (c) {\n"
                    '        if (s) { return ge::GRAPH_SUCCESS; } else { '
                    'OP_LOGE(ctx, "e"); return ge::GRAPH_FAILED; }\n'
                    '        OP_CHECK_IF(d < 0, OP_LOGE(ctx, "m"), return ge::GRAPH_FAILED);\n'
                    '        REPORT_INPUT_ERROR(ctx, "E1"); return ge::GRAPH_FAILED;\n'
                    "    }\n"
                    '    if (s) OP_LOGE(ctx, "u");\n'
                    '    OP_CHECK_IF(c, REPORT_INPUT_ERROR(ctx, "E2"), return ge::GRAPH_FAILED);\n'
                    "    return ge::GRAPH_SUCCESS;\n"
                    "}\n"
                ),
                "op_host/multi_def.cpp": (
                    "class OpA : public OpDef { OpA() {\n"
                    '    this->Input("x").ParamType(REQUIRED).DataType({ge::DT_FLOAT, ge::DT_FLOAT16});\n'
                    '    this->Input("bias").ParamType(OPTIONAL).DataType({ge::DT_FLOAT});\n'
                    "} };\n"
                    "class OpB : public OpDef { OpB() {\n"
                    '    this->Input("x").ParamType(REQUIRED).DataType({ge::DT_FLOAT, ge::DT_FLOAT16});\n'
                    '    this->Input("y").ParamType(REQUIRED).DataType({ge::DT_FLOAT, ge::DT_FLOAT16});\n'
                    "} };\n"
                ),
                "op_host/multi_tiling.cpp": (
                    "ge::graphStatus Tiling(gert::TilingContext* ctx) {\n"
                    "    auto biasDesc = ctx->GetInputDesc(1);\n"
                    "    if (biasDesc->GetDataType() != ge::DT_FLOAT) { return ge::GRAPH_FAILED; }\n"
                    "    auto xDesc = ctx->GetInputDesc(0);\n"
                    '    OP_CHECK(xDesc->GetDataType() != ge::DT_FLOAT, OP_LOGE(ctx, "ok"), return ge::GRAPH_FAILED);\n'
                    "    return ge::GRAPH_SUCCESS;\n"
                    "}\n"
                ),
            }
        )
        self.assertEqual(
            [(f.check, f.path, f.line) for f in findings],
            [
                ("infershape_bare_op_loge", "op_host/s_infershape.cpp", 3),
                ("infershape_bare_op_loge", "op_host/s_infershape.cpp", 4),
                ("infershape_bare_op_loge", "op_host/s_infershape.cpp", 7),
            ],
        )

    def test_r4_shell_quotes_boundary_and_python_key_var_vs_readonly_report(self) -> None:
        findings = self._run_case(
            {
                "CMakeLists.txt": (
                    'execute_process(COMMAND python3 -c "import json, pathlib; '
                    "d=json.load(open('aic-ascend950-ops-info.json')); "
                    'pathlib.Path(\'summary.log\').write_text(str(len(d)))")\n'
                ),
                "op_host/ro_report.py": (
                    'cap = entry["dynamicShapeSupport"]\n'
                    'report = {"op": "Sample"}\n'
                    "report.update(cap)\n"
                    'Path("audit.json").write_text(json.dumps(report))\n'
                ),
                "op_host/var_key.py": (
                    'with open(p, "w") as f:\n'
                    '    key = "dynamicShapeSupport"\n'
                    '    entry[key] = {"flag": "true"}\n'
                    "    json.dump(data, f)\n"
                ),
                "op_host/ro_var.sh": (
                    "F=aic-ascend950-ops-info.json\n"
                    "FOO_LOG=check.log\n"
                    'grep dynamicShapeSupport "$F" > "$FOO_LOG"\n'
                ),
                "op_host/mut_py.sh": (
                    "python3 -c \"import json; json.dump({}, open('aic-ascend950-ops-info.json', 'w'))\"\n"
                ),
                "op_host/mut_mv.sh": "mv tmp.json aic-ascend950-ops-info.json 2>/dev/null\n",
                "op_host/mut_sed.sh": 'sed -ri "s#false#true#" aic-ascend950-ops-info.json\n',
            }
        )
        self.assertEqual(
            {(f.check, f.path, f.line) for f in findings},
            {
                ("ops_info_capability_patch", "op_host/var_key.py", 3),
                ("ops_info_capability_patch", "op_host/mut_py.sh", 1),
                ("ops_info_capability_patch", "op_host/mut_mv.sh", 1),
                ("ops_info_capability_patch", "op_host/mut_sed.sh", 1),
            },
        )

    def test_r5_local_dtype_var_yoda_op_check_and_long_func(self) -> None:
        pad = "".join(f"    (void)ctx;\n" for _ in range(40))
        findings = self._run_case(
            {
                "op_host/sample_def.cpp": (
                    "class SampleOp : public OpDef { SampleOp() {\n"
                    '    this->Input("x").ParamType(REQUIRED).DataType({ge::DT_FLOAT, ge::DT_FLOAT16});\n'
                    '    this->Input("bias").ParamType(REQUIRED).DataType({ge::DT_FLOAT});\n'
                    "} };\n"
                ),
                "op_host/sample_tiling.cpp": (
                    "ge::graphStatus Tiling(gert::TilingContext* ctx, bool okF, bool useBias) {\n"
                    "    auto inputDesc = ctx->GetInputDesc(0);\n"
                    "    auto xDtype = inputDesc->GetDataType();\n"
                    "    if (useBias) { auto xDtype = ctx->GetInputDesc(1)->GetDataType(); (void)xDtype; }\n"
                    + pad
                    + "    if (xDtype != ge::DT_FLOAT) { return ge::GRAPH_FAILED; }\n"
                    "    if (ge::DT_FLOAT != inputDesc->GetDataType()) { return ge::GRAPH_FAILED; }\n"
                    '    OP_CHECK(xDtype == ge::DT_FLOAT, OP_LOGE(ctx, "bad"), return ge::GRAPH_FAILED);\n'
                    '    OP_CHECK(xDtype == ge::DT_INT32, OP_LOGE(ctx, "disjoint"), return ge::GRAPH_FAILED);\n'
                    "    OP_CHECK(xDtype == ge::DT_FLOAT && okF || xDtype == ge::DT_FLOAT16,\n"
                    '        OP_LOGE(ctx, "ok_prec"), return ge::GRAPH_FAILED);\n'
                    "    auto normDt = inputDesc->GetDataType() == ge::DT_FLOAT16 ? ge::DT_FLOAT : xDtype;\n"
                    "    if (normDt != ge::DT_FLOAT) { return ge::GRAPH_FAILED; }\n"
                    "    return ge::GRAPH_SUCCESS;\n"
                    "}\n"
                ),
            }
        )
        self.assertEqual(
            {(f.check, f.path, f.line) for f in findings},
            {
                ("host_single_dtype_rejection", "op_host/sample_tiling.cpp", 45),
                ("host_single_dtype_rejection", "op_host/sample_tiling.cpp", 46),
                ("host_single_dtype_rejection", "op_host/sample_tiling.cpp", 47),
                ("host_single_dtype_rejection", "op_host/sample_tiling.cpp", 48),
            },
        )

    def test_r5_nested_yoda_callee_rhs_chain_and_cmake_info_var(self) -> None:
        findings = self._run_case(
            {
                "op_api/l0.cpp": (
                    "namespace l0op {\n"
                    "aclnnStatus CheckL0(const aclTensor* x) {\n"
                    '    OP_LOGE(ACLNN_ERR_PARAM_INVALID, "e");\n'
                    "    return ACLNN_ERR_PARAM_INVALID;\n"
                    "}\n"
                    "}\n"
                    "bool QuietCheck(const aclTensor* x) { return x != nullptr; }\n"
                ),
                "op_api/l2.cpp": (
                    "aclnnStatus Launch(const aclTensor* x, bool miss) {\n"
                    "    if (ACLNN_SUCCESS != l0op::CheckL0(GetPtr(x))) {\n"
                    '        OP_LOGE(ACLNN_ERR_PARAM_INVALID, "dup1");\n'
                    "        return ACLNN_ERR_PARAM_INVALID;\n"
                    "    }\n"
                    "    bool ok = QuietCheck(x) && (l0op::CheckL0(x) == ACLNN_SUCCESS);\n"
                    '    CHECK_COND(ok, ACLNN_ERR_PARAM_INVALID, "dup2");\n'
                    "    bool invalid = !QuietCheck(x) || l0op::CheckL0(x) != ACLNN_SUCCESS;\n"
                    "    if (!invalid && miss) {\n"
                    '        OP_LOGE(ACLNN_ERR_PARAM_INVALID, "independent");\n'
                    "        return ACLNN_ERR_PARAM_INVALID;\n"
                    "    }\n"
                    "    return ACLNN_SUCCESS;\n"
                    "}\n"
                ),
                "CMakeLists.txt": (
                    'set(OPS_INFO_JSON "${CMAKE_CURRENT_BINARY_DIR}/aic-ascend950-ops-info.json")\n'
                    'file(WRITE "summary.log" "Input: ${OPS_INFO_JSON}")\n'
                    'string(REPLACE ".json" ".bak" BACKUP "${OPS_INFO_JSON}")\n'
                    'execute_process(COMMAND sed -i "s/false/true/g" "${OPS_INFO_JSON}")\n'
                    'set(OPS_INFO_JSON "build.log")\n'
                    'file(WRITE "${OPS_INFO_JSON}" "done")\n'
                ),
            }
        )
        self.assertEqual(
            {(f.check, f.path, f.line) for f in findings},
            {
                ("aclnn_duplicate_error_report", "op_api/l2.cpp", 2),
                ("aclnn_duplicate_error_report", "op_api/l2.cpp", 7),
                ("ops_info_capability_patch", "CMakeLists.txt", 4),
            },
        )

    def test_opdef_reg_op_port_mismatch_and_clean_match(self) -> None:
        bad = self._run_case(
            {
                "op_host/reduce_min_def.cpp": (
                    "class ReduceMin : public OpDef {\n"
                    "    explicit ReduceMin(const char* name) : OpDef(name) {\n"
                    '        this->Input("self").ParamType(REQUIRED).DataType({ge::DT_FLOAT});\n'
                    '        this->Output("out").ParamType(REQUIRED).DataType({ge::DT_FLOAT});\n'
                    "    }\n};\n"
                ),
                "op_graph/reduce_min_proto.h": (
                    "REG_OP(ReduceMin)\n"
                    "    .INPUT(x, TensorType({DT_FLOAT}))\n"
                    "    .OPTIONAL_INPUT(axes, TensorType({DT_INT32}))\n"
                    "    .OUTPUT(y, TensorType({DT_FLOAT}))\n"
                    "    .OP_END_FACTORY_REG(ReduceMin)\n"
                    "REG_OP(UnrelatedBuiltin)\n"
                    "    .INPUT(z, TensorType({DT_FLOAT}))\n"
                    "    .OP_END_FACTORY_REG(UnrelatedBuiltin)\n"
                ),
            }
        )
        self.assertEqual(
            {(f.check, f.path, f.line) for f in bad},
            {("opdef_reg_op_port_mismatch", "op_graph/reduce_min_proto.h", 1)},
        )
        good = self._run_case(
            {
                "op_host/sample_def.cpp": (
                    "class Sample : public OpDef {\n"
                    "    explicit Sample(const char* name) : OpDef(name) {\n"
                    '        this->Input("x").ParamType(REQUIRED).DataType({ge::DT_FLOAT});\n'
                    '        this->Input("axes").ParamType(OPTIONAL).DataType({ge::DT_INT32});\n'
                    '        this->Output("y").ParamType(REQUIRED).DataType({ge::DT_FLOAT});\n'
                    "    }\n};\n"
                ),
                "op_graph/sample_proto.h": (
                    "REG_OP(Sample)\n"
                    "    .INPUT(x, TensorType({DT_FLOAT}))\n"
                    "    .OPTIONAL_INPUT(axes, TensorType({DT_INT32}))\n"
                    "    .OUTPUT(y, TensorType({DT_FLOAT}))\n"
                    "    .OP_END_FACTORY_REG(Sample)\n"
                ),
            }
        )
        self.assertEqual(good, [])

    def test_tiling_parse_platform_pinning_vs_runtime_tiling(self) -> None:
        bad = self._run_case(
            {
                "op_host/arch35/sample_tiling.cpp": (
                    "static ge::graphStatus TilingPrepareOp(gert::TilingParseContext* ctx) {\n"
                    "    auto* info = ctx->GetCompiledInfo<MyCompileInfo>();\n"
                    "    auto plat = platform_ascendc::PlatformAscendC(ctx->GetPlatformInfo());\n"
                    "    uint32_t cores = plat.GetCoreNumAiv();\n"
                    "    info->coreNum = cores;\n"
                    "    plat.GetCoreMemSize(platform_ascendc::CoreMemType::UB, info->ubSize);\n"
                    "    return ge::GRAPH_SUCCESS;\n"
                    "}\n"
                    "static ge::graphStatus TilingFuncOp(gert::TilingContext* ctx) {\n"
                    "    auto plat = platform_ascendc::PlatformAscendC(ctx->GetPlatformInfo());\n"
                    "    uint32_t c = plat.GetCoreNumAiv();\n"
                    "    return c > 0 ? ge::GRAPH_SUCCESS : ge::GRAPH_FAILED;\n"
                    "}\n"
                    "IMPL_OP_OPTILING(Sample).Tiling(TilingFuncOp).TilingParse<MyCompileInfo>(TilingPrepareOp);\n"
                ),
            }
        )
        self.assertEqual(
            {(f.check, f.line) for f in bad},
            {("tiling_parse_platform_pinning", 5), ("tiling_parse_platform_pinning", 6)},
        )
        good = self._run_case(
            {
                "op_host/arch35/clean_tiling.cpp": (
                    "static ge::graphStatus TilingParseClean(gert::TilingParseContext* ctx) {\n"
                    "    auto* info = ctx->GetCompiledInfo<MyCompileInfo>();\n"
                    "    auto plat = platform_ascendc::PlatformAscendC(ctx->GetPlatformInfo());\n"
                    '    OP_LOGI(ctx, "cores=%u", plat.GetCoreNumAiv());\n'
                    "    info->version = 1;\n"
                    "    return ge::GRAPH_SUCCESS;\n"
                    "}\n"
                    "IMPL_OP_OPTILING(Clean).TilingParse<MyCompileInfo>(TilingParseClean);\n"
                ),
            }
        )
        self.assertEqual(good, [])

    def test_dynamic_rank_infershape_mismatch_rejects_explicit_and_implicit(self) -> None:
        opdef_true = (
            "class Poly : public OpDef {\n"
            "    explicit Poly(const char* name) : OpDef(name) {\n"
            "        OpAICoreConfig cfg;\n"
            "        cfg.DynamicRankSupportFlag(true);\n"
            '        this->AICore().AddConfig("ascend950", cfg);\n'
            "    }\n};\n"
        )
        bad_explicit = self._run_case(
            {
                "op_host/poly_def.cpp": opdef_true,
                "op_host/poly_infershape.cpp": (
                    "ge::graphStatus InferShapePoly(gert::InferShapeContext* ctx) {\n"
                    "    auto* s = ctx->GetInputShape(0);\n"
                    "    if (IsUnknownRank(*s) || s->GetDimNum() != 2) { return ge::GRAPH_FAILED; }\n"
                    "    return ge::GRAPH_SUCCESS;\n"
                    "}\n"
                ),
            }
        )
        self.assertEqual({(f.check, f.line) for f in bad_explicit}, {("dynamic_rank_infershape_mismatch", 3)})
        bad_implicit = self._run_case(
            {
                "op_host/poly_def.cpp": opdef_true,
                "op_host/poly_infershape.cpp": (
                    "ge::graphStatus InferShapePoly(gert::InferShapeContext* ctx) {\n"
                    "    auto* s = ctx->GetInputShape(0);\n"
                    "    if (s->GetDimNum() != 2) { return ge::GRAPH_FAILED; }\n"
                    "    return ge::GRAPH_SUCCESS;\n"
                    "}\n"
                ),
            }
        )
        self.assertEqual({(f.check, f.line) for f in bad_implicit}, {("dynamic_rank_infershape_mismatch", 3)})

    def test_dynamic_rank_infershape_allows_mixed_unknown_rank_and_flag_false(self) -> None:
        opdef_true = (
            "class Poly : public OpDef {\n"
            "    explicit Poly(const char* name) : OpDef(name) {\n"
            "        OpAICoreConfig cfg;\n"
            "        cfg.DynamicRankSupportFlag(true);\n"
            '        this->AICore().AddConfig("ascend950", cfg);\n'
            "    }\n};\n"
        )
        good_mixed = self._run_case(
            {
                "op_host/poly_def.cpp": opdef_true,
                "op_host/poly_infershape.cpp": (
                    "ge::graphStatus InferShapePoly(gert::InferShapeContext* ctx) {\n"
                    "    const bool aUnk = IsUnknownRank(*ctx->GetInputShape(0));\n"
                    "    const bool bUnk = IsUnknownRank(*ctx->GetInputShape(1));\n"
                    "    if (aUnk || bUnk) {\n"
                    "        if (!(aUnk && bUnk)) { return ge::GRAPH_FAILED; }\n"
                    "        SetUnknownRankShape(ctx->GetOutputShape(0));\n"
                    "        return ge::GRAPH_SUCCESS;\n"
                    "    }\n"
                    "    if (ctx->GetInputShape(0)->GetDimNum() != 4) { return ge::GRAPH_FAILED; }\n"
                    "    return ge::GRAPH_SUCCESS;\n"
                    "}\n"
                ),
            }
        )
        self.assertEqual(good_mixed, [])
        good_flag_false = self._run_case(
            {
                "op_host/poly_def.cpp": opdef_true.replace("true", "false"),
                "op_host/poly_infershape.cpp": (
                    "ge::graphStatus InferShapePoly(gert::InferShapeContext* ctx) {\n"
                    "    if (IsUnknownRank(*ctx->GetInputShape(0))) { return ge::GRAPH_FAILED; }\n"
                    "    return ge::GRAPH_SUCCESS;\n"
                    "}\n"
                ),
            }
        )
        self.assertEqual(good_flag_false, [])

    def test_review_split_param_type_readonly_compile_info_and_inline_rank_guard(self) -> None:
        findings = self._run_case(
            {
                "op_host/sample_def.cpp": (
                    "class Sample : public OpDef {\n"
                    "    explicit Sample(const char* name) : OpDef(name) {\n"
                    '        this->Input("bias").ParamType(OPTIONAL);\n'
                    '        this->Input("bias").DataType({ge::DT_FLOAT});\n'
                    '        this->Output("y").DataType({ge::DT_FLOAT});\n'
                    "        OpAICoreConfig cfg;\n"
                    "        cfg.DynamicRankSupportFlag(true);\n"
                    '        this->AICore().AddConfig("ascend950", cfg);\n'
                    "    }\n};\n"
                ),
                "op_graph/sample_proto.h": (
                    "REG_OP(Sample)\n"
                    "    .OPTIONAL_INPUT(bias, TensorType({DT_FLOAT}))\n"
                    "    .OUTPUT(y, TensorType({DT_FLOAT}))\n"
                    "    .OP_END_FACTORY_REG(Sample)\n"
                ),
                "op_host/arch35/sample_tiling.cpp": (
                    "static ge::graphStatus TilingParseReadOnly(gert::TilingParseContext* ctx) {\n"
                    "    auto* info = ctx->GetCompiledInfo<MyCompileInfo>();\n"
                    "    auto plat = platform_ascendc::PlatformAscendC(ctx->GetPlatformInfo());\n"
                    "    uint64_t sz = info->attr;\n"
                    "    plat.GetCoreMemSize(platform_ascendc::CoreMemType::UB, sz);\n"
                    '    OP_LOGI(ctx, "%lu", sz);\n'
                    "    if (info->coreNum == plat.GetCoreNumAiv()) { return ge::GRAPH_SUCCESS; }\n"
                    "    return ge::GRAPH_SUCCESS;\n"
                    "}\n"
                    "IMPL_OP_OPTILING(Sample).TilingParse<MyCompileInfo>(TilingParseReadOnly);\n"
                ),
                "op_host/sample_infershape.cpp": (
                    "ge::graphStatus InferShapeSample(gert::InferShapeContext* ctx) {\n"
                    "    auto* s = ctx->GetInputShape(0);\n"
                    "    if (!IsUnknownRank(*s) && s->GetDimNum() != 2) { return ge::GRAPH_FAILED; }\n"
                    '    OP_CHECK(IsUnknownRank(*s) || s->GetDimNum() == 2, OP_LOGE_FOR_INVALID_SHAPE(ctx, "e"),'
                    " return ge::GRAPH_FAILED);\n"
                    "    return ge::GRAPH_SUCCESS;\n"
                    "}\n"
                ),
            }
        )
        self.assertEqual(findings, [])

    def test_cli_json_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            op_dir = _write_files(
                Path(tmp),
                {"op_host/clean_def.cpp": 'this->Input("x").DataType({ge::DT_FLOAT});\n'},
            )
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = MODULE.main(["--op-dir", str(op_dir), "--json"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(buf.getvalue())["status"], "PASS")

    def _run_case(self, files: dict[str, str], vendor_files: dict[str, str] | None = None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            op_dir = _write_files(root / "op", files)
            vendor_dir = _write_files(root / "vendor", vendor_files) if vendor_files else None
            return MODULE.run_checks(op_dir, vendor_dir=vendor_dir)


if __name__ == "__main__":
    unittest.main()
