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
"""安装器不得覆盖用户已有的指令文件（在 installer_sandbox 里真实执行 init.sh）。

覆盖：
- 项目级：工程已有的 CLAUDE.md / AGENTS.md 原样保留；AGENTS.md 类工具不读取配置目录下的副本，
  安装器明说编排协议未生效并给出合并命令
- 全局级：已有的用户指令文件按受管块合并；重复安装字节不变、不再新增备份；软链写进真实文件
- 全局级：只有以插件 frontmatter 开头的整份副本才算安装器产物，替换前备份；用户文件里提到插件名不算

运行：python3 tests/install/test_install_preserves_user_files.py
"""

import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent))

import installer_sandbox as sandbox  # noqa: E402
from installer_case import InstallerCase  # noqa: E402


INSTR_BEGIN = "<!-- cannbot:tilelang2ascendc-ops-generator:instructions:start -->"
PROTO_BEGIN = "<!-- cannbot:tilelang2ascendc-ops-generator:dsh-protocol:start -->"
PROTO_END = "<!-- cannbot:tilelang2ascendc-ops-generator:dsh-protocol:end -->"
OLD_FULL_COPY = (
    "---\n"
    "name: tilelang2ascendc-ops-generator\n"
    "description: written by an old installer\n"
    "---\n\nold body\n"
)
RENDERED_MARKER = "<!-- cannbot-rendered-instructions -->"


class PreserveUserInstructionsTest(InstallerCase):
    def user_file(self, relative, text):
        path = self.home / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def backups(self, path):
        return sorted(path.parent.glob(path.name + ".bak.*"))

    # ── 项目级 ─────────────────────────────────────────────────────────────────

    def test_project_claude_keeps_user_claude_md(self):
        project = sandbox.make_project(self.root)
        user_md = "# user project instructions\nkeep me\n"
        (project / "CLAUDE.md").write_text(user_md, encoding="utf-8")

        proc = self.install(
            "project", "claude", "--no-knowledge", "--target", str(project)
        )

        self.assertFalse((project / "CLAUDE.md").is_symlink())
        self.assertEqual((project / "CLAUDE.md").read_text(encoding="utf-8"), user_md)
        # 编排协议改写到 .claude/CLAUDE.md，Claude Code 两处都会加载
        alt = project / ".claude" / "CLAUDE.md"
        self.assertIn(RENDERED_MARKER, alt.read_text(encoding="utf-8"))
        self.assertIn("未覆盖", proc.stdout)

    def test_project_claude_without_user_file_writes_root_claude_md(self):
        project = sandbox.make_project(self.root)

        self.install("project", "claude", "--no-knowledge", "--target", str(project))

        root_md = project / "CLAUDE.md"
        self.assertFalse(root_md.is_symlink())
        self.assertIn(RENDERED_MARKER, root_md.read_text(encoding="utf-8"))
        self.assertFalse((project / ".claude" / "CLAUDE.md").exists())

    def test_project_keeps_existing_agents_md(self):
        for tool, config in (("opencode", ".opencode"), ("codex", ".codex")):
            with self.subTest(tool=tool):
                project = sandbox.make_project(self.root, f"proj-{tool}")
                user_md = "# user agent instructions\nkeep me\n"
                (project / "AGENTS.md").write_text(user_md, encoding="utf-8")

                proc = self.install(
                    "project", tool, "--no-knowledge", "--target", str(project)
                )

                self.assertEqual(
                    (project / "AGENTS.md").read_text(encoding="utf-8"), user_md
                )
                config_agents = project / config / "AGENTS.md"
                self.assertIn(
                    RENDERED_MARKER, config_agents.read_text(encoding="utf-8")
                )
                self.assertIn("未覆盖", proc.stdout)
                # 这些宿主只读工程根 AGENTS.md：配置目录里的副本只是合并底稿，必须明说协议未生效
                self.assertIn(f"{tool} 也不读取 {config_agents}", proc.stdout)
                self.assertIn(f"{tool} 只读工程根 AGENTS.md，需手动合并", proc.stdout)
                self.assertIn(
                    f"cat {config_agents} >> {project}/AGENTS.md", proc.stdout
                )

    # ── 全局级 ─────────────────────────────────────────────────────────────────

    def test_global_user_instructions_are_merged_with_backup(self):
        # 用户规范里提到插件名不等于安装器产物：保留原文、追加受管块、写前备份；
        # 重复安装字节不变，也不再新增备份
        for tool, relative in (
            ("claude", ".claude/CLAUDE.md"),
            ("codex", ".codex/AGENTS.md"),
            ("opencode", ".config/opencode/AGENTS.md"),
        ):
            with self.subTest(tool=tool):
                user_md = (
                    f"# user {tool} instructions\n"
                    "name: tilelang2ascendc-ops-generator 是常用插件\n"
                    f"keep me {tool}\n"
                )
                target = self.user_file(relative, user_md)

                proc = self.install("global", tool, "--no-knowledge")

                text = target.read_text(encoding="utf-8")
                self.assertTrue(text.startswith(user_md))
                self.assertEqual(
                    (text.count(INSTR_BEGIN), text.count(PROTO_BEGIN)), (1, 0)
                )
                self.assertIn(
                    f"{INSTR_BEGIN}\n---\nname: tilelang2ascendc-ops-generator", text
                )
                backups = self.backups(target)
                self.assertEqual(
                    [path.read_text(encoding="utf-8") for path in backups], [user_md]
                )
                self.assertIn(f"backup : {backups[0]}", proc.stdout)

                self.install("global", tool, "--no-knowledge")
                self.assertEqual(target.read_text(encoding="utf-8"), text)
                self.assertEqual(self.backups(target), backups)

    def test_global_dsh_keeps_user_content_and_protocol_block(self):
        protocol = f"{PROTO_BEGIN}\ndispatch rules\n{PROTO_END}\n"
        target = self.user_file(
            ".dsh/AGENTS.md", f"# user dsh instructions\n\n{protocol}"
        )

        self.install("global", "dsh", "--no-knowledge")

        text = target.read_text(encoding="utf-8")
        self.assertEqual((text.count(PROTO_BEGIN), text.count(INSTR_BEGIN)), (1, 1))
        self.assertLess(text.index("# user dsh instructions"), text.index(INSTR_BEGIN))
        self.assertLess(text.index(INSTR_BEGIN), text.index(PROTO_BEGIN))

        self.install("global", "dsh", "--no-knowledge")
        self.assertEqual(target.read_text(encoding="utf-8"), text)
        self.assertEqual(len(self.backups(target)), 1)

    def test_global_first_install_uses_managed_block(self):
        # 首次写入就用受管块：用户之后追加的内容落在块外，重装时不会被当成插件正文替换
        target = self.home / ".codex/AGENTS.md"
        self.install("global", "codex", "--no-knowledge")
        with target.open("a", encoding="utf-8") as handle:
            handle.write("\nmy appendix\n")

        self.install("global", "codex", "--no-knowledge")

        # 用户内容排到受管块之前，文件确实被改写，所以留一份备份；再装一次字节不变
        text = target.read_text(encoding="utf-8")
        self.assertEqual((text.count(INSTR_BEGIN), text.count("my appendix")), (1, 1))
        self.assertEqual(len(self.backups(target)), 1)
        self.install("global", "codex", "--no-knowledge")
        self.assertEqual(target.read_text(encoding="utf-8"), text)
        self.assertEqual(len(self.backups(target)), 1)

    def test_global_old_full_copy_with_user_appendix_is_backed_up(self):
        # 早期版本整份写入的副本以插件 frontmatter 开头：换成受管块，
        # 追加在后面的用户内容不丢，留在备份里
        target = self.user_file(".claude/CLAUDE.md", OLD_FULL_COPY + "\nmy appendix\n")

        proc = self.install("global", "claude", "--no-knowledge")

        text = target.read_text(encoding="utf-8")
        self.assertEqual((text.count(INSTR_BEGIN), text.count("old body")), (1, 0))
        backups = self.backups(target)
        self.assertEqual(len(backups), 1)
        self.assertIn("my appendix", backups[0].read_text(encoding="utf-8"))
        self.assertIn(f"backup : {backups[0]}", proc.stdout)

    def test_global_symlinked_instructions_are_merged_into_the_target(self):
        # dotfiles 管理的软链：内容写进真实文件，软链保留，备份放在软链旁边
        real = self.user_file("dotfiles/agents.md", "# user rules\nkeep me\n")
        link = self.home / ".codex/AGENTS.md"
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(real)

        self.install("global", "codex", "--no-knowledge")

        text = real.read_text(encoding="utf-8")
        self.assertTrue(link.is_symlink())
        self.assertTrue(text.startswith("# user rules\nkeep me\n\n"))
        self.assertEqual((text.count(INSTR_BEGIN), len(self.backups(link))), (1, 1))
        self.assertEqual(self.backups(real), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
