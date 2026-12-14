#!/usr/bin/env python3
# ----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# ----------------------------------------------------------------------------------------------------------

"""Unit tests for A2/A3 review report status (#282) and doc-examples log checks (#284)."""

import sys
import tempfile
import unittest
from pathlib import Path

RESOURCES_DIR = Path(__file__).resolve().parent
if str(RESOURCES_DIR) not in sys.path:
    sys.path.insert(0, str(RESOURCES_DIR))

import validate_checklist  # noqa: E402


def _setup_doc_examples_fixture(root: Path, run_log_content: str) -> Path:
    op_dir = root / "DemoOp"
    examples = op_dir / "examples"
    build = examples / "build"
    build.mkdir(parents=True, exist_ok=True)
    (op_dir / "README.md").write_text("# DemoOp\n", encoding="utf-8")
    for fname in ("test_aclnn_DemoOp.cpp", "test_geir_DemoOp.cpp", "CMakeLists.txt", "run.sh"):
        (examples / fname).write_text("ok\n", encoding="utf-8")
    for bin_name in ("test_aclnn_DemoOp", "test_geir_DemoOp"):
        (build / bin_name).write_text("bin\n", encoding="utf-8")
    (examples / "run.log").write_text(run_log_content, encoding="utf-8")
    return op_dir


class TestValidateChecklist(unittest.TestCase):
    def test_review_reports_reject_failed_status(self):
        for status_line in ("❌失败", "not ok", "not passed", "通过（1 失败）", "待评审"):
            with tempfile.TemporaryDirectory() as tmp:
                op_dir = Path(tmp) / "DemoOp"
                checks = op_dir / "tmp" / "checks"
                checks.mkdir(parents=True, exist_ok=True)
                (checks / "DESIGN_REVIEW.md").write_text(
                    f"**状态**: {status_line}\nDESIGN-SPEC-1\nspec.yaml 一致性映射\n",
                    encoding="utf-8",
                )
                (checks / "TEST_REVIEW.md").write_text(
                    f"**状态**: {status_line}\nTEST-SPEC\nspec.yaml 测试映射\n",
                    encoding="utf-8",
                )
                v1 = validate_checklist.ChecklistValidator(op_dir)
                v1.validate_design_review()
                self.assertNotEqual(v1.errors, [], f"expected failure for status={status_line!r}")

                v2 = validate_checklist.ChecklistValidator(op_dir)
                v2.validate_test_review()
                self.assertNotEqual(v2.errors, [], f"expected failure for status={status_line!r}")

    def test_review_report_accepts_passed_status(self):
        for status_line in ("✅通过", "✅通过（0 失败）", "已通过，error 项已修复", "PASSED"):
            with tempfile.TemporaryDirectory() as tmp:
                op_dir = Path(tmp) / "DemoOp"
                checks = op_dir / "tmp" / "checks"
                checks.mkdir(parents=True, exist_ok=True)
                (checks / "DESIGN_REVIEW.md").write_text(
                    f"**状态**: {status_line}\nDESIGN-SPEC-1\nspec.yaml 一致性映射\n",
                    encoding="utf-8",
                )
                v = validate_checklist.ChecklistValidator(op_dir)
                v.validate_design_review()
                self.assertEqual(v.errors, [], f"unexpected errors for status={status_line!r}: {v.errors}")

    def test_doc_examples_rejects_empty_and_failed_logs(self):
        bad_logs = (
            "",
            "   \n",
            "FAILED\n",
            "[ FAILED ] 1 test\n",
            "50% tests passed, 1 tests failed out of 2\n",
        )
        for content in bad_logs:
            with tempfile.TemporaryDirectory() as tmp:
                op_dir = _setup_doc_examples_fixture(Path(tmp), content)
                v = validate_checklist.ChecklistValidator(op_dir)
                v.validate_doc_examples()
                self.assertNotEqual(v.errors, [], f"expected failure for log={content!r}")

    def test_doc_examples_accepts_passing_and_zero_fail_count_logs(self):
        good_logs = (
            "All tests PASSED\n",
            "fail count: 0\n0 failed\n[  PASSED  ] 4 tests.\n",
            "100% tests passed, 0 tests failed out of 2\n",
        )
        for content in good_logs:
            with tempfile.TemporaryDirectory() as tmp:
                op_dir = _setup_doc_examples_fixture(Path(tmp), content)
                v = validate_checklist.ChecklistValidator(op_dir)
                v.validate_doc_examples()
                self.assertEqual(v.errors, [], f"unexpected errors for log={content!r}: {v.errors}")


if __name__ == "__main__":
    unittest.main()
