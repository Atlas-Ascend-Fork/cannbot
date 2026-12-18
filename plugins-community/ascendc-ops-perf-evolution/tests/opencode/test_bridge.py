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
"""OpenCode 门禁桥接层的静态检查。

OpenCode 不读 Claude 的 hooks.json；桥接层必须把工具/会话事件转调同一批
hook 脚本，并透传 session_id。这里做结构性校验，避免后续改动误删入口。

运行：python3 tests/opencode/test_bridge.py
"""

import re
import unittest
from pathlib import Path


PLUGIN_ROOT = Path(__file__).resolve().parents[2]
BRIDGE = PLUGIN_ROOT / "opencode" / "plugin" / "cannbot-gate.ts"
INIT = PLUGIN_ROOT / "init.sh"


class BridgeStructureTest(unittest.TestCase):
    def setUp(self):
        self.text = BRIDGE.read_text(encoding="utf-8")

    def test_bridge_exists_and_exports_plugin(self):
        self.assertTrue(BRIDGE.is_file())
        self.assertIn("export const CannbotGate", self.text)

    def test_bridge_covers_all_hooks(self):
        for hook in (
            "loop-bash-safety.sh",
            "knowledge-card-use.sh",
            "loop-stop.sh",
            "loop-subagent-stop.sh",
        ):
            with self.subTest(hook=hook):
                self.assertIn(hook, self.text)

    def test_bridge_has_expected_opencode_hooks(self):
        for hook in ('"tool.execute.before"', '"tool.execute.after"', "event:"):
            with self.subTest(hook=hook):
                self.assertIn(hook, self.text)

    def test_every_hook_payload_carries_session_id(self):
        for tool in ("Bash", "Read"):
            pattern = re.compile(
                rf'tool_name:\s*"{tool}"[\s\S]{{0,240}}?session_id:', re.MULTILINE
            )
            with self.subTest(tool=tool):
                self.assertRegex(self.text, pattern)
        self.assertIn("input.sessionID", self.text)

    def test_stop_and_subagent_are_best_effort(self):
        # Stop 通过 session.idle + session.prompt 近似，SubagentStop 通过 messages 转 JSONL
        self.assertIn("session.idle", self.text)
        self.assertIn("session.prompt", self.text)
        self.assertIn("session.messages", self.text)
        self.assertIn("toClaudeJsonl", self.text)


class InstallerOpenCodeTest(unittest.TestCase):
    def test_init_installs_bridge_and_depth(self):
        text = INIT.read_text(encoding="utf-8")
        self.assertIn("opencode/plugin", text)
        self.assertIn("subagent_depth", text)
        self.assertIn("cannbot-gate.ts", text)

    def test_agent_translation_rewrites_claude_paths(self):
        text = INIT.read_text(encoding="utf-8")
        self.assertIn(".claude/skills/", text)
        self.assertIn("background=false", text)
        self.assertIn("new_body.replace('general-purpose', 'general')", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
