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
"""OpenCode 桥接层 payload 的 session 透传检查。

Python 钩子按 session 记录门禁状态；桥接层若漏传 session_id，评测后的任务指针
就不会写入，精度 Skill 也拿不到编辑预算。这里对 TS 中的四处 payload 做静态校验。

运行：python3 tests/opencode/test_bridge_session.py
"""

import re
import unittest
from pathlib import Path


PLUGIN_ROOT = Path(__file__).resolve().parents[2]
BRIDGE = PLUGIN_ROOT / "opencode" / "plugin" / "cannbot-gate.ts"


class BridgeSessionPayloadTest(unittest.TestCase):
    def setUp(self):
        self.text = BRIDGE.read_text(encoding="utf-8")

    def test_every_hook_payload_carries_session_id(self):
        for tool in ("Bash", "Edit", "Read", "Skill"):
            pattern = re.compile(
                rf'tool_name:\s*"{tool}"[\s\S]{{0,240}}?session_id:', re.MULTILINE
            )
            with self.subTest(tool=tool):
                self.assertRegex(self.text, pattern)

    def test_session_id_comes_from_opencode_session(self):
        self.assertIn("input.sessionID", self.text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
