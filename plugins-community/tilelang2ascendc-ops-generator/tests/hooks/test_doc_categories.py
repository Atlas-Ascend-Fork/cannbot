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
"""文档门禁的必备文档类别 UT。

asc-devkit 的同一名指南在中英文目录下的路径不同：英文在 vector_programming/，
中文在 vector_programming_basic_api/。门禁此前的规则只认英文路径，提示里给的却是
一个不存在的中文路径，照着提示读文档永远凑不齐"矢量编程流水线指南"这一类。

运行：python3 tests/hooks/test_doc_categories.py
"""

import json
import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "helpers"))

from hook_sandbox import HookSandbox, decision_of, reason_of  # noqa: E402


BASIC_API = "/x/asc-devkit/docs/zh/guide/operator_practice/simd_operator_impl/vector_programming_basic_api/"
ZH_DOCS = [
    BASIC_API + "basic_vector_operator.md",
    BASIC_API + "tbuf_usage.md",
    "/x/asc-devkit/docs/zh/api/SIMD-API/basic_api/Add.md",
    "/x/asc-devkit/examples/01_simd_cpp_api/demo.cpp",
]
EN_DOCS = [
    "/x/asc-devkit/docs/en/guide/operator_practice/simd_operator_impl/vector_programming/pipeline.md",
    "/x/asc-devkit/docs/en/guide/operator_practice/simd_operator_impl/vector_programming/tbuf_usage.md",
    ZH_DOCS[2],
    ZH_DOCS[3],
]


class DocCategoriesTest(unittest.TestCase):
    def setUp(self):
        self.sandbox = HookSandbox()
        self.addCleanup(self.sandbox.cleanup)
        self.gate = self.sandbox.load("doc_gate")

    def test_chinese_and_english_layouts_each_cover_every_category(self):
        for docs in (ZH_DOCS, EN_DOCS):
            with self.subTest(docs=docs[0]):
                self.assertEqual(self.gate.get_missing_categories(docs), {})

    def test_reading_only_chinese_docs_unlocks_kernel_edits(self):
        for doc in ZH_DOCS:
            proc = self.sandbox.run_doc_gate(
                "post",
                {
                    "tool_name": "Read",
                    "tool_input": {"file_path": doc},
                    "session_id": "s1",
                },
            )
            self.assertEqual(decision_of([json.loads(proc.stdout)]), "allow")
        task = self.sandbox.make_task()
        proc = self.sandbox.run_doc_gate(
            "pre",
            {
                "tool_name": "Edit",
                "tool_input": {"file_path": str(task / "kernel/op_kernel/x.cpp")},
                "session_id": "s1",
            },
        )
        self.assertEqual(decision_of([json.loads(proc.stdout)]), "allow", proc.stdout)

    def test_denial_hint_points_at_existing_docs(self):
        # 一篇文档都没读过就改 kernel：前置门禁拒绝，提示里给出该读的文档
        proc = self.sandbox.run_doc_gate(
            "pre",
            {
                "tool_name": "Edit",
                "tool_input": {
                    "file_path": str(
                        self.sandbox.make_task() / "kernel/op_kernel/x.cpp"
                    )
                },
                "session_id": "no-docs",
            },
        )

        reason = reason_of([json.loads(proc.stdout)])
        self.assertIn("文档", reason)
        # 提示里给的是相对工程根的路径
        self.assertIn(
            "asc-devkit/docs/zh/guide/operator_practice/simd_operator_impl/"
            "vector_programming_basic_api/basic_vector_operator.md",
            reason,
        )
        for category in self.gate.FOUNDATIONAL_CATEGORIES.values():
            self.assertTrue(category["hint"])
            self.assertNotIn(
                "vector_programming/basic_vector_operator.md", category["hint"]
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
