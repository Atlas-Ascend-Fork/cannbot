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
"""OpenCode 安装产物的沙箱 UT。

用最小的假 skills 仓跑一遍 `init.sh project opencode --offline --skills-repo ...`，
验证 agent 渲染、桥接插件、opencode.json 深度与 .claude/skills 兼容软链。

运行：python3 tests/install/test_init_opencode.py
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "helpers"))

from runtime import BASH  # noqa: E402


PLUGIN_SRC = Path(__file__).resolve().parents[2]


def declared_skills() -> set:
    names = set()
    files = [PLUGIN_SRC / "AGENTS.md", *sorted((PLUGIN_SRC / "agents").glob("*.md"))]
    for path in files:
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        match = re.match(r"^---\n(.*?)\n---", text, re.DOTALL)
        if not match:
            continue
        block = re.search(r"^skills:\n((?:\s+-\s.+\n?)*)", match.group(1), re.MULTILINE)
        if block:
            names.update(re.findall(r"^\s+-\s+(.+)$", block.group(0), re.MULTILINE))
    return names


class InitOpenCodeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ascendc-evo-opencode-")
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

        self.plugin = self.root / "plugin"
        shutil.copytree(
            PLUGIN_SRC,
            self.plugin,
            ignore=shutil.ignore_patterns(
                "__pycache__", "*.pyc", ".git", ".opencode", ".claude", "tests"
            ),
        )
        self.source_agents_md = (self.plugin / "AGENTS.md").read_text(encoding="utf-8")
        self.home = self.root / "home"
        self.home.mkdir()
        self.project = self.root / "project"
        self.project.mkdir()

        self.skills = self.root / "cannbot-skills"
        for name in declared_skills():
            skill = self.skills / "community" / "ops" / name
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text(f"# {name}\n", encoding="utf-8")

    def run_init(self):
        env = os.environ.copy()
        env["HOME"] = str(self.home)
        return subprocess.run(
            [
                BASH,
                str(self.plugin / "init.sh"),
                "project",
                "opencode",
                "--skills-repo",
                str(self.skills),
                "--offline",
                "--project",
                str(self.plugin),
            ],
            capture_output=True,
            text=True,
            env=env,
            cwd=str(self.plugin),
            timeout=120,
            shell=False,
        )

    def test_install_generates_opencode_artifacts(self):
        proc = self.run_init()
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)

        config = json.loads((self.plugin / ".opencode" / "opencode.json").read_text())
        self.assertGreaterEqual(int(config.get("subagent_depth", 0)), 2)

        bridge = self.plugin / ".opencode" / "plugin" / "cannbot-gate.ts"
        self.assertTrue(bridge.is_file(), msg=str(bridge))

        agents_dir = self.plugin / ".opencode" / "agents"
        self.assertTrue((agents_dir / "lingxi-evo.md").is_file())
        self.assertTrue((agents_dir / "evo-reviewer.md").is_file())

        lingxi = (agents_dir / "lingxi-evo.md").read_text(encoding="utf-8")
        self.assertIn("background=false", lingxi)
        self.assertIn(f"{self.plugin}/.opencode/skills/", lingxi)
        for stale in ("run_in_background", "general-purpose", ".claude/skills/"):
            self.assertNotIn(stale, lingxi)

        # OpenCode 的 agent schema 不接受 permission map 里的 "*" 键。
        self.assertNotIn('"*": allow', lingxi)
        reviewer = (agents_dir / "evo-reviewer.md").read_text(encoding="utf-8")
        self.assertIn("permission: allow", reviewer)
        partial = (agents_dir / "lingxi-partial.md").read_text(encoding="utf-8")
        self.assertIn("external_directory: allow", partial)

        compat = self.plugin / ".claude" / "skills"
        self.assertTrue(compat.is_symlink(), msg=str(compat))

        rendered = (self.plugin / ".opencode" / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("background: false", rendered)
        self.assertIn("opencode run", rendered)
        for stale in ("run_in_background", "claude -p"):
            self.assertNotIn(stale, rendered)
        # 主入口源文件必须保持不动（OpenCode 读取 .opencode/AGENTS.md）
        self.assertEqual(
            (self.plugin / "AGENTS.md").read_text(encoding="utf-8"),
            self.source_agents_md,
        )

    def test_invalid_opencode_json_is_preserved(self):
        config = self.plugin / ".opencode" / "opencode.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text("{ not valid json", encoding="utf-8")

        proc = self.run_init()
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("cannot parse OpenCode config", proc.stderr)
        self.assertEqual(config.read_text(encoding="utf-8"), "{ not valid json")


if __name__ == "__main__":
    unittest.main(verbosity=2)
