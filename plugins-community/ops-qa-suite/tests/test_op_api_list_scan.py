# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------
"""Unit tests for scan-op-api-list op_api_list_scan.py."""

import contextlib
import importlib.util
import io
import json
import os
import runpy
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

_PLUGIN_ROOT = Path(__file__).resolve().parents[1]
_SCAN_SCRIPT_PATH = (
    _PLUGIN_ROOT / ".opencode/skills/scan-op-api-list/scripts/op_api_list_scan.py"
)


def _empty_safe_load(*_args, **_kwargs):
    """在缺少 PyYAML 时提供空字典占位加载函数。"""
    return {}


def _ensure_yaml_stub():
    """在缺少 PyYAML 的精简测试环境中提供最小占位模块，保证纯单测可导入。"""
    if importlib.util.find_spec("yaml") is not None or "yaml" in sys.modules:
        return
    stub = types.ModuleType("yaml")
    stub.safe_load = _empty_safe_load
    sys.modules["yaml"] = stub


def _load_scan_module():
    """按绝对路径加载被测脚本模块，避免污染 sys.path。"""
    _ensure_yaml_stub()
    spec = importlib.util.spec_from_file_location("op_api_list_scan", _SCAN_SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


op_api_list_scan = _load_scan_module()


class OpApiListScanTests(unittest.TestCase):
    """Tests for exit codes, N/A zero-total handling, and flat output paths."""

    def setUp(self):
        """构造独立临时工作目录并在清理阶段自动移除。"""
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.repo_dir = self.root / "ops-nn"
        self.repo_dir.mkdir(parents=True, exist_ok=True)

    def test_main_returns_1_on_scan_error(self):
        """scan_data 含 error（缺失 op_api_list.md）时应打印错误并返回退出码 1。"""
        out_md = self.root / "out/report.md"
        out_json = self.root / "out/data.json"
        rc, out, _ = self._run_main(["--output", str(out_md), "--json", str(out_json)])

        self.assertEqual(rc, 1)
        self.assertIn("错误:", out)
        self.assertFalse(out_json.exists())
        self.assertFalse(out_md.exists())

    def test_main_returns_1_and_na_with_json_total_zero_on_empty_table(self):
        """零接口且传无父目录扁平输出路径时打印 N/A、返回 1 并在 JSON 保留 total: 0。"""
        self._write_op_api_list([])
        cwd = Path.cwd()
        try:
            os.chdir(self.root)
            rc, out, _ = self._run_main(
                ["--output", "flat_report.md", "--json", "flat_data.json"]
            )
        finally:
            os.chdir(cwd)

        self.assertEqual(rc, 1)
        self.assertIn(
            "通过率: N/A（未扫描到任何接口，请检查输入路径与 repo 类型）", out
        )
        self.assertNotIn("0.0%", out)
        self.assertTrue((self.root / "flat_report.md").exists())
        saved = json.loads((self.root / "flat_data.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["stats"]["total"], 0)
        self.assertIn("issues", saved)
        self.assertIn("missing_in_doc", saved)

    def test_main_returns_1_when_all_interfaces_skipped_experimental(self):
        """接口全被 experimental 跳过使 total 归零时同样打印 N/A 并返回 1。"""
        self._write_op_api_list(
            [
                "| [aclnnExp](../../experimental/add/docs/aclnnExp.md) "
                "| desc | 默认确定性实现 | 默认确定性实现 |"
            ]
        )
        out_md = self.root / "exp/report.md"
        out_json = self.root / "exp/data.json"
        rc, out, _ = self._run_main(["--output", str(out_md), "--json", str(out_json)])

        self.assertEqual(rc, 1)
        self.assertIn("通过率: N/A", out)
        saved = json.loads(out_json.read_text(encoding="utf-8"))
        self.assertEqual(saved["stats"]["total"], 0)
        self.assertEqual(len(saved["issues"]["experimental_skipped"]), 1)

    def test_main_returns_0_for_failed_non_empty_interfaces(self):
        """有接口但全部校验失败时仍打印 0.0% 与退出码 0，与零接口明确区分。"""
        self._write_op_api_list(
            ["| [aclnnFoo](missing/aclnnFoo.md) | desc | 默认确定性实现 | - |"]
        )
        out_md = self.root / "fail/report.md"
        out_json = self.root / "fail/data.json"
        rc, out, _ = self._run_main(["--output", str(out_md), "--json", str(out_json)])

        self.assertEqual(rc, 0)
        self.assertIn("通过率: 0.0%", out)
        saved = json.loads(out_json.read_text(encoding="utf-8"))
        self.assertEqual(saved["stats"]["total"], 1)
        self.assertEqual(saved["stats"]["failed"], 1)

    def test_main_returns_0_and_full_pass_rate_when_interfaces_pass(self):
        """有效接口全部通过校验时打印 100.0% 并返回退出码 0。"""
        self._write_passing_add_op()
        out_md = self.root / "ok/report.md"
        out_json = self.root / "ok/data.json"
        rc, out, _ = self._run_main(["--output", str(out_md), "--json", str(out_json)])

        self.assertEqual(rc, 0)
        self.assertIn("通过率: 100.0%", out)
        saved = json.loads(out_json.read_text(encoding="utf-8"))
        self.assertEqual(saved["stats"]["total"], 1)
        self.assertEqual(saved["stats"]["passed"], 1)

    def test_main_returns_1_on_invalid_repo_prefix(self):
        """传入非 ops- 前缀仓库名时输出错误并返回退出码 1。"""
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(
            sys, "argv", [str(_SCAN_SCRIPT_PATH), "--repo", "invalid-repo"]
        ):
            with (
                contextlib.redirect_stdout(stdout),
                contextlib.redirect_stderr(stderr),
            ):
                rc = op_api_list_scan.main()
        self.assertEqual(rc, 1)
        self.assertIn("错误:", stderr.getvalue())

    def test_script_entrypoint_consumes_main_exit_code(self):
        """验证 __main__ 入口将 main() 返回值作为进程退出码。"""
        out_md = self.root / "cli/report.md"
        out_json = self.root / "cli/data.json"
        rc_err, _, _ = self._run_main(
            ["--output", str(out_md), "--json", str(out_json)],
            run_as_script=True,
        )
        self.assertEqual(rc_err, 1)

        self._write_op_api_list([])
        rc_zero, out_zero, _ = self._run_main(
            ["--output", str(out_md), "--json", str(out_json)],
            run_as_script=True,
        )
        self.assertEqual(rc_zero, 1)
        self.assertIn("通过率: N/A", out_zero)

        self._write_passing_add_op()
        rc_ok, out_ok, _ = self._run_main(
            ["--output", str(out_md), "--json", str(out_json)],
            run_as_script=True,
        )
        self.assertEqual(rc_ok, 0)
        self.assertIn("通过率: 100.0%", out_ok)

    def _write_op_api_list(self, rows):
        """写入 docs/zh/op_api_list.md 表格样本。"""
        doc_path = self.repo_dir / "docs/zh/op_api_list.md"
        doc_path.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            "| 接口名 | 说明 | 确定性说明(A2/A3) | 确定性说明(A5) |",
            "| --- | --- | --- | --- |",
            *rows,
        ]
        doc_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def _write_passing_add_op(self):
        """在临时仓内创建完整通过校验的 aclnnAdd 算子文档与列表条目。"""
        cmake = self.repo_dir / "math/add/op_host/CMakeLists.txt"
        cmake.parent.mkdir(parents=True, exist_ok=True)
        cmake.write_text("ACLNNTYPE aclnn\n", encoding="utf-8")
        doc = self.repo_dir / "math/add/docs/aclnnAdd.md"
        doc.parent.mkdir(parents=True, exist_ok=True)
        doc.write_text("## 约束说明\n- aclnnAdd默认确定性实现\n", encoding="utf-8")
        self._write_op_api_list(
            [
                "| [aclnnAdd](../../math/add/docs/aclnnAdd.md) | desc | 默认确定性实现 | - |"
            ]
        )

    def _run_main(self, extra_args, run_as_script=False):
        """以模块函数或 __main__ 脚本方式调用入口并捕获返回码与标准输出。"""
        argv = [
            str(_SCAN_SCRIPT_PATH),
            "--repo",
            "ops-nn",
            "--repo-root",
            str(self.repo_dir),
            *extra_args,
        ]
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "argv", argv):
            with (
                contextlib.redirect_stdout(stdout),
                contextlib.redirect_stderr(stderr),
            ):
                if not run_as_script:
                    rc = op_api_list_scan.main()
                    return rc, stdout.getvalue(), stderr.getvalue()
                exit_codes = []
                with mock.patch.object(sys, "exit", side_effect=exit_codes.append):
                    runpy.run_path(str(_SCAN_SCRIPT_PATH), run_name="__main__")
                self.assertEqual(len(exit_codes), 1)
                return exit_codes[0], stdout.getvalue(), stderr.getvalue()


if __name__ == "__main__":
    unittest.main(verbosity=2)
