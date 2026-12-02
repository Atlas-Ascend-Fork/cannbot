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
"""hooks/lib/paths.sh 的 UT：B1/B2 路径安全校验。

运行：python3 tests/hooks/test_paths_sh.py
"""

import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "helpers"))

from plugin_sandbox import PluginSandbox  # noqa: E402


class PathSafetyTest(unittest.TestCase):
    def setUp(self):
        self.sandbox = PluginSandbox()
        self.addCleanup(self.sandbox.cleanup)
        self.library = self.sandbox.hooks / "lib" / "paths.sh"

    def check(self, command, extra_env=None):
        script = f'source "{self.library}"\ncheck_bash_path_safety "$CMD"\n'
        env = {"CMD": command}
        if extra_env:
            env.update(extra_env)
        return self.sandbox.run_bash(script, extra_env=env)

    def test_empty_command_is_safe(self):
        self.assertEqual(self.check("").returncode, 0)

    def test_non_destructive_command_is_ignored(self):
        for command in ("ls -l ${DIR}/out", "cat ${DIR}/x", "mkdir -p out"):
            with self.subTest(command=command):
                self.assertEqual(self.check(command).returncode, 0)

    def test_safe_destructive_commands(self):
        for command in ("rm -rf /tmp/known", "cp a b", "mv out/in out/out"):
            with self.subTest(command=command):
                self.assertEqual(self.check(command).returncode, 0)

    def test_empty_variable_used_as_path_is_blocked(self):
        for command in (
            "rm -rf ${DIR}/out",
            "rm -rf $DIR/out",
            "cp $SRC/file dest",
            "mv ${SRC}/x dest",
        ):
            with self.subTest(command=command):
                proc = self.check(command)
                self.assertEqual(proc.returncode, 1)
                self.assertIn("B1:", proc.stderr)

    def test_set_variable_is_allowed(self):
        proc = self.check("rm -rf ${DIR}/out", extra_env={"DIR": "/tmp/safe"})
        self.assertEqual(proc.returncode, 0)

    def test_variable_resolving_to_home_is_blocked(self):
        proc = self.check("rm -rf $HOME/work")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("B2:", proc.stderr)

    def test_literal_root_paths_are_blocked(self):
        for command in ("rm -rf /", "rm -rf /root"):
            with self.subTest(command=command):
                proc = self.check(command)
                self.assertEqual(proc.returncode, 1)
                self.assertIn("B2:", proc.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
