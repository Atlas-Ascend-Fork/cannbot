# ----------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# ----------------------------------------------------------------------------
import copy
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).absolute().parents[1] / "helpers"))
from support import SCRIPTS, run_tests

sys.path.insert(0, str(SCRIPTS))

SCRIPT = SCRIPTS / "assemble_cannbotdsl_design.py"
spec = importlib.util.spec_from_file_location("assemble_cannbotdsl_design", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

contract_spec = importlib.util.spec_from_file_location(
    "validate_unit_contracts", SCRIPTS / "validate_unit_contracts.py"
)
contracts = importlib.util.module_from_spec(contract_spec)
contract_spec.loader.exec_module(contracts)


def default_domain_constraints():
    return [
        {
            "input": "x",
            "metric": "dimension",
            "axis": -1,
            "relation": "multiple_of",
            "value": 16,
        }
    ]


def unit_fixture(uid, deps=(), files=()):
    return {
        "unit_id": uid,
        "kind": "feature_increment",
        "depends_on": list(deps),
        "scope": {
            "source_files": list(files),
            "domain_constraints": default_domain_constraints(),
        },
        "verification_obligations": [{"id": f"VO-{uid}", "kind": "numerical"}],
    }


class UnitContractTests(unittest.TestCase):
    def test_transitive_capability_and_evidence_references(self):
        native = {
            "U01": unit_fixture("U01"),
            "U02": unit_fixture("U02", ["U01"]),
            "U03": unit_fixture("U03", ["U02"]),
        }
        native["U01"]["provides"] = ["base"]
        native["U03"].update(
            requires=["base"],
            dependency_reasons={"U02": "increment"},
            design_constraints=[
                {
                    "source": "DESIGN",
                    "commitment": "base contract",
                    "obligation_ids": ["VO-U01"],
                }
            ],
        )
        self.assertEqual(contracts.validate_units(native), ["U01", "U02", "U03"])
        native["U03"]["requires"] = ["unprovided"]
        with self.assertRaisesRegex(ValueError, "without dependency provider"):
            contracts.validate_units(native)

    def test_unknown_dependencies_and_cycles_rejected(self):
        for native in (
            {"U01": unit_fixture("U01", ["U02"])},
            {"U01": unit_fixture("U01", ["U02"]), "U02": unit_fixture("U02", ["U01"])},
        ):
            with (
                self.subTest(native=native),
                self.assertRaisesRegex(ValueError, "unknown|cycle"),
            ):
                contracts.validate_units(native)

    def test_unbound_design_rejected_and_review_contract_accepted(self):
        unit = unit_fixture("U01")
        unit["design_constraints"] = [
            {"source": "DESIGN", "commitment": "execution domain"}
        ]
        with self.assertRaisesRegex(ValueError, "requires executable obligations"):
            contracts.validate_units({"U01": unit})
        unit["design_constraints"][0]["review_evidence"] = [
            {
                "artifact": "compiled kernel",
                "check": "execution domain",
                "pass_criteria": "declared domain used",
                "reject_examples": ["equivalent single-core route"],
            }
        ]
        self.assertEqual(contracts.validate_units({"U01": unit}), ["U01"])

    def test_independent_unit_cannot_supply_evidence_reference(self):
        native = {uid: unit_fixture(uid) for uid in ("U01", "U02")}
        native["U02"]["design_constraints"] = [
            {"source": "DESIGN", "commitment": "contract", "obligation_ids": ["VO-U01"]}
        ]
        with self.assertRaisesRegex(
            ValueError, "invalid design_constraints obligation references"
        ):
            contracts.validate_units(native)

    def test_feasibility_checks_need_actionable_evidence(self):
        unit = unit_fixture("U01")
        check = {
            "design_source": "DESIGN",
            "question": "combined data path",
            "before_step": "first compute",
            "on_failure": "return to DESIGN",
        }
        unit["implementation"] = {"feasibility_checks": [check]}
        with self.assertRaisesRegex(ValueError, "requires executable obligations"):
            contracts.validate_units({"U01": unit})
        check["obligation_ids"] = ["VO-U01"]
        self.assertEqual(contracts.validate_units({"U01": unit}), ["U01"])
        check.pop("before_step")
        with self.assertRaisesRegex(ValueError, "actionable contract fields"):
            contracts.validate_units({"U01": unit})

    def test_unit_kind_requires_matching_obligation(self):
        unit = unit_fixture("U01")
        unit["kind"] = "minimal_operator"
        unit["verification_obligations"][0]["kind"] = "semantic"
        with self.assertRaisesRegex(ValueError, "lacks numerical"):
            contracts.validate_units({"U01": unit})

    def test_pipeline_uses_review_evidence_and_executable_behavior(self):
        unit = unit_fixture("U01")
        unit["kind"] = "pipeline_framework"
        with self.assertRaisesRegex(ValueError, "requires structural review_evidence"):
            contracts.validate_units({"U01": unit})
        unit["design_constraints"] = [
            {
                "source": "Kernel.md#pipeline",
                "commitment": "producer/consumer ordering",
                "review_evidence": [
                    {
                        "artifact": "compiled kernel and device timeline",
                        "check": "actual producer/consumer dependency",
                        "pass_criteria": "matches declared synchronization",
                        "reject_examples": ["serial single-core execution"],
                    }
                ],
            }
        ]
        self.assertEqual(contracts.validate_units({"U01": unit}), ["U01"])
        without_behavior = copy.deepcopy(unit)
        without_behavior["verification_obligations"] = []
        with self.assertRaisesRegex(
            ValueError, "verification_obligations must be a nonempty list"
        ):
            contracts.validate_units({"U01": without_behavior})
        unit["design_constraints"][0]["review_evidence"][0].pop("check")
        with self.assertRaisesRegex(ValueError, "artifact/check/pass_criteria"):
            contracts.validate_units({"U01": unit})

    def test_structural_obligation_requires_explicit_migration(self):
        unit = unit_fixture("U01")
        unit["verification_obligations"][0]["kind"] = "structural"
        with self.assertRaisesRegex(ValueError, "U01/VO-U01.*migrate.*review_evidence"):
            contracts.validate_units({"U01": unit})

    def test_malformed_declarations_report_contract_errors(self):
        original = unit_fixture("U01")
        for key, invalid in (
            ("depends_on", "U02"),
            ("requires", [[], "bad"]),
            ("verification_obligations", ["bad"]),
            ("verification_obligations", [{"id": [], "kind": "numerical"}]),
            ("verification_obligations", [{"id": "VO", "kind": []}]),
        ):
            unit = copy.deepcopy(original)
            unit[key] = invalid
            with self.subTest(key=key, invalid=invalid), self.assertRaises(ValueError):
                contracts.validate_units({"U01": unit})

    def test_duplicate_yaml_keys_cannot_hide_a_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "U01.yaml").write_text(
                "unit:\n  unit_id: U01\n  requires: [missing]\n  requires: []\n"
            )
            with self.assertRaisesRegex(ValueError, "duplicate YAML key"):
                contracts.load_units(tmp)


class DesignAssemblyTests(unittest.TestCase):
    def test_assembles_linked_topics_and_branches(self):
        with tempfile.TemporaryDirectory() as tmp:
            design = Path(tmp)
            (design / "INDEX.md").write_text(
                "# Index\n[Overview](Overview.md)\n[B0](branches/DESIGN-BRANCH-B0.md)\n",
                encoding="utf-8",
            )
            (design / "Overview.md").write_text("# Overview\nMath\n", encoding="utf-8")
            (design / "branches").mkdir()
            (design / "branches/DESIGN-BRANCH-B0.md").write_text(
                "# B0\nPath\n", encoding="utf-8"
            )
            result = module.assemble(design)
            self.assertIn("design source: Overview.md", result)
            self.assertIn("design source: branches/DESIGN-BRANCH-B0.md", result)
            self.assertLess(result.index("Math"), result.index("Path"))
            self.assertNotIn("design source: INDEX.md", result)
            self.assertIn("## Overview", result)

    def test_index_sections_order_and_code_are_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            design = Path(tmp)
            (design / "INDEX.md").write_text(
                "# Operator\nNavigation only\n## Layout\n```text\n"
                "[example](unused.md)\n```\n## Execution\n"
                "[B1](branches/DESIGN-BRANCH-B1.md)\n"
                "[Overview](Overview.md)\n"
                "## Appendix\n[B0](branches/DESIGN-BRANCH-B0.md)\n",
                encoding="utf-8",
            )
            code = "```python\n# Keep this comment\n```\n~~~text\n## Keep this too\n~~~"
            (design / "Overview.md").write_text(
                "# Overview\n## Detail\n" + code, encoding="utf-8"
            )
            (design / "branches").mkdir()
            for name in ("B0", "B1"):
                (design / f"branches/DESIGN-BRANCH-{name}.md").write_text(
                    f"# {name}\n", encoding="utf-8"
                )
            result = module.assemble(design)
            self.assertNotIn("Navigation only", result)
            self.assertNotIn("## Layout", result)
            self.assertNotIn("design source: INDEX.md", result)
            self.assertIn("### Overview\n#### Detail", result)
            self.assertIn(code, result)
            headings = [
                line
                for line, in_code in module.markdown_lines(result)
                if not in_code and line.startswith("#")
            ]
            self.assertEqual(
                headings,
                [
                    "# Operator",
                    "## Execution",
                    "### B1",
                    "### Overview",
                    "#### Detail",
                    "## Appendix",
                    "### B0",
                ],
            )

    def test_reference_documents_are_not_assembled(self):
        with tempfile.TemporaryDirectory() as tmp:
            design = Path(tmp)
            (design / "branches").mkdir()
            (design / "INDEX.md").write_text(
                "# add 设计索引\n## 1. 设计\n[Overview](Overview.md)\n"
                "[P0](branches/DESIGN-BRANCH-P0.md)\n## 参考资料\n"
                "[说明](Notes.md)\n[环境](../../environment/notes.md)\n",
                encoding="utf-8",
            )
            for name in ("Overview.md", "branches/DESIGN-BRANCH-P0.md"):
                (design / name).write_text("# Topic\nbody", encoding="utf-8")
            (design / "REQUIREMENTS.md").write_text(
                "requirements sentinel", encoding="utf-8"
            )
            (design / "Notes.md").write_text("reference sentinel", encoding="utf-8")
            result = module.assemble(design)
            self.assertTrue(result.startswith("# add 设计\n"))
            self.assertNotIn("sentinel", result)
            self.assertNotIn("## 参考资料", result)
            self.assertNotIn("design source: INDEX.md", result)

    def test_unlisted_branch_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            design = Path(tmp)
            (design / "INDEX.md").write_text(
                "[Overview](Overview.md)\n", encoding="utf-8"
            )
            (design / "Overview.md").write_text("# Overview\n", encoding="utf-8")
            (design / "branches").mkdir()
            (design / "branches/DESIGN-BRANCH-B0.md").write_text(
                "# B0\n", encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "branch links do not match"):
                module.assemble(design)

    def test_missing_linked_topic_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            design = Path(tmp)
            (design / "INDEX.md").write_text(
                "[Overview](Overview.md)\n[B0](branches/DESIGN-BRANCH-B0.md)\n",
                encoding="utf-8",
            )
            (design / "branches").mkdir()
            (design / "branches/DESIGN-BRANCH-B0.md").write_text(
                "# B0\n", encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "missing .*Overview.md"):
                module.assemble(design)


if __name__ == "__main__":
    run_tests()
