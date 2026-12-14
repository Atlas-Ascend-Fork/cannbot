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

"""Unit tests for op-dashboard algo_flow contract validation (#107)."""

import sys
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import validate_contract  # noqa: E402


def _make_flow(shape_vars, in_tmpl="[{N}]", out_tmpl="[{N}]"):
    return {
        "op_name": "AddCustom",
        "shape_vars": shape_vars,
        "units": [
            {
                "id": "vector",
                "label": "Vector Core",
                "bg": "#f5f0ff",
                "accent": "#8250df",
                "nodes": [
                    {
                        "api": "Add",
                        "formula": "z = x + y",
                        "in_tmpl": in_tmpl,
                        "out_tmpl": out_tmpl,
                    }
                ],
            }
        ],
    }


class TestValidateContract(unittest.TestCase):
    def test_empty_shape_vars_reports_empty_and_undeclared_templates(self):
        errors = validate_contract.validate(_make_flow([]))
        joined = "\n".join(errors)
        self.assertIn("`shape_vars` 必须是非空字符串数组", joined)
        self.assertIn("`in_tmpl`", joined)
        self.assertIn("`out_tmpl`", joined)
        self.assertIn("['N']", joined)

    def test_mixed_shape_vars_keeps_valid_names_without_cascading_error(self):
        errors = validate_contract.validate(_make_flow(["N", 3]))
        self.assertEqual(len(errors), 1)
        self.assertIn("非字符串项: 3", errors[0])

    def test_invalid_shape_var_names_are_rejected(self):
        errors = validate_contract.validate(_make_flow(["", "N-1"], in_tmpl="[1]", out_tmpl="[1]"))
        self.assertEqual(len(errors), 2)
        self.assertTrue(all("非法变量名" in err for err in errors))

    def test_valid_shape_vars_pass(self):
        errors = validate_contract.validate(_make_flow(["N", "C"]))
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
