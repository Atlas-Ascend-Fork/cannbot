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
"""安装后写进用户工程的路径必须能解析（在 installer_sandbox 里真实执行 init.sh）。

覆盖：
- Agent 定义里的 <config>、<skills>、<asc-devkit> 占位符换成安装位置的绝对路径
- 工程路径里带 workflows/<字母> 时，展开出的绝对路径不会被重复加前缀
- 项目级的 CLAUDE.md / AGENTS.md 是渲染副本而不是原样软链，workflows/ 等相对路径换成绝对路径
- Claude Code 的门禁状态目录说明不被改写
- 项目级所有工具都在工程根建 asc-devkit 软链
- 重复安装会刷新渲染副本；早期版本留下的软链会被换成渲染副本

运行：python3 tests/install/test_install_renders_paths.py
"""

import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent))

import installer_sandbox as sandbox  # noqa: E402
from installer_case import InstallerCase  # noqa: E402


RENDERED_MARKER = "<!-- cannbot-rendered-instructions -->"
# 工具 → (配置目录, 技能根, 工程根指令文件)
LAYOUT = {
    "claude": (".claude", ".claude/skills", "CLAUDE.md"),
    "opencode": (".opencode", ".opencode/skills", "AGENTS.md"),
    "codex": (".codex", ".agents/skills", "AGENTS.md"),
    "dsh": (".dsh", ".dsh/skills", "AGENTS.md"),
    "trae": (".trae", ".trae/skills", "AGENTS.md"),
}


class RenderedPathsTest(InstallerCase):
    def install_project(self, tool, project=None):
        project = project or sandbox.make_project(self.root, f"proj-{tool}")
        self.last_stdout = self.install(
            "project", tool, "--no-knowledge", "--target", str(project)
        ).stdout
        config, skill_root, instructions = LAYOUT[tool]
        return project, project / config, project / skill_root, project / instructions

    # ── Agent 定义 ─────────────────────────────────────────────────────────────

    def assert_agent_definition_resolves(self, config, skill_root):
        """Agent 定义里不再有占位符，写进去的路径都能解析。"""
        text = (config / "agents/tilelang2ascendc-kernel-generator.md").read_text(
            encoding="utf-8"
        )
        for placeholder in ("<config>", "<skills>", "<asc-devkit>"):
            self.assertNotIn(placeholder, text)
        # (渲染后的片段, 片段里引用的路径)；knowledge_search.sh 只在启用固定知识时才会链接，
        # 沙箱用 --no-knowledge，所以只核对片段本身
        expected = [
            (f'KS="{config}/scripts/knowledge_search.sh"', None),
            (f'--builtin-root "{config}/knowledge"', config / "knowledge"),
            (
                f'"{skill_root}/tilelang2ascendc-knowledge/scripts/knowledge_store.py"',
                skill_root / "tilelang2ascendc-knowledge/scripts/knowledge_store.py",
            ),
            (
                f"ASC_DEVKIT_DIR={self.plugin}/asc-devkit",  # 文档检索脚本的环境变量
                self.plugin / "asc-devkit",
            ),
        ]
        for fragment, path in expected:
            self.assertIn(fragment, text)
            if path is not None:
                self.assertTrue(path.exists(), fragment)

    def test_agent_definition_placeholders_resolve_to_installed_paths(self):
        for tool in LAYOUT:
            with self.subTest(tool=tool):
                _, config, skill_root, _ = self.install_project(tool)
                self.assert_agent_definition_resolves(config, skill_root)

    def test_project_under_a_workflows_directory_is_not_prefixed_twice(self):
        # 工程路径里带 workflows/<字母> 时，占位符展开出的绝对路径不能再被 workflows/ 规则加前缀
        parent = self.root / "workflows"
        parent.mkdir()
        project = sandbox.make_project(parent, "demo")

        _, config, skill_root, _ = self.install_project("opencode", project)

        self.assert_agent_definition_resolves(config, skill_root)
        text = (config / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn(f"`{skill_root}/tilelang-op-design/SKILL.md`", text)
        self.assertNotIn(f"{config}/workflows/demo", text)

    # ── 编排指令 ───────────────────────────────────────────────────────────────

    def test_project_instructions_are_rendered_copies(self):
        for tool in LAYOUT:
            with self.subTest(tool=tool):
                _, config, skill_root, instructions = self.install_project(tool)
                targets = [instructions]
                if tool != "claude":
                    targets.append(config / "AGENTS.md")

                for target in targets:
                    self.assertFalse(target.is_symlink())
                    text = target.read_text(encoding="utf-8")
                    self.assertIn(RENDERED_MARKER, text)
                    self.assertTrue(
                        text.startswith("---\nname: tilelang2ascendc-ops-generator")
                    )
                    # workflows/ 相对路径换成了配置根下的绝对路径
                    self.assertIn(f"{config}/workflows/templates/archive_tasks/", text)
                    self.assertNotIn(" workflows/templates/archive_tasks/", text)
                    # skill 路径映射到技能根
                    self.assertIn(f"{skill_root}/tilelang-op-design/SKILL.md", text)
                    self.assertTrue(
                        (skill_root / "tilelang-op-design/SKILL.md").is_file()
                    )
                    # asc-devkit 占位符换成 clone 的绝对路径
                    self.assertIn(f"{self.plugin}/asc-devkit/docs/zh/api/", text)
                    # Claude Code 门禁状态目录的说明不能被当成 hook 脚本路径改写
                    self.assertNotIn(f"{self.plugin}/hooks/state", text)
                    # 协议写在工程根时宿主会加载：不能误报"编排协议未生效"
                    self.assertNotIn("未生效", self.last_stdout)

    def test_global_instructions_have_absolute_paths(self):
        self.install("global", "claude", "--no-knowledge")

        text = (self.home / ".claude/CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn(
            str(self.home / ".claude/workflows/templates/archive_tasks"), text
        )
        self.assertTrue((self.home / ".claude/asc-devkit").is_symlink())

    # ── 刷新与旧软链的替换 ──────────────────────────────────────────────────

    def test_reinstall_refreshes_rendered_copy(self):
        project = sandbox.make_project(self.root)
        self.install("project", "claude", "--no-knowledge", "--target", str(project))
        source = self.plugin / "AGENTS.md"
        source.write_text(
            source.read_text(encoding="utf-8") + "\nREFRESH-MARKER\n", encoding="utf-8"
        )

        self.install("project", "claude", "--no-knowledge", "--target", str(project))

        self.assertIn(
            "REFRESH-MARKER", (project / "CLAUDE.md").read_text(encoding="utf-8")
        )

    def test_symlink_from_old_installer_is_replaced_by_rendered_copy(self):
        project = sandbox.make_project(self.root)
        (project / "CLAUDE.md").symlink_to(self.plugin / "AGENTS.md")

        self.install("project", "claude", "--no-knowledge", "--target", str(project))

        root_md = project / "CLAUDE.md"
        self.assertFalse(root_md.is_symlink())
        self.assertIn(RENDERED_MARKER, root_md.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
