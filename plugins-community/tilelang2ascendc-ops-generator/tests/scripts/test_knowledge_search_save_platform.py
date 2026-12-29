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
"""knowledge_search.sh --save-platform 的 UT。

Phase 0 解析出的平台要写回 .cannbot/knowledge.env，之后的检索才能解析平台：
每次 Bash 调用都是新 shell，靠 export 传不下去。

运行：python3 tests/scripts/test_knowledge_search_save_platform.py
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "helpers"))

from runtime import BASH  # noqa: E402


SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "knowledge_search.sh"
# 假的 knowledge_query.py：discover 直接成功，search 把参数记进日志并返回空命中
FAKE_QUERY = """#!/usr/bin/env python3
import json, os, sys
if os.environ.get("FAKE_LOG"):
    with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as handle:
        handle.write(json.dumps(sys.argv[1:]) + "\\n")
sys.stdout.write(json.dumps({"hits": []}) + "\\n")
"""


class SavePlatformTest(unittest.TestCase):
    @staticmethod
    def env_lines(path):
        return [
            line
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="t2a-save-platform-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.knowledge = self.root / "knowledge"
        self.project = self.root / "project"
        self.project.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()
        self.log = self.root / "argv.log"
        scripts = self.knowledge / ".agents/skills/knowledge-query/scripts"
        scripts.mkdir(parents=True)
        (scripts / "knowledge_query.py").write_text(FAKE_QUERY, encoding="utf-8")
        registry = self.knowledge / "governance/schemas/registries.yaml"
        registry.parent.mkdir(parents=True)
        registry.write_text(
            "platforms:\n  a2:\n    vendor: ascend\n  a3:\n    vendor: ascend\n",
            encoding="utf-8",
        )

    def env(self):
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("CANNBOT_")
        }
        env.update(HOME=str(self.home), FAKE_LOG=str(self.log))
        return env

    def run_script(self, *args, cwd=None):
        return subprocess.run(
            [BASH, str(SCRIPT), *args],
            cwd=str(cwd or self.project),
            env=self.env(),
            capture_output=True,
            text=True,
            timeout=60,
            shell=False,
        )

    def save(self, platform):
        return self.run_script(
            "--save-platform", platform, "--knowledge-root", str(self.knowledge)
        )

    def test_save_creates_env_file_and_later_search_resolves_platform(self):
        # 未保存平台：按 Agent 定义的写法检索会返回 platform unresolved
        before = self.run_script(
            "--query",
            "tiling",
            "--profile",
            "guides",
            "--knowledge-root",
            str(self.knowledge),
        )
        self.assertIn("platform unresolved", before.stdout)

        proc = self.save("a2")

        self.assertEqual(proc.returncode, 0, proc.stderr)
        env_file = self.project / ".cannbot/knowledge.env"
        self.assertEqual(
            self.env_lines(env_file),
            [
                f"export CANNBOT_KNOWLEDGE_ROOT={self.knowledge}",
                "export CANNBOT_KNOWLEDGE_PLATFORM=a2",
            ],
        )
        # 之后不带 --platform 的检索能解析出平台
        after = self.run_script("--query", "tiling", "--profile", "guides")
        self.assertEqual(after.returncode, 0, after.stderr)
        self.assertIn("platform=a2", after.stdout)
        self.assertNotIn("platform unresolved", after.stdout)

    def test_save_updates_existing_platform_and_keeps_other_lines(self):
        env_file = self.project / ".cannbot/knowledge.env"
        env_file.parent.mkdir()
        env_file.write_text(
            f"export CANNBOT_KNOWLEDGE_ROOT={self.knowledge}\n"
            "export CANNBOT_KNOWLEDGE_PROFILE=consumer\n"
            "export CANNBOT_KNOWLEDGE_PLATFORM=a3\n",
            encoding="utf-8",
        )

        self.save("a2")

        self.assertEqual(
            self.env_lines(env_file),
            [
                f"export CANNBOT_KNOWLEDGE_ROOT={self.knowledge}",
                "export CANNBOT_KNOWLEDGE_PROFILE=consumer",
                "export CANNBOT_KNOWLEDGE_PLATFORM=a2",
            ],
        )

    def test_save_appends_after_a_line_without_newline(self):
        # 末行没有换行符时直接追加，会把两条 export 拼在一起
        env_file = self.project / ".cannbot/knowledge.env"
        env_file.parent.mkdir()
        env_file.write_text(
            f"export CANNBOT_KNOWLEDGE_ROOT={self.knowledge}\n"
            "export CANNBOT_KNOWLEDGE_PROFILE=consumer",
            encoding="utf-8",
        )

        proc = self.save("a2")

        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            self.env_lines(env_file),
            [
                f"export CANNBOT_KNOWLEDGE_ROOT={self.knowledge}",
                "export CANNBOT_KNOWLEDGE_PROFILE=consumer",
                "export CANNBOT_KNOWLEDGE_PLATFORM=a2",
            ],
        )
        self.assertTrue(env_file.read_text(encoding="utf-8").endswith("\n"))
        # 写坏的话这里会解析出错误的根路径或平台
        after = self.run_script("--query", "tiling", "--profile", "guides")
        self.assertEqual(after.returncode, 0, after.stderr)
        self.assertIn("platform=a2", after.stdout)

    def test_save_writes_through_a_symlinked_env_file(self):
        real = self.root / "dotfiles" / "knowledge.env"
        real.parent.mkdir()
        real.write_text(
            f"export CANNBOT_KNOWLEDGE_ROOT={self.knowledge}\n", encoding="utf-8"
        )
        env_file = self.project / ".cannbot/knowledge.env"
        env_file.parent.mkdir()
        env_file.symlink_to(real)

        proc = self.save("a3")

        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(env_file.is_symlink())
        self.assertEqual(
            self.env_lines(real),
            [
                f"export CANNBOT_KNOWLEDGE_ROOT={self.knowledge}",
                "export CANNBOT_KNOWLEDGE_PLATFORM=a3",
            ],
        )

    def test_failed_replace_reports_error_and_keeps_the_env_file(self):
        env_file = self.project / ".cannbot/knowledge.env"
        env_file.parent.mkdir()
        original = f"export CANNBOT_KNOWLEDGE_ROOT={self.knowledge}\n"
        env_file.write_text(original, encoding="utf-8")
        # 假 mv：替换失败
        fake_bin = self.root / "bin"
        fake_bin.mkdir()
        (fake_bin / "mv").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        (fake_bin / "mv").chmod(0o755)
        env = self.env()
        env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"

        proc = subprocess.run(
            [
                BASH,
                str(SCRIPT),
                "--save-platform",
                "a2",
                "--knowledge-root",
                str(self.knowledge),
            ],
            cwd=str(self.project),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            shell=False,
        )

        self.assertEqual(proc.returncode, 2)
        self.assertIn("cannot update", proc.stderr)
        self.assertNotIn("platform saved", proc.stdout)
        self.assertEqual(env_file.read_text(encoding="utf-8"), original)
        self.assertEqual(
            [item.name for item in env_file.parent.iterdir()], ["knowledge.env"]
        )

    def test_save_updates_the_env_file_found_upward(self):
        parent = self.project / ".cannbot"
        parent.mkdir()
        env_file = parent / "knowledge.env"
        env_file.write_text(
            f"export CANNBOT_KNOWLEDGE_ROOT={self.knowledge}\n", encoding="utf-8"
        )
        nested = self.project / "a/b"
        nested.mkdir(parents=True)

        proc = self.run_script("--save-platform", "a3", cwd=nested)

        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("export CANNBOT_KNOWLEDGE_PLATFORM=a3", self.env_lines(env_file))
        self.assertFalse((nested / ".cannbot").exists())

    def test_unregistered_platform_is_rejected_without_writing(self):
        proc = self.save("a9")

        self.assertEqual(proc.returncode, 2)
        self.assertIn("unknown platform: a9", proc.stderr)
        self.assertFalse((self.project / ".cannbot").exists())

    def test_search_mode_still_requires_query_and_profile(self):
        proc = self.run_script("--query", "tiling")

        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
