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
"""Claude 的 settings.json 必须合并而不是覆盖（在 installer_sandbox 里真实执行 init.sh）。

覆盖：已有用户设置时只追加本插件 hook、旧路径条目被替换、非法 JSON 不动、重复安装无变化、全局级同样合并、
settings.json 是软链、改过参数的旧条目、清单里已没有的事件。

运行：python3 tests/install/test_install_merge_claude_settings.py
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent))

import installer_sandbox as sandbox  # noqa: E402


STALE_DOC_GATE = 'python3 "/old/location/hooks/doc_gate.py" --mode pre'
USER_SETTINGS = {
    "hooks": {
        "PreToolUse": [
            {
                "matcher": "Bash",
                "hooks": [{"type": "command", "command": "echo user-owned-hook"}],
            }
        ]
    },
    "permissions": {"allow": ["Bash(git status:*)"]},
    "model": "sonnet",
}
STALE_SETTINGS = {
    "hooks": {
        "PreToolUse": [
            {
                "matcher": "Edit|Write",
                "hooks": [
                    {
                        "type": "command",
                        "command": STALE_DOC_GATE,
                    }
                ],
            }
        ]
    }
}
# 用户给本插件的旧条目加过参数：命令与安装器版本对不上
CUSTOMIZED_DOC_GATE = STALE_DOC_GATE + " --debug"
CUSTOMIZED_SETTINGS = {
    "hooks": {
        "PreToolUse": [
            {
                "matcher": "Edit|Write",
                "hooks": [{"type": "command", "command": CUSTOMIZED_DOC_GATE}],
            }
        ]
    }
}
# 旧版本的清单里还有 UserPromptSubmit、Stop：没改过的本插件条目要清掉，用户自己的条目保留
RETIRED_EVENT_SETTINGS = {
    "hooks": {
        "UserPromptSubmit": [
            {"hooks": [{"type": "command", "command": STALE_DOC_GATE}]},
            {"hooks": [{"type": "command", "command": "echo user-owned-hook"}]},
        ],
        "Stop": [
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": 'python3 "/old/hooks/skill_script_hook.py"',
                    },
                ]
            }
        ],
    }
}


def hook_commands(settings, event):
    return [
        hook["command"] for group in settings["hooks"][event] for hook in group["hooks"]
    ]


class MergeClaudeSettingsTest(unittest.TestCase):
    @staticmethod
    def read_json(path):
        return json.loads(path.read_text(encoding="utf-8"))

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="t2a-settings-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.repo = sandbox.build_repo(self.root)
        self.plugin = sandbox.plugin_copy(self.repo)

    def install(self, *args):
        proc = sandbox.run(self.repo, *args, home=self.home)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return proc

    def project(self, settings=None):
        project = sandbox.make_project(self.root)
        if settings is not None:
            (project / ".claude").mkdir()
            (project / ".claude" / "settings.json").write_text(
                settings if isinstance(settings, str) else json.dumps(settings),
                encoding="utf-8",
            )
        return project

    def install_claude(self, project):
        return self.install(
            "project", "claude", "--no-knowledge", "--target", str(project)
        )

    def assert_plugin_hooks_merged(self, settings):
        pre = hook_commands(settings, "PreToolUse")
        self.assertIn("echo user-owned-hook", pre)
        self.assertEqual(
            sum(command.endswith('doc_gate.py" --mode pre') for command in pre), 1
        )
        self.assertEqual(sum("skill_script_hook.py" in command for command in pre), 1)
        self.assertEqual(len(settings["hooks"]["SessionStart"]), 1)
        self.assertEqual(len(settings["hooks"]["PostToolUse"]), 2)
        self.assertEqual(settings["permissions"], USER_SETTINGS["permissions"])
        self.assertEqual(settings["model"], "sonnet")

    def test_project_merges_plugin_hooks_into_existing_settings(self):
        project = self.project(settings=USER_SETTINGS)

        self.install_claude(project)

        self.assert_plugin_hooks_merged(
            self.read_json(project / ".claude" / "settings.json")
        )
        backups = sorted((project / ".claude").glob("settings.json.bak.*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(self.read_json(backups[0]), USER_SETTINGS)

    def test_project_without_settings_gets_hooks_only(self):
        project = self.project()

        self.install_claude(project)

        settings = self.read_json(project / ".claude" / "settings.json")
        self.assertEqual(sorted(settings), ["hooks"])
        self.assertEqual(len(hook_commands(settings, "PreToolUse")), 2)
        self.assertEqual(list((project / ".claude").glob("settings.json.bak.*")), [])

    def test_stale_plugin_hook_entry_is_replaced_instead_of_duplicated(self):
        # 插件 clone 搬家后，旧条目里的脚本路径已过期：应当被安装器版本替换，而不是再追加一条
        project = self.project(settings=STALE_SETTINGS)

        self.install_claude(project)

        settings = self.read_json(project / ".claude" / "settings.json")
        doc_gate = [
            command
            for command in hook_commands(settings, "PreToolUse")
            if "doc_gate.py" in command
        ]
        self.assertEqual(len(doc_gate), 1)
        self.assertIn(str(self.plugin / "hooks"), doc_gate[0])

    def test_invalid_settings_json_is_left_alone(self):
        project = self.project()
        (project / ".claude").mkdir()
        path = project / ".claude" / "settings.json"
        path.write_text("{not json", encoding="utf-8")

        proc = self.install_claude(project)

        self.assertEqual(path.read_text(encoding="utf-8"), "{not json")
        self.assertIn("不是合法 JSON", proc.stdout)

    def test_reinstall_leaves_settings_unchanged(self):
        project = self.project(settings=USER_SETTINGS)
        self.install_claude(project)
        settings_path = project / ".claude" / "settings.json"
        before = settings_path.read_bytes()

        proc = self.install_claude(project)

        self.assertEqual(settings_path.read_bytes(), before)
        self.assertEqual(
            len(list((project / ".claude").glob("settings.json.bak.*"))), 1
        )
        self.assertIn("already has the plugin hooks", proc.stdout)

    def test_global_merges_into_user_settings(self):
        settings_path = self.home / ".claude" / "settings.json"
        settings_path.parent.mkdir(parents=True)
        settings_path.write_text(json.dumps(USER_SETTINGS), encoding="utf-8")

        self.install("global", "claude", "--no-knowledge")

        self.assert_plugin_hooks_merged(self.read_json(settings_path))
        self.assertEqual(len(list(settings_path.parent.glob("settings.json.bak.*"))), 1)

    def test_symlinked_settings_is_merged_into_its_target(self):
        # dotfiles 管理：settings.json 是软链。合并结果写进软链指向的文件，软链保留，
        # 备份放在软链旁边，dotfiles 仓库里不留别的文件
        real = self.root / "dotfiles" / "settings.json"
        real.parent.mkdir()
        real.write_text(json.dumps(USER_SETTINGS), encoding="utf-8")
        project = sandbox.make_project(self.root)
        (project / ".claude").mkdir()
        link = project / ".claude" / "settings.json"
        link.symlink_to(real)

        self.install_claude(project)

        self.assertTrue(link.is_symlink())
        self.assert_plugin_hooks_merged(self.read_json(real))
        self.assertEqual(
            [path.name for path in real.parent.iterdir()], ["settings.json"]
        )
        backups = list((project / ".claude").glob("settings.json.bak.*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(self.read_json(backups[0]), USER_SETTINGS)

    def test_entry_with_customized_arguments_is_kept_and_reported(self):
        # 改过参数的旧条目视为用户内容：不替换，与新条目并存，安装输出里给出提示
        project = self.project(settings=CUSTOMIZED_SETTINGS)

        proc = self.install_claude(project)

        pre = hook_commands(
            self.read_json(project / ".claude" / "settings.json"), "PreToolUse"
        )
        self.assertIn(CUSTOMIZED_DOC_GATE, pre)
        self.assertEqual(
            sum(command.endswith('/hooks/doc_gate.py" --mode pre') for command in pre),
            1,
        )
        self.assertIn("改过参数的本插件 hook", proc.stderr)
        self.assertIn(CUSTOMIZED_DOC_GATE, proc.stderr)

    def test_plugin_entries_of_retired_events_are_removed(self):
        project = self.project(settings=RETIRED_EVENT_SETTINGS)

        self.install_claude(project)

        hooks = self.read_json(project / ".claude" / "settings.json")["hooks"]
        user_entry = RETIRED_EVENT_SETTINGS["hooks"]["UserPromptSubmit"][1:]
        self.assertEqual(hooks["UserPromptSubmit"], user_entry)
        self.assertNotIn("Stop", hooks)
        self.assertIn("SessionStart", hooks)


if __name__ == "__main__":
    unittest.main(verbosity=2)
