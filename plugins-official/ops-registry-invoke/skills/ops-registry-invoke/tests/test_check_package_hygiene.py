#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Unit tests for check_package_hygiene.py."""

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "check_package_hygiene.py"
SPEC = importlib.util.spec_from_file_location("check_package_hygiene", SCRIPT_PATH)
MOD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MOD)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


GOOD_RUN_SH = """#!/bin/bash
set -e
echo "Usage: bash build.sh --soc=<soc> && ./build/custom_opp_ubuntu_$(uname -m).run"
if [ -n "${ASCEND_CUSTOM_OPP_PATH:-}" ]; then
    IFS=':' read -ra OPP_ENTRIES <<< "${ASCEND_CUSTOM_OPP_PATH}"
    for entry in "${OPP_ENTRIES[@]}"; do
        [ -n "${entry}" ] && [ -d "${entry}/op_api/lib" ] && VENDOR_LIB_DIR="${entry}/op_api/lib" && break
    done
fi
"""

GOOD_MAPFILE_RUN_SH = """#!/bin/bash
set -e
if [ -n "${ASCEND_CUSTOM_OPP_PATH:-}" ]; then
    mapfile -td : OPP_ENTRIES <<< "${ASCEND_CUSTOM_OPP_PATH}:"
    for entry in "${OPP_ENTRIES[@]}"; do
        [ -n "${entry}" ] && [ -d "${entry}/op_api/lib" ] && VENDOR_LIB_DIR="${entry}/op_api/lib" && break
    done
fi
"""

CLEAN_ACLNN_RUN_SH = """#!/bin/bash
set -e
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
echo "Running C++ ACLNN tests"
"""


class TestCheckPackageHygiene(unittest.TestCase):
    def test_catches_all_template_residues(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            op_dir = root / "op"
            _write(
                op_dir / "framework/onnx/demo_op_onnx_plugin.cpp",
                'REGISTER_CUSTOM_OP("DemoOp").OriginOpType({"ai.onnx::7::Add"});\n',
            )
            _write(op_dir / "tests/aclnn/torch/torch_adapter.cpp", "// add template\n")
            _write(
                op_dir / "tests/aclnn/run.sh",
                '#!/bin/bash\ncase $1 in --torch) USE_TORCH=1;; esac\nTORCH_DIR="${SCRIPT_DIR}/torch"\n',
            )
            _write(op_dir / "tests/ut/op_host/test_op_host_main.cpp", "int main() { return 0; }\n")
            _write(
                op_dir / "examples/run.sh",
                '#!/bin/bash\necho "./build/custom_opp_ubuntu_aarch64.run"\n'
                'VENDOR_LIB_DIR="${ASCEND_CUSTOM_OPP_PATH}/op_api/lib"\n',
            )
            golden = _write(
                root / "golden.py",
                '__spec__ = {"DemoOp": "DemoSpec", "aclnnDemoOp": "DemoSpec"}\n',
            )

            findings = MOD.run_checks(op_dir=op_dir, op_name="demo_op", golden=golden)
            checks = {f["check"] for f in findings}
            self.assertEqual(
                checks,
                {
                    "onnx_add_demo",
                    "stale_aclnn_torch_template",
                    "stale_aclnn_torch_runner",
                    "empty_tests_ut_shell",
                    "examples_run_sh_hardcoded_arch",
                    "examples_run_sh_opp_path",
                    "golden_torch_alias",
                },
            )

    def test_dangling_framework_cmake_fails_and_guarded_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            op_bad = root / "op_bad"
            _write(op_bad / "framework/CMakeLists.txt", "add_subdirectory(onnx)\n")
            findings = MOD.run_checks(op_dir=op_bad, op_name="demo_op")
            self.assertEqual([f["check"] for f in findings], ["dangling_framework_onnx_cmake"])

            op_guarded = root / "op_guarded"
            _write(
                op_guarded / "framework/CMakeLists.txt",
                'if(EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/onnx/CMakeLists.txt")\n'
                "    add_subdirectory(onnx)\n"
                "endif()\n",
            )
            self.assertEqual(MOD.run_checks(op_dir=op_guarded, op_name="demo_op"), [])

    def test_clean_package_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            op_dir = root / "op"
            _write(op_dir / "examples/run.sh", GOOD_RUN_SH)
            _write(op_dir / "tests/aclnn/run.sh", CLEAN_ACLNN_RUN_SH)
            _write(op_dir / "tests/aclnn/test_aclnn.cpp", "int main() { return 0; }\n")
            _write(op_dir / "tests/tiling/test_tiling_gtest.cpp", "TEST_F(DemoTiling, Basic) {}\n")
            golden = _write(
                root / "golden.py",
                'class DemoSpec:\n    pass\n'
                '__spec__ = {"DemoOp": "DemoSpec", "demo_op": "DemoSpec", '
                '"aclnnDemoOp": "DemoSpec", "torch.ops.custom.demo_op": "DemoSpec"}\n',
            )

            self.assertEqual(MOD.run_checks(op_dir=op_dir, op_name="demo_op", golden=golden), [])

    def test_golden_spec_class_name_and_type_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mismatch = _write(
                root / "mismatch.py",
                '__spec__ = {"demo": "Spec", "torch.ops.custom.demo": "Other"}\n',
            )
            self.assertEqual(
                [f["check"] for f in MOD.run_checks(op_name="demo", golden=mismatch)],
                ["golden_torch_alias"],
            )

            non_str = _write(
                root / "non_str.py",
                'class Spec: pass\n__spec__ = {"demo": "Spec", "torch.ops.custom.demo": Spec}\n',
            )
            self.assertEqual(
                [f["check"] for f in MOD.run_checks(op_name="demo", golden=non_str)],
                ["golden_torch_alias"],
            )

            good = _write(
                root / "good.py",
                'class Spec:\n    pass\n__spec__ = {"demo": "Spec", "torch.ops.custom.demo": "Spec"}\n',
            )
            self.assertEqual(MOD.run_checks(op_name="demo", golden=good), [])

    def test_mapfile_accepted_and_unrelated_ifs_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            op_mapfile = root / "op_mapfile"
            _write(op_mapfile / "examples/run.sh", GOOD_MAPFILE_RUN_SH)
            self.assertEqual(MOD.run_checks(op_dir=op_mapfile, op_name="demo_op"), [])

            op_fake_split = root / "op_fake_split"
            _write(
                op_fake_split / "examples/run.sh",
                '#!/bin/bash\n'
                'IFS=":" read -ra OTHER_DIRS <<< "${PATH}"\n'
                'if [ -d "${ASCEND_CUSTOM_OPP_PATH}" ]; then VENDOR="${ASCEND_CUSTOM_OPP_PATH}"; fi\n',
            )
            findings = MOD.run_checks(op_dir=op_fake_split, op_name="demo_op")
            self.assertEqual([f["check"] for f in findings], ["examples_run_sh_opp_path"])

    def test_ifs_colon_split_quoted_for_rejected_and_multiline_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._assert_run_sh_cases(
                root,
                {
                    "quoted_ml": (
                        'IFS=":"\nfor d in "${ASCEND_CUSTOM_OPP_PATH}"; do\n'
                        '  [ -d "${d}/op_api/lib" ] && VENDOR="${d}/op_api/lib"\ndone\n'
                    ),
                    "quoted_sl": 'IFS=":"; for d in "${ASCEND_CUSTOM_OPP_PATH}"; do echo "${d}"; done\n',
                    "ifs_reset": (
                        'OLD_IFS="$IFS"\nIFS=":"\nIFS="$OLD_IFS"\n'
                        'for d in ${ASCEND_CUSTOM_OPP_PATH}; do echo "${d}"; done\n'
                    ),
                },
                expect_ok=False,
            )
            self._assert_run_sh_cases(
                root,
                {
                    "ml_read": (
                        'OLD_IFS="$IFS"\nIFS=\':\'\n'
                        'read -ra dirs <<< "${ASCEND_CUSTOM_OPP_PATH}"\nIFS="$OLD_IFS"\n'
                    ),
                    "ml_unquoted": (
                        "IFS=':'\nset -f\nfor d in ${ASCEND_CUSTOM_OPP_PATH}; do\n"
                        '  [ -n "${d}" ] && VENDOR="${d}"\ndone\n'
                    ),
                },
                expect_ok=True,
            )

    def test_ifs_scalar_read_scoped_reset_comments_and_nested_quotes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._assert_run_sh_cases(
                root,
                {
                    "scalar_read": 'IFS=:\nread -r dirs <<< "${ASCEND_CUSTOM_OPP_PATH}"\n',
                    "same_line_reset": "IFS=:; IFS=; for d in ${ASCEND_CUSTOM_OPP_PATH}; do echo $d; done\n",
                    "scoped_empty_ifs": 'IFS=:\nIFS= read -ra dirs <<< "${ASCEND_CUSTOM_OPP_PATH}"\n',
                    "unset_ifs": "IFS=:\nunset IFS\nfor d in ${ASCEND_CUSTOM_OPP_PATH}; do echo $d; done\n",
                    "comment_read": 'IFS=:\nfor d in "${ASCEND_CUSTOM_OPP_PATH}"; do # read -ra\n  echo $d\ndone\n',
                    "nested_cmdsub": 'IFS=:\nfor d in "$(printf %s "${ASCEND_CUSTOM_OPP_PATH}")"; do echo $d; done\n',
                    "quoted_param_sub": 'for d in "${ASCEND_CUSTOM_OPP_PATH//:/ }"; do echo $d; done\n',
                },
                expect_ok=False,
            )
            self._assert_run_sh_cases(
                root,
                {
                    "scoped_other_read": (
                        "IFS=:\nIFS= read -r line < /dev/null\n"
                        "for d in ${ASCEND_CUSTOM_OPP_PATH}; do echo $d; done\n"
                    ),
                    "inline_comment": "IFS=: # split vendors\nfor d in ${ASCEND_CUSTOM_OPP_PATH}; do echo $d; done\n",
                    "local_ifs": "f() {\n  local IFS=:\n  for d in ${ASCEND_CUSTOM_OPP_PATH}; do echo $d; done\n}\n",
                    "unquoted_param_sub": "for d in ${ASCEND_CUSTOM_OPP_PATH//:/ }; do echo $d; done\n",
                },
                expect_ok=True,
            )

    def test_golden_alias_only_mixed_target_reassignment_and_onnx_cmake_edge_cases(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            alias_only = _write(root / "alias_only.py", '__spec__ = {"torch.ops.custom.demo": "DemoSpec"}\n')
            self.assertEqual(
                [f["check"] for f in MOD.run_checks(op_name="demo", golden=alias_only)],
                ["golden_torch_alias"],
            )
            mixed = _write(
                root / "mixed.py",
                '__spec__ = {"demo": "DemoSpec", "other": "OtherSpec", "torch.ops.custom.demo": "OtherSpec"}\n',
            )
            self.assertEqual(
                [f["check"] for f in MOD.run_checks(op_name="demo", golden=mixed)],
                ["golden_torch_alias"],
            )
            overwritten = _write(
                root / "overwritten.py",
                '__spec__ = {"demo": "DemoSpec", "torch.ops.custom.demo": "DemoSpec"}\n'
                '__spec__ = {"demo": "DemoSpec"}\n',
            )
            self.assertEqual(
                [f["check"] for f in MOD.run_checks(op_name="demo", golden=overwritten)],
                ["golden_torch_alias"],
            )
            op_commented = root / "op_commented"
            _write(
                op_commented / "framework/onnx/mul_plugin.cpp",
                '// REGISTER_CUSTOM_OP("Mul").OriginOpType({"ai.onnx::7::Add"});\n'
                'REGISTER_CUSTOM_OP("Mul").OriginOpType({"ai.onnx::7::Mul"});\n',
            )
            self.assertEqual(MOD.run_checks(op_dir=op_commented, op_name="mul"), [])
            op_cmake_bad = root / "op_cmake_bad"
            _write(
                op_cmake_bad / "framework/CMakeLists.txt",
                'if(EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/onnx")\nendif()\nadd_subdirectory("onnx")\n',
            )
            self.assertEqual(
                [f["check"] for f in MOD.run_checks(op_dir=op_cmake_bad, op_name="mul")],
                ["dangling_framework_onnx_cmake"],
            )

    def test_r2_bash_trim_local_scope_and_delim_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._assert_run_sh_cases(
                root,
                {
                    "trim_loop": (
                        'paths="${ASCEND_CUSTOM_OPP_PATH}:"\nwhile [[ $paths == *:* ]]; do\n'
                        '  dir="${paths%%:*}"\n  paths="${paths#*:}"\ndone\n'
                    ),
                    "delim_loop": (
                        'while IFS= read -r -d : d; do\n  [ -n "$d" ] && VENDOR="$d"\n'
                        'done <<< "${ASCEND_CUSTOM_OPP_PATH}:"\n'
                    ),
                },
                expect_ok=True,
            )
            self._assert_run_sh_cases(
                root,
                {
                    "local_leak": (
                        'split_other() {\n  local IFS=:\n  read -ra parts <<< "$PATH"\n}\n'
                        'split_other\nfor d in ${ASCEND_CUSTOM_OPP_PATH}; do echo "$d"; done\n'
                    ),
                    "space_reset": 'IFS=:; IFS=" "; for d in ${ASCEND_CUSTOM_OPP_PATH}; do echo "$d"; done\n',
                },
                expect_ok=False,
            )

    def test_r2_multiline_cmake_and_nonliteral_spec(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            op_ml_cmake = root / "op_ml_cmake"
            _write(op_ml_cmake / "framework/CMakeLists.txt", "add_subdirectory(\n    onnx\n)\n")
            self.assertEqual(
                [f["check"] for f in MOD.run_checks(op_dir=op_ml_cmake, op_name="mul")],
                ["dangling_framework_onnx_cmake"],
            )
            op_else_cmake = root / "op_else_cmake"
            _write(
                op_else_cmake / "framework/CMakeLists.txt",
                'if(EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/onnx")\nelse()\n    add_subdirectory(onnx)\nendif()\n',
            )
            self.assertEqual(
                [f["check"] for f in MOD.run_checks(op_dir=op_else_cmake, op_name="mul")],
                ["dangling_framework_onnx_cmake"],
            )
            non_lit = _write(
                root / "non_lit.py",
                '__spec__ = {"demo": "Spec", "torch.ops.custom.demo": "Spec"}\n__spec__ = dict(demo="Spec")\n',
            )
            self.assertEqual(
                [f["check"] for f in MOD.run_checks(op_name="demo", golden=non_lit)],
                ["golden_torch_alias"],
            )
            unrelated = _write(
                root / "unrelated.py",
                '__spec__ = {"other": "OtherSpec", "torch.ops.custom.demo": "OtherSpec"}\n',
            )
            self.assertEqual(
                [f["check"] for f in MOD.run_checks(op_name="demo", golden=unrelated)],
                ["golden_torch_alias"],
            )

    def test_legitimate_add_op_allow_flag_and_real_ut_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            op_add = root / "op_add"
            _write(
                op_add / "framework/onnx/add_onnx_plugin.cpp",
                'REGISTER_CUSTOM_OP("Add").OriginOpType({"ai.onnx::7::Add"});\n',
            )
            self.assertEqual(MOD.run_checks(op_dir=op_add, op_name="add"), [])
            self.assertEqual(
                MOD.run_checks(op_dir=op_add, op_name="custom_add", allow_onnx_add=True),
                [],
            )

            op_real = root / "op_real"
            _write(
                op_real / "framework/onnx/sample_onnx_plugin.cpp",
                'REGISTER_CUSTOM_OP("SampleOp").OriginOpType({"ai.onnx::11::SampleOp"});\n',
            )
            _write(
                op_real / "tests/ut/op_host/test_sample_tiling.cpp",
                "TEST_F(SampleTilingTest, BasicShape) { EXPECT_TRUE(true); }\n",
            )
            self.assertEqual(MOD.run_checks(op_dir=op_real, op_name="sample_op"), [])

    def test_examples_run_sh_missing_opp_path_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            op_dir = Path(tmp) / "op"
            _write(
                op_dir / "examples/run.sh",
                '#!/bin/bash\nVENDOR_LIB_DIR=$(find "${ASCEND_HOME_PATH}/opp/vendors" -name lib)\n',
            )
            findings = MOD.run_checks(op_dir=op_dir, op_name="demo_op")
            self.assertEqual([f["check"] for f in findings], ["examples_run_sh_opp_path"])

    def test_cli_standalone_golden_and_json_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            golden = _write(
                root / "golden.py",
                'class DemoSpec:\n    pass\n'
                '__spec__ = {"DemoOp": "DemoSpec", "torch.ops.custom.demo_op": "DemoSpec"}\n',
            )
            proc = subprocess.run(
                [sys.executable, str(SCRIPT_PATH), "--golden", str(golden), "--op-name", "demo_op", "--json"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["status"], "PASS")
            self.assertIsNone(payload["op_dir"])

            proc_err = subprocess.run(
                [sys.executable, str(SCRIPT_PATH), "--op-name", "demo_op"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_err.returncode, 2)

    def test_commented_ut_cmake_guards_and_subdir_variants(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            op_commented_ut = root / "op_commented_ut"
            _write(
                op_commented_ut / "tests/ut/op_host/test_demo.cpp",
                "/*\nTEST_F(DemoSuite, Disabled) { EXPECT_TRUE(true); }\n*/\n// TEST(Demo, Skipped) {}\n",
            )
            self.assertEqual(
                [f["check"] for f in MOD.run_checks(op_dir=op_commented_ut, op_name="demo")],
                ["empty_tests_ut_shell"],
            )

            op_not_exists_else = root / "op_not_exists_else"
            _write(
                op_not_exists_else / "framework/CMakeLists.txt",
                'if(NOT EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/onnx/CMakeLists.txt")\n'
                '    message(STATUS "skip onnx")\nelse()\n    add_subdirectory(onnx)\nendif()\n',
            )
            self.assertEqual(MOD.run_checks(op_dir=op_not_exists_else, op_name="demo"), [])

            op_nested_parens = root / "op_nested_parens"
            _write(
                op_nested_parens / "framework/CMakeLists.txt",
                'if((EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/onnx/CMakeLists.txt") AND ENABLE_ONNX)\n'
                "    add_subdirectory(${CMAKE_CURRENT_SOURCE_DIR}/onnx EXCLUDE_FROM_ALL)\nendif()\n",
            )
            self.assertEqual(MOD.run_checks(op_dir=op_nested_parens, op_name="demo"), [])

            for name, body in {
                "var_path": "add_subdirectory(${CMAKE_CURRENT_SOURCE_DIR}/onnx)\n",
                "extra_opt": "add_subdirectory(onnx EXCLUDE_FROM_ALL)\n",
                "inside_not_exists": (
                    'if(NOT EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/onnx/CMakeLists.txt")\n'
                    "    add_subdirectory(onnx)\nendif()\n"
                ),
            }.items():
                op_bad = root / f"cmake_bad_{name}"
                _write(op_bad / "framework/CMakeLists.txt", body)
                self.assertEqual(
                    [f["check"] for f in MOD.run_checks(op_dir=op_bad, op_name="demo")],
                    ["dangling_framework_onnx_cmake"],
                    name,
                )

    def test_shell_trim_binding_list_ops_and_inline_comment_unsplit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._assert_run_sh_cases(
                root,
                {
                    "trim_wrong_var": 'export LD_LIBRARY_PATH="${PATH%%:*}:${ASCEND_CUSTOM_OPP_PATH}"\n',
                    "read_wrong_var_and_and": (
                        'IFS=":" read -ra parts <<< "${PATH}" && echo "${ASCEND_CUSTOM_OPP_PATH}"\n'
                    ),
                },
                expect_ok=False,
            )
            self._assert_run_sh_cases(
                root,
                {
                    "and_and_scoped_ifs": (
                        '[ -n "${ASCEND_CUSTOM_OPP_PATH}" ] && '
                        "IFS=':' read -ra dirs <<< \"${ASCEND_CUSTOM_OPP_PATH}\"\n"
                    ),
                    "if_scoped_ifs": (
                        "if IFS=':' read -ra dirs <<< \"${ASCEND_CUSTOM_OPP_PATH}\"; then\n"
                        '  echo "${dirs[0]}"\nfi\n'
                    ),
                    "inline_comment_unsplit": (
                        "IFS=':' read -ra dirs <<< \"${ASCEND_CUSTOM_OPP_PATH}\" "
                        "# avoid $ASCEND_CUSTOM_OPP_PATH/vendors\n"
                    ),
                    "pipe_tr_split": 'printf "%s" "${ASCEND_CUSTOM_OPP_PATH}" | tr ":" "\\n"\n',
                },
                expect_ok=True,
            )

    def test_golden_spec_whitespace_and_class_definition_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            padded = _write(
                root / "padded.py",
                'class FooSpec:\n    pass\n__spec__ = {"demo": " FooSpec ", "torch.ops.custom.demo": " FooSpec "}\n',
            )
            self.assertEqual(
                [f["check"] for f in MOD.run_checks(op_name="demo", golden=padded)],
                ["golden_torch_alias"],
            )
            undefined = _write(
                root / "undefined.py",
                'class RealSpec:\n    pass\n__spec__ = {"demo": "TypoSpec", "torch.ops.custom.demo": "TypoSpec"}\n',
            )
            self.assertEqual(
                [f["check"] for f in MOD.run_checks(op_name="demo", golden=undefined)],
                ["golden_torch_alias"],
            )
            imported = _write(
                root / "imported.py",
                'from base_golden import DemoSpec\n'
                '__spec__ = {"demo": "DemoSpec", "torch.ops.custom.demo": "DemoSpec"}\n',
            )
            self.assertEqual(MOD.run_checks(op_name="demo", golden=imported), [])
            aliased = _write(
                root / "aliased.py",
                'class BaseSpec:\n    pass\nDemoSpec = BaseSpec\n'
                '__spec__ = {"demo": "DemoSpec", "torch.ops.custom.demo": "DemoSpec"}\n',
            )
            self.assertEqual(MOD.run_checks(op_name="demo", golden=aliased), [])

    def test_cmake_compound_logic_and_early_return_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            or_body = (
                'if(ENABLE_ONNX OR EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/onnx/CMakeLists.txt")\n'
                "add_subdirectory(onnx)\nendif()\n"
            )
            and_not_body = (
                'if(ENABLE_ONNX AND NOT EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/onnx/CMakeLists.txt")\n'
                "else()\nadd_subdirectory(onnx)\nendif()\n"
            )
            for name, body in {"or_exists": or_body, "and_not_exists_else": and_not_body}.items():
                op_bad = root / f"cmake_{name}"
                _write(op_bad / "framework/CMakeLists.txt", body)
                self.assertEqual(
                    [f["check"] for f in MOD.run_checks(op_dir=op_bad, op_name="demo")],
                    ["dangling_framework_onnx_cmake"],
                    name,
                )
            op_ret = root / "cmake_early_return"
            _write(
                op_ret / "framework/CMakeLists.txt",
                'if(NOT EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/onnx/CMakeLists.txt")\n    return()\nendif()\n'
                "add_subdirectory(onnx)\n",
            )
            self.assertEqual(MOD.run_checks(op_dir=op_ret, op_name="demo"), [])

    def test_shell_continuations_tr_d_and_type_checking_bindings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._assert_run_sh_cases(
                root,
                {
                    "empty_subst": 'for d in ${ASCEND_CUSTOM_OPP_PATH//:/}; do echo "$d"; done\n',
                    "tail_trim": 'dir="${ASCEND_CUSTOM_OPP_PATH%:*}"\n',
                    "tr_delete": 'printf "%s" "${ASCEND_CUSTOM_OPP_PATH}" | tr -d ":"\n',
                    "tr_default_colon": 'tr -d "\\n" <<< "${ASCEND_CUSTOM_OPP_PATH:-}"\n',
                },
                expect_ok=False,
            )
            self._assert_run_sh_cases(
                root,
                {
                    "cont_read": "IFS=: read -ra dirs \\\n    <<< \"${ASCEND_CUSTOM_OPP_PATH}\"\n",
                    "cont_pipe": 'printf "%s" "${ASCEND_CUSTOM_OPP_PATH}" |\n    tr ":" "\\n"\n',
                    "semi_hash_comment": "IFS=: read -ra dirs <<< \"${ASCEND_CUSTOM_OPP_PATH}\";# /aarch64-linux\n",
                },
                expect_ok=True,
            )
            for name, src in {
                "type_checking": (
                    "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from base import DemoSpec\n"
                    '__spec__ = {"demo": "DemoSpec", "torch.ops.custom.demo": "DemoSpec"}\n'
                ),
                "ann_no_val": 'DemoSpec: type\n__spec__ = {"demo": "DemoSpec", "torch.ops.custom.demo": "DemoSpec"}\n',
                "none_val": 'DemoSpec = None\n__spec__ = {"demo": "DemoSpec", "torch.ops.custom.demo": "DemoSpec"}\n',
            }.items():
                g = _write(root / f"{name}.py", src)
                self.assertEqual(
                    [f["check"] for f in MOD.run_checks(op_name="demo", golden=g)],
                    ["golden_torch_alias"],
                    name,
                )

    def test_ge_only_golden_forbid_public_aclnn_alignment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad = _write(
                root / "bad_ge_golden.py",
                'class PolySpec:\n    pass\n__spec__ = {\n'
                '    "points_in_polygons": "PolySpec",\n'
                '    "aclnnPointsInPolygons": "PolySpec",\n'
                '    "torch.ops.custom.points_in_polygons": "PolySpec",\n}\n',
            )
            bad_res = MOD.run_checks(
                op_name="points_in_polygons",
                golden=bad,
                options={"forbid_public_aclnn": True},
            )
            self.assertEqual([f["check"] for f in bad_res], ["golden_torch_alias"])
            good = _write(
                root / "good_ge_golden.py",
                'class PolySpec:\n    pass\n'
                '__spec__ = {"points_in_polygons": "PolySpec", "PointsInPolygons": "PolySpec"}\n',
            )
            self.assertEqual(
                MOD.run_checks(
                    op_name="points_in_polygons",
                    golden=good,
                    options={"forbid_public_aclnn": True},
                ),
                [],
            )

    def test_stale_cmake_cache_and_hardcoded_workspace_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_op = root / "bad_op"
            _write(
                bad_op / "tests/aclnn/build-real/CMakeCache.txt",
                "CMAKE_HOME_DIRECTORY:INTERNAL=/home/raoliang/old/op/tests/aclnn\n",
            )
            _write(
                bad_op / "examples/build-eager/CMakeCache.txt",
                "CMAKE_HOME_DIRECTORY:INTERNAL=/home/raoliang/old/op/examples\n",
            )
            _write(
                bad_op / "tests/tiling/run.sh",
                '#!/bin/bash\nWORK_DIR="/home/raoliang/op-quality/points"\n',
            )
            _write(
                bad_op / "examples/CMakeLists.txt",
                'set(DEV_DIR "/data/raoliang/run/dev-package/vendors/Demo")\n',
            )
            _write(
                bad_op / "tests/aclnn/CMakeLists.txt",
                'set(TMP_OP "/tmp/gen-work-123/op/op_api")\n',
            )
            findings = MOD.run_checks(op_dir=bad_op, op_name="demo")
            self.assertEqual(
                {(f["check"], f["path"]) for f in findings},
                {
                    ("stale_cmake_cache", "tests/aclnn/build-real/CMakeCache.txt"),
                    ("stale_cmake_cache", "examples/build-eager/CMakeCache.txt"),
                    ("hardcoded_workspace_path", "tests/tiling/run.sh"),
                    ("hardcoded_workspace_path", "examples/CMakeLists.txt"),
                    ("hardcoded_workspace_path", "tests/aclnn/CMakeLists.txt"),
                },
            )

    def test_portable_paths_and_live_example_build_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            op_dir = Path(tmp) / "clean_op"
            _write(
                op_dir / "examples/run.sh",
                '#!/bin/bash\nSCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\n'
                'ASCEND_PATH="${ASCEND_HOME_PATH:-/usr/local/Ascend/cann}"\n'
                'INPUT_BIN="${SCRIPT_DIR}/data/input.bin"\n'
                'OUT_BIN="$(pwd)/data/output.bin"\n'
                'STAGE_DIR="${BUILD_DIR}/tmp/cache/x"\n'
                'echo ok\t# /home/user/tab_ignored\n'
                'echo ok;# /data/user/semi_ignored\n'
                'TMP_DIR=$(mktemp -d /tmp/demo.XXXXXX)\n'
                'IFS=: read -ra dirs <<< "${ASCEND_CUSTOM_OPP_PATH}"\n',
            )
            _write(
                op_dir / "tests/tiling/run.sh",
                '#!/bin/bash\nPKG_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"\n'
                'export PATH="/usr/bin:/bin:${PATH}"\n',
            )
            _write(
                op_dir / "examples/CMakeLists.txt",
                'set(ASCEND_PATH "/usr/local/Ascend/cann")\n'
                'set(CASE_BIN "${CMAKE_CURRENT_LIST_DIR}/data/case1.bin")\n'
                '# comment referencing /home/user/ignored\n',
            )
            self.assertEqual(MOD.run_checks(op_dir=op_dir, op_name="demo"), [])
            _write(
                op_dir / "examples/build-eager/CMakeCache.txt",
                f"CMAKE_HOME_DIRECTORY:INTERNAL={(op_dir / 'examples').resolve().as_posix()}\n",
            )
            self.assertEqual(
                [f["check"] for f in MOD.run_checks(op_dir=op_dir, op_name="demo")],
                ["stale_cmake_cache"],
            )
            self.assertEqual(
                MOD.run_checks(
                    op_dir=op_dir,
                    op_name="demo",
                    options={"allow_live_example_build": True},
                ),
                [],
            )

    def _assert_run_sh_cases(self, root: Path, cases: dict, expect_ok: bool) -> None:
        expected = [] if expect_ok else ["examples_run_sh_opp_path"]
        for name, script in cases.items():
            op_dir = root / name
            _write(op_dir / "examples/run.sh", "#!/bin/bash\n" + script)
            findings = MOD.run_checks(op_dir=op_dir, op_name="demo_op")
            self.assertEqual([f["check"] for f in findings], expected, name)


if __name__ == "__main__":
    unittest.main()
