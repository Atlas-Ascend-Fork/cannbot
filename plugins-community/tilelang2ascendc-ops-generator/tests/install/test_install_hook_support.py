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
"""只给有可用适配的宿主安装 hook（在 installer_sandbox 里真实执行 init.sh）。

Claude 走 settings.json，OpenCode 走 cannbot-gate.ts 桥接。其余宿主原来会被装上一份
Claude 格式的 hooks.json（占位符未替换、事件名和工具名也是 Claude 的），不会生效。

运行：python3 tests/install/test_install_hook_support.py
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent))

import installer_sandbox as sandbox  # noqa: E402


# 工具 → 配置目录
CONFIG_DIR = {
    "claude": ".claude",
    "opencode": ".opencode",
    "trae": ".trae",
    "cursor": ".cursor",
    "copilot": ".github",
    "codearts": ".codeartsdoer",
    "codex": ".codex",
    "dsh": ".dsh",
}
WITH_HOOKS = ("claude", "opencode")
WITHOUT_HOOKS = ("trae", "cursor", "copilot", "codearts", "codex", "dsh")


class HookSupportTest(unittest.TestCase):
    @staticmethod
    def _regular_files(directory):
        return [
            path.read_text(encoding="utf-8")
            for path in directory.rglob("*.json")
            if path.is_file()
        ]

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="t2a-hooks-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.repo = sandbox.build_repo(self.root)

    def install(self, tool):
        project = sandbox.make_project(self.root, f"proj-{tool}")
        proc = sandbox.run(
            self.repo,
            "project",
            tool,
            "--no-knowledge",
            "--target",
            str(project),
            home=self.home,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return project, proc

    def test_hosts_without_adapter_get_no_hooks(self):
        for tool in WITHOUT_HOOKS:
            with self.subTest(tool=tool):
                project, proc = self.install(tool)
                config = project / CONFIG_DIR[tool]

                self.assertFalse((config / "hooks").exists())
                manifest = json.loads(
                    (config / "cannbot-manifest.json").read_text(encoding="utf-8")
                )
                self.assertEqual(manifest["installed_hooks"], [])
                self.assertNotIn(
                    "${CLAUDE_PLUGIN_ROOT}", "\n".join(self._regular_files(config))
                )
                self.assertIn("未适配 hook 门禁", proc.stdout)

    def test_claude_and_opencode_keep_their_hooks(self):
        project, _ = self.install("claude")
        self.assertTrue((project / ".claude/hooks/doc_gate.py").is_file())
        settings = json.loads(
            (project / ".claude/settings.json").read_text(encoding="utf-8")
        )
        self.assertEqual(len(settings["hooks"]["PreToolUse"]), 2)

        project, _ = self.install("opencode")
        self.assertTrue((project / ".opencode/hooks/doc_gate.py").is_file())
        self.assertTrue((project / ".opencode/plugin/cannbot-gate.ts").is_file())
        self.assertFalse((project / ".opencode/settings.json").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
