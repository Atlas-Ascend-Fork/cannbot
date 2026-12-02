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
"""hooks/loop-subagent-stop.sh 的 UT：子代理退出审计的路由与拦截。

运行：python3 tests/hooks/test_loop_subagent_stop.py
"""

import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "helpers"))

from plugin_sandbox import PluginSandbox  # noqa: E402


HOOK = "loop-subagent-stop.sh"


class SubagentStopHookTest(unittest.TestCase):
    def setUp(self):
        self.sandbox = PluginSandbox()
        self.addCleanup(self.sandbox.cleanup)

    # ── helpers ─────────────────────────────────────────────
    def run_hook(self, transcript="", agent_type="lingxi-partial", extra=None):
        payload = {
            "agent_type": agent_type,
            "agent_transcript_path": str(transcript),
            "last_assistant_message": "done",
            "cwd": str(self.sandbox.project),
        }
        if extra:
            payload.update(extra)
        return self.sandbox.run_hook(HOOK, payload)

    def run_with_audit(self, transcript, agent_type="lingxi-partial", extra=None):
        env = {"FAKE_AUDIT_RC": "1", "FAKE_AUDIT_OUT": "S1: evaluation not run"}
        payload = {
            "agent_type": agent_type,
            "agent_transcript_path": str(transcript),
            "cwd": str(self.sandbox.project),
        }
        if extra:
            payload.update(extra)
        return self.sandbox.run_hook(HOOK, payload, extra_env=env)

    # ── routing / guards ────────────────────────────────────
    def test_non_partial_agent_is_allowed(self):
        # 审计固定返回失败：只有"非 partial agent 不进入审计"才会放行
        transcript = self.sandbox.add_transcript()
        proc = self.run_with_audit(transcript, agent_type="general-purpose")
        self.assertEqual(proc.returncode, 0)
        self.assertNotIn("SubagentStop audit failed", proc.stderr)

    def test_missing_transcript_is_allowed(self):
        # 审计固定返回失败：只有"transcript 缺失时跳过审计"才会放行
        proc = self.run_with_audit(self.sandbox.root / "missing.jsonl")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("transcript missing/empty", proc.stderr)
        self.assertNotIn("SubagentStop audit failed", proc.stderr)

    def test_stop_hook_active_is_allowed(self):
        transcript = self.sandbox.add_transcript()
        proc = self.run_with_audit(transcript, extra={"stop_hook_active": True})
        self.assertEqual(proc.returncode, 0)

    # ── audit result enforcement ────────────────────────────
    def test_passing_audit_is_allowed(self):
        transcript = self.sandbox.add_transcript()
        proc = self.run_hook(transcript)
        self.assertEqual(proc.returncode, 0)

    def test_failing_audit_blocks(self):
        transcript = self.sandbox.add_transcript()
        proc = self.run_with_audit(transcript)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("SubagentStop audit failed", proc.stderr)
        self.assertIn("S1: evaluation not run", proc.stderr)

    def test_disable_switch_downgrades_audit_failure(self):
        transcript = self.sandbox.add_transcript()
        proc = self.sandbox.run_hook(
            HOOK,
            {
                "agent_type": "ops-partial",
                "agent_transcript_path": str(transcript),
                "cwd": str(self.sandbox.project),
            },
            extra_env={
                "LINGXI_LOOP_HOOK_DISABLE": "1",
                "FAKE_AUDIT_RC": "1",
                "FAKE_AUDIT_OUT": "S1: evaluation not run",
            },
        )
        self.assertEqual(proc.returncode, 0)
        self.assertIn("WARN (hook disabled, would have blocked)", proc.stderr)

    def test_agent_type_is_resolved_from_meta_file(self):
        transcript = self.sandbox.add_transcript(meta={"agentType": "ops-partial"})
        payload = {
            "agent_type": "",
            "agent_transcript_path": str(transcript),
            "cwd": str(self.sandbox.project),
        }
        proc = self.sandbox.run_hook(
            HOOK,
            payload,
            extra_env={"FAKE_AUDIT_RC": "1", "FAKE_AUDIT_OUT": "S6: build missing"},
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("S6: build missing", proc.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
