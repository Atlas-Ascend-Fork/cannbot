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
"""hooks/loop-bash-safety.sh 的 UT：Bash 命令路径安全拦截。

运行：python3 tests/hooks/test_loop_bash_safety.py
"""

import json
import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "helpers"))

from plugin_sandbox import PluginSandbox  # noqa: E402


HOOK = "loop-bash-safety.sh"


class BashSafetyHookTest(unittest.TestCase):
    def setUp(self):
        self.sandbox = PluginSandbox()
        self.addCleanup(self.sandbox.cleanup)

    def run_hook(self, command, extra_env=None):
        payload = {"tool_name": "Bash", "tool_input": {"command": command}}
        return self.sandbox.run_hook(HOOK, payload, extra_env=extra_env)

    def test_blocks_empty_variable_path(self):
        proc = self.run_hook("rm -rf ${DIR}/out")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("B1:", proc.stderr)

    def test_blocks_protected_root(self):
        proc = self.run_hook("rm -rf $HOME/work")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("B2:", proc.stderr)

    def test_allows_safe_command(self):
        proc = self.run_hook("rm -rf /tmp/known")
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stderr, "")

    def test_allows_non_bash_payload(self):
        proc = self.sandbox.run_hook(
            HOOK, {"tool_name": "Edit", "tool_input": {"file_path": "/a/b"}}
        )
        self.assertEqual(proc.returncode, 0)

    def test_malformed_json_is_allowed(self):
        proc = self.sandbox.run_hook_raw(HOOK, "not json")
        self.assertEqual(proc.returncode, 0)

    def test_disable_switch_downgrades_to_warning(self):
        proc = self.run_hook(
            "rm -rf ${DIR}/out", extra_env={"LINGXI_LOOP_HOOK_DISABLE": "1"}
        )
        self.assertEqual(proc.returncode, 0)
        self.assertIn("WARN (hook disabled, would have blocked)", proc.stderr)

    def test_payload_roundtrip_keeps_command_intact(self):
        command = "cp ${SRC}/a ${SRC}/b"
        proc = self.sandbox.run_hook_raw(
            HOOK,
            json.dumps({"tool_name": "Bash", "tool_input": {"command": command}}),
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("B1:", proc.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
