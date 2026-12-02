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
"""插件清单与元数据一致性 UT：hooks.json / plugin.json / plugin-sources.json / agent 定义。

运行：python3 tests/metadata/test_manifests.py
"""

import itertools
import json
import re
import unittest
from pathlib import Path


PLUGIN_ROOT = Path(__file__).resolve().parents[2]
HOOKS_JSON = PLUGIN_ROOT / "hooks" / "hooks.json"
PLUGIN_JSON = PLUGIN_ROOT / ".claude-plugin" / "plugin.json"
SOURCES_JSON = PLUGIN_ROOT / "plugin-sources.json"
AGENTS_MD = PLUGIN_ROOT / "AGENTS.md"
AGENTS_DIR = PLUGIN_ROOT / "agents"


def iter_hooks(manifest):
    """依次产出 (event, hook)，避免在用例里写三层循环。"""
    for event, groups in manifest["hooks"].items():
        for hook in itertools.chain.from_iterable(g["hooks"] for g in groups):
            yield event, hook


def read_frontmatter(path):
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---"):
        return ""
    end = text.find("\n---", 3)
    if end < 0:
        return ""
    return text[3:end]


def frontmatter_value(frontmatter, key):
    match = re.search(rf"^{re.escape(key)}:\s*(.+)$", frontmatter, re.MULTILINE)
    return match.group(1).strip() if match else ""


def frontmatter_list(frontmatter, key):
    lines = frontmatter.splitlines()
    items = []
    collecting = False
    for line in lines:
        if collecting:
            match = re.match(r"^\s+-\s+(\S+)\s*$", line)
            if match:
                items.append(match.group(1))
                continue
            if line.strip():
                collecting = False
        if re.match(rf"^{re.escape(key)}:\s*$", line):
            collecting = True
    return items


class HooksManifestTest(unittest.TestCase):
    def setUp(self):
        self.manifest = json.loads(HOOKS_JSON.read_text(encoding="utf-8"))

    def test_expected_hook_events(self):
        hooks = self.manifest["hooks"]
        self.assertIn("PreToolUse", hooks)
        self.assertIn("Stop", hooks)
        self.assertIn("SubagentStop", hooks)

    def test_hook_commands_reference_existing_scripts(self):
        for event, hook in iter_hooks(self.manifest):
            command = hook["command"]
            relative = command.split("${CLAUDE_PLUGIN_ROOT}/")[-1]
            with self.subTest(event=event, command=command):
                self.assertTrue((PLUGIN_ROOT / relative).is_file())

    def test_hooks_have_positive_timeouts(self):
        for event, hook in iter_hooks(self.manifest):
            with self.subTest(event=event):
                self.assertGreater(int(hook["timeout"]), 0)


class PluginManifestTest(unittest.TestCase):
    def setUp(self):
        self.manifest = json.loads(PLUGIN_JSON.read_text(encoding="utf-8"))

    def test_identity_fields(self):
        self.assertEqual(self.manifest["name"], "ascendc-ops-perf-evolution")
        self.assertTrue(self.manifest["version"])

    def test_declared_agents_exist(self):
        for agent in self.manifest["agents"]:
            with self.subTest(agent=agent):
                self.assertTrue((PLUGIN_ROOT / agent).is_file())


class PluginSourcesTest(unittest.TestCase):
    def setUp(self):
        self.sources = json.loads(SOURCES_JSON.read_text(encoding="utf-8"))

    def test_skill_entries_are_relative_paths(self):
        entries = self.sources["skills"]
        self.assertTrue(entries)
        for entry in entries:
            with self.subTest(entry=entry):
                self.assertFalse(entry.startswith("/"))
                self.assertIn("/", entry)

    def test_repository_points_to_vendor_submodule(self):
        self.assertEqual(self.sources["skillsRepository"], "vendor/cannbot-skills")


class AgentDefinitionTest(unittest.TestCase):
    def test_agents_name_matches_file(self):
        for path in sorted(AGENTS_DIR.glob("*.md")):
            frontmatter = read_frontmatter(path)
            with self.subTest(agent=path.name):
                self.assertEqual(frontmatter_value(frontmatter, "name"), path.stem)
                self.assertEqual(frontmatter_value(frontmatter, "mode"), "subagent")

    def test_orchestrator_skills_match_sources(self):
        orchestrator = frontmatter_list(read_frontmatter(AGENTS_MD), "skills")
        declared = {
            Path(entry).name
            for entry in json.loads(SOURCES_JSON.read_text(encoding="utf-8"))["skills"]
        }
        self.assertTrue(orchestrator)
        self.assertEqual(set(orchestrator), declared)

    def test_agent_skills_are_declared(self):
        declared = set(frontmatter_list(read_frontmatter(AGENTS_MD), "skills"))
        for path in sorted(AGENTS_DIR.glob("*.md")):
            skills = frontmatter_list(read_frontmatter(path), "skills")
            with self.subTest(agent=path.name):
                self.assertTrue(set(skills).issubset(declared))


if __name__ == "__main__":
    unittest.main(verbosity=2)
