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
"""安装器的几处小修（在 installer_sandbox 里真实执行 init.sh）。

覆盖：
- 除 Codex 外，项目级安装不在工程里另建 .agents/skills/
- Codex / DSH 从子目录执行时，暂存知识目录和 knowledge.env 跟随工程根（仓库根），而不是当前子目录
- 检索索引已经建好时，知识仓安装器收到 --skip-resources；索引不存在时不传
- 所有项目级安装都在工程根建 asc-devkit 软链
- 版本号与 .claude-plugin/plugin.json 一致

运行：python3 tests/install/test_install_misc.py
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_knowledge  # noqa: E402
import installer_sandbox as sandbox  # noqa: E402


class InstallMiscTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="t2a-misc-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.repo = sandbox.build_repo(self.root)
        self.plugin = sandbox.plugin_copy(self.repo)
        fake_knowledge.add_to(self.repo)

    def install(self, *args, cwd=None):
        proc = sandbox.run(self.repo, *args, home=self.home, cwd=cwd)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return proc

    def test_only_codex_creates_agents_skills_in_project(self):
        for tool, expected in (
            ("claude", False),
            ("opencode", False),
            ("dsh", False),
            ("trae", False),
            ("codex", True),
        ):
            with self.subTest(tool=tool):
                project = sandbox.make_project(self.root, f"proj-{tool}")
                self.install(
                    "project", tool, "--no-knowledge", "--target", str(project)
                )
                self.assertEqual((project / ".agents").exists(), expected)

    def test_codex_and_dsh_keep_knowledge_files_at_project_root_from_subdirectory(self):
        for tool in ("codex", "dsh"):
            with self.subTest(tool=tool):
                project = sandbox.make_project(self.root, f"proj-{tool}")
                nested = project / "a/b"
                nested.mkdir(parents=True)

                self.install("project", tool, cwd=nested)

                # 技能、编排协议、暂存知识和 knowledge.env 都在工程根，当前子目录里什么都不留
                self.assertTrue((project / ".tilelang2ascendc/knowledge").is_dir())
                env = project / ".cannbot/knowledge.env"
                self.assertIn(
                    "export CANNBOT_KNOWLEDGE_ROOT=", env.read_text(encoding="utf-8")
                )
                self.assertFalse((nested / ".cannbot").exists())
                self.assertFalse((nested / ".tilelang2ascendc").exists())
                self.assertFalse((project / "a/.tilelang2ascendc").exists())

    def test_skip_resources_is_passed_only_when_the_index_exists(self):
        # 索引已经建好就不再联网下载外部文档：那一步在受限网络下会失败，知识被标成 degraded
        for indexed in (True, False):
            with self.subTest(indexed=indexed):
                root = self.root / f"knowledge-{indexed}"
                repo = sandbox.build_repo(root)
                log = fake_knowledge.add_to(repo, indexed=indexed)
                project = sandbox.make_project(root, "proj")
                proc = sandbox.run(
                    repo, "project", "claude", "--target", str(project), home=self.home
                )
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertEqual(
                    "--skip-resources" in fake_knowledge.args_of(log), indexed
                )

    def test_asc_devkit_is_linked_into_project_root_for_every_tool(self):
        # AGENTS.md 和 skill 文档都按工程根的相对路径 asc-devkit/docs/… 引用官方文档
        for tool in ("claude", "opencode", "codex", "dsh", "trae"):
            with self.subTest(tool=tool):
                project = sandbox.make_project(self.root, f"devkit-{tool}")

                self.install(
                    "project", tool, "--no-knowledge", "--target", str(project)
                )

                self.assertEqual(
                    (project / "asc-devkit").resolve(), self.plugin / "asc-devkit"
                )

    def test_manifest_version_comes_from_plugin_manifest(self):
        project = sandbox.make_project(self.root)

        self.install("project", "claude", "--no-knowledge", "--target", str(project))

        expected = json.loads(
            (self.plugin / ".claude-plugin/plugin.json").read_text(encoding="utf-8")
        )["version"]
        manifest = json.loads(
            (project / ".claude/cannbot-manifest.json").read_text(encoding="utf-8")
        )
        self.assertEqual(manifest["version"], expected)


if __name__ == "__main__":
    unittest.main(verbosity=2)
