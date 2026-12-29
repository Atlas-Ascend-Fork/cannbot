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
"""门禁状态根的 UT。

覆盖：
- 宿主没有注入工程根时：状态根不回落到插件目录；前置门禁拒绝并说明原因，后置记录放行并提示
- 状态根默认是工程下的 .cannbot/state；旧版 Claude Code 安装留下的 .claude/hooks/state 还在时沿用
- 新旧目录同时存在时：旧目录里还有 D 类锁定的任务就沿用旧目录，只有失效分片则用新目录
- 没有工程根时脚本拦截 hook 不接管命令
- SessionStart：没有工程根时跳过恢复检查；旧版状态目录下的 D 类任务仍会提示

运行：python3 tests/hooks/test_gate_state_root.py
"""

import importlib.util
import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "helpers"))

from hook_sandbox import HookSandbox, event_of, reason_of  # noqa: E402


ROOT_KEYS = ("PROJECT_ROOT", "CLAUDE_PROJECT_DIR", "CANNBOT_STATE_DIR")
KERNEL_FILE = "/proj/out/42_Matmul/kernel/op_kernel/x.cpp"
DOC_FILE = "/x/asc-devkit/docs/zh/api/SIMD-API/basic_api/Add.md"
SESSION_START = "session-start-tilelang2ascendc-ops-generator"


def without_project_root():
    """清掉宿主注入的三个变量。"""
    return mock.patch.dict(os.environ, {key: "" for key in ROOT_KEYS})


class StateRootTest(unittest.TestCase):
    @staticmethod
    def write_shard(state_dir, name, payload):
        """在状态根下写一个精度分片；payload 是对象时按 JSON 写，否则原样写入。"""
        gate_dir = state_dir / "precision_gate"
        gate_dir.mkdir(parents=True, exist_ok=True)
        text = payload if isinstance(payload, str) else json.dumps(payload)
        (gate_dir / name).write_text(text, encoding="utf-8")

    def setUp(self):
        self.sandbox = HookSandbox()
        self.addCleanup(self.sandbox.cleanup)
        self.gate = self.sandbox.load("doc_gate")
        self.state = self.sandbox.load("gate_state")

    def test_unresolved_root_does_not_fall_back_to_plugin_dir(self):
        with without_project_root():
            self.assertIsNone(self.state.try_state_root())
            with self.assertRaises(self.state.StateRootUnresolved):
                self.state.state_root()

    def test_unresolved_root_makes_pre_hook_deny_with_reason(self):
        records = HookSandbox.capture_emit(self.gate)
        with without_project_root():
            self.gate.handle_pre("Edit", {"file_path": KERNEL_FILE}, "s1")

        self.assertEqual(event_of(records), "PreToolUse")
        self.assertIn("无法确定工程根", reason_of(records))

    def test_unresolved_root_lets_post_hooks_pass_with_notice(self):
        records = HookSandbox.capture_emit(self.gate)
        with without_project_root():
            self.gate.handle_post("Read", {"file_path": DOC_FILE}, "s1")
            self.gate.handle_skill_post(
                "Skill", {"skill": "ascendc-precision-debug"}, "s1"
            )

        self.assertEqual([item["decision"] for item in records], ["allow", "allow"])
        for item in records:
            self.assertIn("无法确定工程根", item["context"])

    def test_project_root_resolves_to_neutral_state_dir(self):
        project = self.sandbox.root / "proj"
        project.mkdir()
        neutral = project / ".cannbot" / "state"
        legacy = project / ".claude" / "hooks" / "state"
        env = {"PROJECT_ROOT": str(project), "CANNBOT_STATE_DIR": ""}

        with mock.patch.dict(os.environ, env):
            self.assertEqual(self.state.state_root(), str(neutral))
            # 旧版安装的状态目录还在、新目录尚未建立：沿用旧目录
            legacy.mkdir(parents=True)
            self.assertEqual(self.state.state_root(), str(legacy))
            neutral.mkdir(parents=True)
            self.assertEqual(self.state.state_root(), str(neutral))

    def test_legacy_dir_with_active_task_wins_over_neutral_dir(self):
        # 新目录已被 OpenCode 桥接建出来，旧目录里还有 D 类锁定的任务：继续用旧目录
        project = self.sandbox.root / "both-proj"
        neutral = project / ".cannbot" / "state"
        legacy = project / ".claude" / "hooks" / "state"
        neutral.mkdir(parents=True)
        legacy.mkdir(parents=True)
        shard = self.state.slug("/x/out", "task-") + ".json"
        self.write_shard(
            legacy,
            shard,
            {"d_class_active": True, "output_dir": "/x/out", "stage": "D1"},
        )
        env = {"PROJECT_ROOT": str(project), "CANNBOT_STATE_DIR": ""}

        with mock.patch.dict(os.environ, env):
            self.assertEqual(self.state.state_root(), str(legacy))
            self.assertEqual(self.state.active_precision_tasks(str(legacy)), ["/x/out"])
            # 门禁按旧目录判定：锁定中的任务仍然拒绝编辑
            denied, _ = self.gate.check_precision_gate("/x/out")
            self.assertTrue(denied)

            # 旧目录的任务解除锁定后回到新目录
            self.write_shard(
                legacy, shard, {"d_class_active": False, "output_dir": "/x/out"}
            )
            self.assertEqual(self.state.state_root(), str(neutral))
            self.assertEqual(self.state.active_precision_tasks(str(legacy)), [])
            self.assertEqual(self.gate.check_precision_gate("/x/out"), (False, None))

    def test_legacy_dir_with_only_stale_shards_is_not_used(self):
        project = self.sandbox.root / "stale-proj"
        neutral = project / ".cannbot" / "state"
        legacy = project / ".claude" / "hooks" / "state"
        neutral.mkdir(parents=True)
        legacy.mkdir(parents=True)
        self.write_shard(
            legacy, "task-done.json", {"d_class_active": False, "output_dir": "/x/out"}
        )
        self.write_shard(legacy, "task-broken.json", "{not json")
        self.write_shard(
            legacy, "task-no-dir.json", {"d_class_active": True, "output_dir": ""}
        )
        self.write_shard(legacy, "session-s1.json", {"task_dir": "/x/out"})
        env = {"PROJECT_ROOT": str(project), "CANNBOT_STATE_DIR": ""}

        with mock.patch.dict(os.environ, env):
            self.assertEqual(self.state.state_root(), str(neutral))
            self.assertEqual(self.state.active_precision_tasks(str(legacy)), [])

    def test_script_hook_does_not_take_over_without_project_root(self):
        hooks = self.sandbox.hooks
        spec = importlib.util.spec_from_file_location(
            "skill_hook_unresolved", hooks / "skill_script_hook.py"
        )
        module = importlib.util.module_from_spec(spec)
        sys.path.insert(0, str(hooks))
        payload = json.dumps(
            {
                "tool_name": "Bash",
                "tool_input": {"command": "python3 /x/performance.py"},
                "session_id": "s1",
            }
        )
        try:
            with without_project_root():
                spec.loader.exec_module(module)
                with (
                    mock.patch.object(sys, "argv", ["hook"]),
                    mock.patch.object(sys, "stdin", io.StringIO(payload)),
                    mock.patch.object(module, "emit_pretooluse") as emit,
                    mock.patch.object(module, "execute_intercepted") as take_over,
                ):
                    module.main()
                    self.assertEqual(emit.call_args[0], ("allow",))
                    take_over.assert_not_called()
        finally:
            sys.path.remove(str(hooks))

    def test_session_start_skips_gate_check_without_project_root(self):
        env = {key: value for key, value in os.environ.items() if key not in ROOT_KEYS}
        env.update(dict.fromkeys(ROOT_KEYS, ""))
        # 旧版脚本会回落到 CLAUDE_PLUGIN_ROOT，把插件目录当成工程根
        env["CLAUDE_PLUGIN_ROOT"] = "/x/plugin"

        proc = self.sandbox.run_script(self.sandbox.hooks / SESSION_START, env=env)

        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Session started.", proc.stdout)
        self.assertIn("跳过 Precision Gate 恢复检查", proc.stdout)
        self.assertNotIn("Precision Gate] D 类", proc.stdout)

    def run_session_start(self, project):
        env = {key: value for key, value in os.environ.items() if key not in ROOT_KEYS}
        env["PROJECT_ROOT"] = str(project)
        return self.sandbox.run_script(self.sandbox.hooks / SESSION_START, env=env)

    def test_session_start_reports_legacy_state_dir(self):
        project = self.sandbox.root / "legacy-proj"
        legacy = project / ".claude" / "hooks" / "state"
        self.write_shard(
            legacy,
            "task-demo.json",
            {"d_class_active": True, "output_dir": "/x/out", "stage": "D1"},
        )

        proc = self.run_session_start(project)

        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Precision Gate] D 类", proc.stdout)
        self.assertNotIn("跳过 Precision Gate", proc.stdout)

    def test_session_start_reports_legacy_task_when_both_dirs_exist(self):
        project = self.sandbox.root / "both-proj"
        legacy = project / ".claude" / "hooks" / "state"
        (project / ".cannbot" / "state").mkdir(parents=True)
        self.write_shard(
            legacy,
            "task-demo.json",
            {"d_class_active": True, "output_dir": "/x/out", "stage": "D1"},
        )

        proc = self.run_session_start(project)

        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Precision Gate] D 类", proc.stdout)
        self.assertIn("/x/out", proc.stdout)

    def test_session_start_ignores_legacy_dir_without_active_task(self):
        project = self.sandbox.root / "stale-proj"
        legacy = project / ".claude" / "hooks" / "state"
        (project / ".cannbot" / "state").mkdir(parents=True)
        self.write_shard(
            legacy, "task-done.json", {"d_class_active": False, "output_dir": "/x/out"}
        )

        proc = self.run_session_start(project)

        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("Precision Gate] D 类", proc.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
