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
"""安装器集成测试的公共夹具：每个用例一套独立的沙箱仓库和 HOME。

用法：测试类继承 InstallerCase，即可使用 self.repo / self.plugin / self.home 和
断言安装成功的 self.install()。
"""

import sys
import tempfile
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent))

import installer_sandbox as sandbox  # noqa: E402


class InstallerCase(unittest.TestCase):
    """在临时目录里伪造仓库布局；临时目录随用例清理。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="t2a-install-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.repo = sandbox.build_repo(self.root)
        self.plugin = sandbox.plugin_copy(self.repo)

    def install(self, *args):
        """执行一次安装并断言成功，返回 CompletedProcess。"""
        proc = sandbox.run(self.repo, *args, home=self.home)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return proc
