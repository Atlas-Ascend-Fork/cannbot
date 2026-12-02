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
"""hooks/loop-stop.sh 的 UT：停止前的状态机与防跳过规则。

运行：python3 tests/hooks/test_loop_stop.py
"""

import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "helpers"))

from plugin_sandbox import PluginSandbox  # noqa: E402


HOOK = "loop-stop.sh"


class StopHookTest(unittest.TestCase):
    def setUp(self):
        self.sandbox = PluginSandbox()
        self.addCleanup(self.sandbox.cleanup)

    # ── helpers ─────────────────────────────────────────────
    def prepare(self, name="evo", state=None, world_model=None):
        evo = self.sandbox.make_evo(name, state=state, world_model=world_model)
        (evo / "work").mkdir(exist_ok=True)
        return evo

    def run_stop(self, evo=None, payload=None, extra_env=None):
        cwd = evo / "work" if evo else self.sandbox.root
        return self.sandbox.run_hook(HOOK, payload or {}, cwd=cwd, extra_env=extra_env)

    # ── allow paths ─────────────────────────────────────────
    def test_no_state_file_allows_stop(self):
        self.assertEqual(self.run_stop().returncode, 0)

    def test_terminal_stage_allows_stop(self):
        evo = self.prepare(state={"stage": "done"})
        self.assertEqual(self.run_stop(evo).returncode, 0)

    def test_stop_hook_active_allows_second_visit(self):
        evo = self.prepare(
            state={"stage": "round_select", "drift_status": "replan_required"}
        )
        proc = self.run_stop(evo, payload={"stop_hook_active": True})
        self.assertEqual(proc.returncode, 0)

    # ── blocking rules ──────────────────────────────────────
    def test_r3_blocks_select_with_replan_required(self):
        evo = self.prepare(
            state={"stage": "round_select", "drift_status": "replan_required"}
        )
        proc = self.run_stop(evo)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("R3:", proc.stderr)

    def test_r4_blocks_pending_must_run(self):
        evo = self.prepare(
            state={
                "stage": "round_select",
                "must_run_before_next_round": [{"id": "refine"}],
            }
        )
        proc = self.run_stop(evo)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("R4:", proc.stderr)

    def test_r5_blocks_session_drift(self):
        evo = self.prepare(state={"stage": "init", "evo_dir": "/definitely/other"})
        proc = self.run_stop(evo)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("R5:", proc.stderr)

    def test_r6_blocks_unfinished_rounds(self):
        evo = self.prepare(
            state={"stage": "round_select"},
            world_model={
                "session": {"requested_rounds": 3, "actual_rounds_completed": 1}
            },
        )
        proc = self.run_stop(evo)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("R6:", proc.stderr)

    def test_r6_is_exempt_before_rounds_start(self):
        evo = self.prepare(
            state={"stage": "init"},
            world_model={
                "session": {"requested_rounds": 3, "actual_rounds_completed": 0}
            },
        )
        self.assertEqual(self.run_stop(evo).returncode, 0)

    def test_r8_blocks_stop_before_refine(self):
        evo = self.prepare(
            state={
                "stage": "round_generate",
                "partial_status": {"0": "completed"},
                "current_round": 2,
            },
            world_model={"session": {"actual_rounds_completed": 1}},
        )
        proc = self.run_stop(evo)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("R8:", proc.stderr)

    def test_r15_and_r16_block_corrupted_open_nodes(self):
        evo = self.prepare(
            state={"stage": "done"},
            world_model={
                "decision_tree": {
                    "nodes": {
                        "n1": {
                            "mode": "open_exploration",
                            "strategy_combination": ["inject"],
                            "description": "short",
                        }
                    }
                }
            },
        )
        proc = self.run_stop(evo)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("R15:", proc.stderr)
        self.assertIn("R16:", proc.stderr)

    def test_schema_validation_issues_block_stop(self):
        evo = self.prepare(state={"stage": "round_select"})
        (evo / ".fake_validate_issues").write_text("broken schema\n", encoding="utf-8")
        proc = self.run_stop(evo)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("R2: broken schema", proc.stderr)

    def test_disable_switch_downgrades_blocks(self):
        evo = self.prepare(
            state={"stage": "round_select", "drift_status": "replan_required"}
        )
        proc = self.run_stop(evo, extra_env={"LINGXI_LOOP_HOOK_DISABLE": "1"})
        self.assertEqual(proc.returncode, 0)
        self.assertIn("WARN (hook disabled, would have blocked)", proc.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
