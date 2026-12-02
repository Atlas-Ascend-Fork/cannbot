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
"""hooks/lib/common.sh 的 UT：日志、退出码、状态读取与 JSON 解析。

运行：python3 tests/hooks/test_common_sh.py
"""

import json
import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "helpers"))

from plugin_sandbox import PluginSandbox  # noqa: E402


class CommonLibraryTest(unittest.TestCase):
    def setUp(self):
        self.sandbox = PluginSandbox()
        self.addCleanup(self.sandbox.cleanup)
        self.library = self.sandbox.hooks / "lib" / "common.sh"

    def run_library(self, body, cwd=None, extra_env=None, stdin_text=""):
        script = f'source "{self.library}"\n{body}\n'
        return self.sandbox.run_bash(
            script, cwd=cwd, extra_env=extra_env, stdin_text=stdin_text
        )

    def test_plugin_root_resolution(self):
        proc = self.run_library('echo "$PLUGIN_ROOT"')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), str(self.sandbox.plugin))

    def test_state_ops_path_points_to_skill_scripts(self):
        proc = self.run_library('echo "$STATE_OPS_PY"')
        self.assertEqual(
            Path(proc.stdout.strip()).resolve(),
            (self.sandbox.skill_scripts / "state_ops.py").resolve(),
        )

    def test_hook_disabled_flag(self):
        proc = self.run_library(
            'echo "$HOOK_DISABLED"', extra_env={"LINGXI_LOOP_HOOK_DISABLE": "1"}
        )
        self.assertEqual(proc.stdout.strip(), "1")

    def test_hook_log_prefixes_name(self):
        proc = self.run_library('HOOK_NAME=custom hook_log "hello"')
        self.assertIn("[custom] hello", proc.stderr)

    def test_hook_block_exits_with_two(self):
        proc = self.run_library('hook_block "boom"')
        self.assertEqual(proc.returncode, 2)
        self.assertIn("BLOCK: boom", proc.stderr)

    def test_hook_block_accepts_custom_code(self):
        proc = self.run_library('hook_block "boom" 3')
        self.assertEqual(proc.returncode, 3)

    def test_hook_block_downgrades_to_warning_when_disabled(self):
        proc = self.run_library(
            'hook_block "boom"', extra_env={"LINGXI_LOOP_HOOK_DISABLE": "1"}
        )
        self.assertEqual(proc.returncode, 0)
        self.assertIn("WARN (hook disabled, would have blocked): boom", proc.stderr)

    def test_hook_allow_exits_zero(self):
        proc = self.run_library("hook_allow")
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stderr, "")

    def test_find_evo_dir_walks_upward(self):
        evo = self.sandbox.make_evo(state={"stage": "round_select"})
        sub = evo / "round_1"
        sub.mkdir()
        proc = self.run_library("find_evo_dir", cwd=sub)
        self.assertEqual(proc.stdout.strip(), str(evo))

    def test_find_evo_dir_without_state(self):
        proc = self.run_library("find_evo_dir")
        self.assertEqual(proc.stdout.strip(), "")

    def test_read_state_field_scalar_and_dict(self):
        evo = self.sandbox.make_evo(
            state={"stage": "round_generate", "partial_status": {"0": "completed"}}
        )
        scalar = self.run_library(f'read_state_field "{evo}" "stage"')
        self.assertEqual(scalar.stdout.strip(), "round_generate")

        nested = self.run_library(f'read_state_field "{evo}" "partial_status"')
        self.assertEqual(json.loads(nested.stdout.strip()), {"0": "completed"})

    def test_read_state_field_missing(self):
        evo = self.sandbox.make_evo(state={"stage": "init"})
        missing = self.run_library(f'read_state_field "{evo}" "drift_status"')
        self.assertEqual(missing.stdout.strip(), "")

    def test_read_state_field_without_state_file(self):
        empty = self.sandbox.root / "empty"
        empty.mkdir()
        proc = self.run_library(f'read_state_field "{empty}" "stage"')
        self.assertEqual(proc.stdout.strip(), "")

    def test_json_get_nested_field(self):
        payload = {"tool_input": {"command": "rm -rf ${DIR}/x"}}
        proc = self.run_library(
            'read_stdin_json; json_get "tool_input.command"',
            stdin_text=json.dumps(payload),
        )
        self.assertEqual(proc.stdout.strip(), "rm -rf ${DIR}/x")

    def test_json_get_missing_and_malformed(self):
        missing = self.run_library(
            'read_stdin_json; json_get "tool_input.command"',
            stdin_text=json.dumps({"tool_input": {}}),
        )
        self.assertEqual(missing.stdout.strip(), "")

        malformed = self.run_library(
            'read_stdin_json; json_get "tool_input.command"', stdin_text="not json"
        )
        self.assertEqual(malformed.stdout.strip(), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
