#!/usr/bin/env python3
# ----------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# ----------------------------------------------------------------------------
"""Unit tests for design_capacity.py and resolve_design_refs.py."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).absolute().parent.parent.parent / "tools"
CAPACITY = TOOLS / "design_capacity.py"
REFS = TOOLS / "resolve_design_refs.py"

sys.dont_write_bytecode = True
sys.path.insert(0, str(TOOLS.parent / "tests/helpers"))
from support import run_tests

sys.path.insert(0, str(TOOLS))
import design_capacity  # noqa: E402

INPUT = """\
limits: {ub: 1024}
selected: {T: 4, slots: 2}
buffers:
- {name: q_ub, space: ub, size: "B*T*2", slots: slots}
cases:
- {case_id: C1, B: 4}
- {case_id: C2, B: 8}
domain_extremes:
- {name: max_corner, B: 16}
transfers:
- {from: gm, to: l1, tensor: q, api: mem_copy}
"""

DESIGN = "rules: 【R1】 tile := T*2\napply R1 per spec#R8 and case:C1\n"
REQUIREMENTS = "# requirements\n- R8 tiling must be bounded\n"
SPEC = "op:\n  name: demo_op\n"


class Workspace:
    def __init__(self, root, input_text=INPUT, design=DESIGN):
        self.root = root
        (root / "design/doc").mkdir(parents=True)
        (root / "design/capacity").mkdir(parents=True)
        (root / "req-specs").mkdir(parents=True)
        (root / "test").mkdir(parents=True)
        (root / "req-specs/spec.yaml").write_text(SPEC, encoding="utf-8")
        (root / "req-specs/REQUIREMENTS.md").write_text(REQUIREMENTS, encoding="utf-8")
        (root / "design/doc/DESIGN.md").write_text(design, encoding="utf-8")
        (root / "design/capacity/input.yaml").write_text(input_text, encoding="utf-8")
        (root / "test/testcase.csv").write_text(
            "case_id,sheet,status\nC1,s1,active\nC2,s1,active\n", encoding="utf-8")

    def run(self, tool, *flags):
        return subprocess.run(
            [sys.executable, str(tool), "--work-dir", str(self.root), *flags],
            capture_output=True, text=True)


class CapacityTests(unittest.TestCase):
    def test_safe_eval_rejects_arbitrary_python(self):
        for bad in ("__import__('os')", "x.__class__", "[1][0]", "open('f')"):
            with self.assertRaises(ValueError, msg=bad):
                design_capacity.safe_eval(bad, {"x": 1})
        self.assertEqual(design_capacity.safe_eval("min(B*T, 8)+1", {"B": 4, "T": 4}), 9)
        self.assertTrue(design_capacity.safe_eval("T == 1 or B > 2", {"T": 1, "B": 0}))

    def test_safe_eval_preserves_variable_and_call_checks(self):
        self.assertEqual(design_capacity.safe_eval("max(B, 8) + min(T, 4)", {"B": 2, "T": 3}), 11)
        self.assertEqual(design_capacity.safe_eval("-B + +T", {"B": 2, "T": 3}), 1)
        for expression, variables in [
            ("missing", {}),
            ("B", {"B": "not numeric"}),
            ("min(B, other=2)", {"B": 1}),
        ]:
            with self.subTest(expression=expression), self.assertRaises(ValueError):
                design_capacity.safe_eval(expression, variables)

    def test_check_pass_writes_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp))
            result = ws.run(CAPACITY, "--check")
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            report = (ws.root / "design/capacity/report.txt").read_text(encoding="utf-8")
            self.assertIn("RESULT: PASS", report)

    def test_check_fails_on_extreme_overflow(self):
        overflow = INPUT.replace("domain_extremes:\n- {name: max_corner, B: 16}",
                                 "domain_extremes:\n- {name: max_corner, B: 200}")
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp), input_text=overflow)
            result = ws.run(CAPACITY, "--check")
            self.assertEqual(result.returncode, 1)
            self.assertIn("OVER", result.stdout)

    def test_check_requires_transfer_api(self):
        no_api = INPUT.replace("api: mem_copy", "note: no api")
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp), input_text=no_api)
            self.assertEqual(ws.run(CAPACITY, "--check").returncode, 1)

    def test_safe_eval_rejects_zero_division_syntax_and_booleans(self):
        for expr, variables in [
            ("10 / 0", {}),
            ("10 // 0", {}),
            ("10 % 0", {}),
            ("1 +", {}),
            ("B", {"B": True}),
            ("True", {}),
        ]:
            with self.subTest(expr=expr), self.assertRaises(ValueError):
                design_capacity.safe_eval(expr, variables)

    def test_check_cli_rejects_invalid_limits_and_expressions(self):
        bad_inputs = (
            INPUT.replace("limits: {ub: 1024}", "limits: {ub: true}"),
            INPUT.replace("limits: {ub: 1024}", "limits: [1024]"),
            INPUT.replace('size: "B*T*2"', 'size: "B / 0"'),
            INPUT.replace('size: "B*T*2"', 'size: "1 +"'),
        )
        for bad_input in bad_inputs:
            with tempfile.TemporaryDirectory() as tmp:
                ws = Workspace(Path(tmp), input_text=bad_input)
                result = ws.run(CAPACITY, "--check")
                self.assertEqual(result.returncode, 1)
                self.assertNotIn("Traceback", result.stderr)



class RefsTests(unittest.TestCase):
    def test_all_anchors_resolve(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp))
            result = ws.run(REFS)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_dangling_spec_anchor_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp), design=DESIGN + "see spec#R9\n")
            result = ws.run(REFS)
            self.assertEqual(result.returncode, 1)
            self.assertIn("spec#R9", result.stderr)

    def test_dangling_case_anchor_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp), design=DESIGN + "see case:C9\n")
            self.assertEqual(ws.run(REFS).returncode, 1)

    def test_duplicate_rule_definition_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp), design=DESIGN + "again 【R1】 redefine\n")
            result = ws.run(REFS)
            self.assertEqual(result.returncode, 1)
            self.assertIn("R1", result.stderr)

    def test_raw_position_and_hash_references_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp), design="see spec.yaml:58\n" + "a" * 40)
            result = ws.run(REFS)
            self.assertEqual(result.returncode, 1)
            self.assertIn("spec.yaml:58", result.stderr)

    def test_malformed_spec_or_case_csv_fails_without_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp))
            (ws.root / "req-specs/spec.yaml").write_text("other: 1\n", encoding="utf-8")
            result = ws.run(REFS)
            self.assertEqual(result.returncode, 1)
            self.assertNotIn("Traceback", result.stderr)
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp))
            (ws.root / "test/testcase.csv").write_text("id,sheet\nC1,s1\n", encoding="utf-8")
            result = ws.run(REFS)
            self.assertEqual(result.returncode, 1)
            self.assertIn("case_id", result.stderr)
            self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    run_tests()
