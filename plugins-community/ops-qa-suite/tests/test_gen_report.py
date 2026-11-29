# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------
"""Unit tests for scan-ut-analysis gen_report.py."""

import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

_PLUGIN_ROOT = Path(__file__).resolve().parents[1]
_GEN_REPORT_PATH = (
    _PLUGIN_ROOT / ".opencode/skills/scan-ut-analysis/scripts/gen_report.py"
)


def _load_gen_report():
    spec = importlib.util.spec_from_file_location("gen_report", _GEN_REPORT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gen_report = _load_gen_report()


def _make_stats(kernel=(0, 0), api=(0, 0), infershape=(0, 0), tiling=(0, 0)):
    return {
        "infershape": {"has_source": infershape[0], "missing": infershape[1]},
        "tiling": {"has_source": tiling[0], "missing": tiling[1]},
        "kernel": {"has_source": kernel[0], "missing": kernel[1]},
        "api": {"has_source": api[0], "missing": api[1]},
    }


def _make_op(name, category, missing):
    return {
        "name": name,
        "category": category,
        "path": f"{category}/{name}",
        "missing": missing,
    }


class GenReportTests(unittest.TestCase):
    """Tests for generate_report summary totals and output formatting."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)

    def test_generate_report_includes_total_missing_when_positive(self):
        stats = _make_stats(kernel=(5, 3), api=(4, 2), infershape=(3, 1), tiling=(2, 1))
        results = [
            _make_op("add", "math", ["kernel", "api"]),
            _make_op("sub", "math", ["infershape"]),
        ]
        content = self._run_generate(
            stats, {"math": stats}, results, repo_type="ops-math"
        )

        self.assertIn(
            "共缺失 7 个 UT，根据缺失数量和重要性，建议按以下优先级补充 UT：",
            content,
        )
        self.assertIn("1. **kernel UT（缺失 3 个）**", content)
        self.assertIn("2. **api UT（缺失 2 个）**", content)
        self.assertIn("3. **infershape UT（缺失 1 个）**", content)
        self.assertIn("4. **tiling UT（缺失 1 个）**", content)
        self.assertIn("| kernel | 5 | 3 | 60.0% |", content)
        self.assertIn("**共 2 个算子有 UT 缺失**", content)

    def test_generate_report_handles_zero_total_missing(self):
        stats = _make_stats(kernel=(3, 0), api=(2, 0), infershape=(1, 0), tiling=(1, 0))
        results = [_make_op("abs", "math", [])]
        content = self._run_generate(
            stats, {"math": stats}, results, repo_type="ops-math"
        )

        self.assertIn("共缺失 0 个 UT，当前无需补充 UT。", content)
        self.assertNotIn("建议按以下优先级补充 UT", content)
        self.assertNotIn("**kernel UT", content)
        self.assertNotIn("**api UT", content)
        self.assertIn("**共 0 个算子有 UT 缺失**", content)

    def test_generate_report_partial_missing_and_flat_output_path(self):
        stats = _make_stats(kernel=(4, 2), api=(0, 0), infershape=(2, 0), tiling=(2, 1))
        cat_stats = {
            "experimental/math": _make_stats(kernel=(2, 1), tiling=(1, 1)),
            "math": _make_stats(
                kernel=(2, 1), api=(0, 0), infershape=(2, 0), tiling=(1, 0)
            ),
        }
        results = [
            _make_op("exp_op", "experimental/math", ["kernel"]),
            _make_op("base_op", "math", ["kernel", "tiling"]),
        ]
        input_path = self._write_payload(stats, cat_stats, results, repo_type="ops-nn")

        cwd = Path.cwd()
        try:
            os.chdir(self.root)
            gen_report.generate_report(str(input_path), "flat_report.md")
        finally:
            os.chdir(cwd)

        content = (self.root / "flat_report.md").read_text(encoding="utf-8")
        self.assertIn(
            "共缺失 3 个 UT，根据缺失数量和重要性，建议按以下优先级补充 UT：", content
        )
        self.assertIn("1. **kernel UT（缺失 2 个）**", content)
        self.assertIn("4. **tiling UT（缺失 1 个）**", content)
        self.assertNotIn("**api UT", content)
        self.assertNotIn("**infershape UT", content)
        self.assertLess(
            content.index("| math | kernel |"),
            content.index("| experimental/math | kernel |"),
        )

    def _write_payload(self, stats, category_stats, results, repo_type="ops-math"):
        payload = {
            "stats": stats,
            "category_stats": category_stats,
            "results": results,
            "repo_type": repo_type,
        }
        input_path = self.root / "scan_data.json"
        input_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return input_path

    def _run_generate(self, stats, category_stats, results, repo_type="ops-math"):
        input_path = self._write_payload(
            stats, category_stats, results, repo_type=repo_type
        )
        output_path = self.root / "out" / "report.md"
        gen_report.generate_report(str(input_path), str(output_path))
        return output_path.read_text(encoding="utf-8")


if __name__ == "__main__":
    unittest.main(verbosity=2)
