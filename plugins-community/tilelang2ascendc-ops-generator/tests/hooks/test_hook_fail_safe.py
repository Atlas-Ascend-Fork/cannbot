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
"""hook 内部异常时的兜底行为：PreToolUse 阻断、PostToolUse 显式告警。

Claude Code 只把退出码 2 当作阻塞；未捕获异常以非 2 退出码结束会被当成非阻塞错误，
工具照常执行。这里验证钩子自己捕获异常后仍输出可见决策。
运行：python3 tests/hooks/test_hook_fail_safe.py
"""

import json
import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "helpers"))

from hook_sandbox import HookSandbox  # noqa: E402


class HookFailSafeTest(unittest.TestCase):
    def setUp(self):
        self.sandbox = HookSandbox()
        self.addCleanup(self.sandbox.cleanup)

    def parse(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = [line for line in proc.stdout.splitlines() if line.strip()]
        self.assertTrue(lines, f"hook produced no output: {proc.stderr}")
        return json.loads(lines[-1])["hookSpecificOutput"]

    def break_state_dir(self):
        """把状态根做成普通文件，让任何状态读写都抛出 NotADirectoryError。"""
        self.sandbox.state_dir.write_text("blocker", encoding="utf-8")

    def test_doc_gate_pre_internal_error_denies(self):
        out = self.parse(
            self.sandbox.run(
                "doc_gate.py",
                "--mode",
                "pre",
                payload={"tool_name": "Edit", "tool_input": {"file_path": ["x"]}},
            )
        )
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("内部错误", out["permissionDecisionReason"])

    def test_doc_gate_post_internal_error_warns(self):
        self.break_state_dir()
        out = self.parse(
            self.sandbox.run(
                "doc_gate.py",
                "--mode",
                "post",
                payload={
                    "tool_name": "Read",
                    "tool_input": {
                        "file_path": "/x/asc-devkit/docs/zh/api/SIMD-API/a.md"
                    },
                },
            )
        )
        self.assertEqual(out["permissionDecision"], "allow")
        self.assertIn("内部错误", out["additionalContext"])

    def test_skill_hook_internal_error_denies(self):
        self.break_state_dir()
        task = self.sandbox.root / "out"
        script = self.sandbox.make_eval('echo "Result: pass"')
        out = self.parse(
            self.sandbox.run_skill_hook(f"bash {script} {task}", session="s1")
        )
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("内部错误", out["permissionDecisionReason"])

    def test_normal_state_still_allows(self):
        task = self.sandbox.root / "out"
        script = self.sandbox.make_eval('echo "Result: pass"')
        out = self.parse(
            self.sandbox.run_skill_hook(f"bash {script} {task}", session="s1")
        )
        self.assertEqual(out["permissionDecision"], "allow")


if __name__ == "__main__":
    unittest.main(verbosity=2)
