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
"""hooks/hooks.json 的 UT：脚本可达性与超时配置。

Bash 钩子内部允许 1800 秒执行评测脚本；外层 hooks.json 的 timeout 必须更大，
否则 harness 先杀钩子，评测被中断且可能重复执行。
运行：python3 tests/hooks/test_hooks_manifest.py
"""

import json
import re
import unittest
from pathlib import Path


PLUGIN_ROOT = Path(__file__).resolve().parents[2]
HOOKS_JSON = PLUGIN_ROOT / "hooks" / "hooks.json"
SKILL_HOOK = PLUGIN_ROOT / "hooks" / "skill_script_hook.py"
PLUGIN_ROOT_TOKEN = "${CLAUDE_PLUGIN_ROOT}/"


class HooksManifestTest(unittest.TestCase):
    def setUp(self):
        self.manifest = json.loads(HOOKS_JSON.read_text(encoding="utf-8"))

    def hooks(self):
        for event, groups in self.manifest["hooks"].items():
            for group in groups:
                for hook in group["hooks"]:
                    yield event, group, hook

    def test_every_hook_has_positive_timeout(self):
        for event, _group, hook in self.hooks():
            with self.subTest(event=event, command=hook["command"]):
                timeout = hook.get("timeout")
                # bool is a subclass of int, so timeout=true would pass
                # assertIsInstance; require the exact type instead.
                self.assertIs(type(timeout), int)
                self.assertGreater(timeout, 0)

    def test_bash_hook_timeout_exceeds_internal_limit(self):
        internal = int(
            re.search(r"timeout=(\d+)", SKILL_HOOK.read_text(encoding="utf-8")).group(1)
        )
        bash_hook = next(
            hook
            for event, group, hook in self.hooks()
            if event == "PreToolUse" and group.get("matcher") == "Bash"
        )
        self.assertGreater(bash_hook["timeout"], internal)

    def test_commands_reference_existing_scripts(self):
        for event, _group, hook in self.hooks():
            targets = re.findall(
                re.escape(PLUGIN_ROOT_TOKEN) + r"([^\s\"']+)", hook["command"]
            )
            with self.subTest(event=event, command=hook["command"]):
                self.assertTrue(targets)
                for relative in targets:
                    self.assertTrue((PLUGIN_ROOT / relative).is_file(), relative)


if __name__ == "__main__":
    unittest.main(verbosity=2)
