# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Unit and CLI tests for validate_workflow.py and init_status.py --check."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from test_approval import INIT_STATUS, SCRIPTS, run_script
from test_nested_subgraphs import subgraph
from test_orchestrator import _node, _workflow_yaml

import validate_workflow as vw

VALIDATOR = SCRIPTS / "validate_workflow.py"


def _wf(nodes, **extra):
    return {"workflow": "wf", "max_parallel": 2, "nodes": nodes, **extra}


def _codes(rep):
    return {d["code"] for d in rep["errors"]}, {d["code"] for d in rep["warnings"]}


class ValidateWorkflowTest(unittest.TestCase):
    def test_collects_field_errors_and_warnings(self):
        bad = _node("a", max_retries=False, procedure=[""], require_approval=[])
        bad.update(on_exhaust="invalid", extra=1)
        nodes = [bad, _node("a"), _node("bad/id", rollback_to="a")]
        cfg = _wf(nodes, max_parallel=True, max_rollbacks=-1, system_prompt=123)
        rep = vw.validate_workflow_dict({True: "extra", **cfg})
        errors = {d["path"]: d["code"] for d in rep["errors"]}
        self.assertFalse(rep["valid"])
        self.assertEqual(errors["True"], "E_SCHEMA")
        self.assertEqual(errors["system_prompt"], "E_FIELD_TYPE")
        self.assertEqual(errors["nodes[0].extra"], "E_SCHEMA")
        self.assertEqual(errors["nodes[0].require_approval"], "E_FIELD_TYPE")
        self.assertEqual(errors["nodes[0].procedure"], "E_LIST_FIELD")
        self.assertEqual(errors["nodes[0].on_exhaust"], "E_ON_EXHAUST")
        self.assertEqual(errors["nodes[1].id"], "E_DUPLICATE_ID")
        self.assertEqual(errors["nodes[2].id"], "E_NODE_ID")
        for path in ("max_parallel", "max_rollbacks", "nodes[0].max_retries"):
            self.assertEqual(errors[path], "E_INT_RANGE")
        self.assertEqual(_codes(rep)[1], {"W_UNUSED_ROLLBACK_TO", "W_ISOLATED_NODE"})
        for d in rep["errors"] + rep["warnings"]:
            self.assertTrue(d["path"] and d["message"] and d["hint"])

    def test_rollback_targets_and_zero_budget_warning(self):
        a = _node("a", procedure=["s"], require_approval=True)
        sg = subgraph("sg", "sg.yaml", ["a"])
        rb = _node("b", depends_on=["sg"], on_exhaust="rollback", rollback_to="a")
        cfg = _wf([a, sg, rb], max_rollbacks=0)
        rep = vw.validate_workflow_dict(cfg)
        self.assertEqual(_codes(rep), (set(), {"W_ROLLBACK_BUDGET_ZERO"}))
        self.assertEqual(rep["summary"]["subgraphs_skipped"], 1)
        self.assertIn("subgraphs_skipped=1", vw.format_report(rep))
        cfg["nodes"].append(_node("sib", depends_on=["a"]))
        for target in ("b", "nope", "sg", "sib"):
            rb["rollback_to"] = target
            (err,) = vw.validate_workflow_dict(cfg)["errors"]
            self.assertEqual(err["code"], "E_ROLLBACK_TARGET")
            self.assertEqual(err["path"], "nodes[2].rollback_to")

    def test_iterative_deep_chain_and_cycles(self):
        n = 1500
        chain = [_node(str(i), depends_on=[str(i - 1)] if i else []) for i in range(n)]
        rep = vw.validate_workflow_dict(_wf(chain))
        s = rep["summary"]
        self.assertTrue(rep["valid"], rep["errors"])
        self.assertEqual(
            (s["nodes"], s["edges"], s["critical_path_depth"]), (n, n - 1, n)
        )
        self.assertEqual((s["entry_nodes"], s["exit_nodes"]), (["0"], [str(n - 1)]))
        chain[0]["depends_on"] = [str(n - 1)]
        rep = vw.validate_workflow_dict(_wf(chain))
        self.assertEqual(_codes(rep)[0], {"E_CYCLE"})
        self.assertIsNone(rep["summary"]["critical_path_depth"])

    def test_cycles_exclude_bystanders_and_self_loops(self):
        deps = {"a": "b", "b": "a", "x": "y", "y": "x", "self": "self", "miss": "nope"}
        nodes = [_node("down", depends_on=["b", "b"])]
        nodes += [_node(n, depends_on=[d]) for n, d in deps.items()]
        rep = vw.validate_workflow_dict(_wf(nodes))
        cycles = [d["message"] for d in rep["errors"] if d["code"] == "E_CYCLE"]
        self.assertEqual(len(cycles), 2)
        self.assertFalse(any("down" in m for m in cycles))
        self.assertEqual(_codes(rep)[0], {"E_SELF_DEP", "E_MISSING_DEP", "E_CYCLE"})
        self.assertEqual(_codes(rep)[1], {"W_DUPLICATE_DEP"})
        self.assertEqual(rep["summary"]["isolated_nodes"], [])
        for key in ("entry_nodes", "exit_nodes"):
            self.assertNotIn("self", rep["summary"][key])
        with patch.object(vw, "MAX_CYCLES", 1):
            errors = vw.validate_workflow_dict(_wf(nodes))["errors"]
            (cycle,) = [d for d in errors if d["code"] == "E_CYCLE"]
            self.assertIn("截断", cycle["message"])

    def test_file_and_parse_errors(self):
        with tempfile.TemporaryDirectory() as wd:
            path = Path(wd) / "bad.yaml"
            self.assertEqual(_codes(vw.validate_workflow_file(path))[0], {"E_FILE"})
            for value in ("[", "2026-02-30", "9" * 5000, "[" * 1500 + "]" * 1500):
                path.write_text("workflow: " + value, encoding="utf-8")
                rep = vw.validate_workflow_file(path)
                self.assertEqual(_codes(rep)[0], {"E_YAML_PARSE"})
            rep = vw.validate_workflow_dict(_wf([subgraph("sg", "a\0b")]), wd)
            self.assertEqual(_codes(rep), ({"E_FIELD_TYPE"}, set()))
            self.assertEqual(rep["errors"][0]["path"], "nodes[0].file")

    def test_subgraphs_nested_reuse_cycle_and_missing(self):
        with tempfile.TemporaryDirectory() as wd:
            outer, inner = Path(wd) / "out.yaml", Path(wd) / "in.yaml"
            refs = [subgraph(i, inner.name) for i in ("i1", "i2")]
            outer.write_text(yaml.safe_dump({"nodes": refs}))
            cfg = _wf([_node("g"), subgraph("o", outer.name, ["g"])])
            self.assertEqual(_codes(vw.validate_workflow_dict(cfg, wd)), (set(), set()))
            p = run_script(VALIDATOR, "--yaml", outer, "--subgraph", "--work-dir", wd)
            self.assertEqual(p.returncode, 0, p.stdout)
            self.assertIn("W_SUBGRAPH_FILE_MISSING", p.stdout)
            leaf = _node("leaf", require_approval=["check"])
            inner.write_text(yaml.safe_dump({"nodes": [leaf]}))
            rep = vw.validate_workflow_dict(cfg, wd)
            self.assertEqual(_codes(rep), (set(), set()))
            self.assertEqual(rep["summary"]["subgraphs_checked"], 3)
            inner.write_text(yaml.safe_dump({"nodes": [subgraph("loop", outer.name)]}))
            rep = vw.validate_workflow_dict(cfg, wd)
            self.assertEqual(_codes(rep)[0], {"E_SUBGRAPH_CYCLE"})

    def test_cli_and_init_status_check_readonly_and_compat(self):
        tpl = SCRIPTS.parent / "templates/basic_workflow.yaml"
        p = run_script(VALIDATOR, "--yaml", tpl, "--strict")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        with tempfile.TemporaryDirectory() as wd:
            wf = Path(wd) / "wf.yaml"
            wf.write_text(_workflow_yaml([_node("a"), _node("b")]))
            args = ("--yaml", wf, "--work-dir", wd)
            p = run_script(INIT_STATUS, *args, "--check", "--json")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertTrue(json.loads(p.stdout)["passed"])
            self.assertFalse((Path(wd) / ".workflow").exists())
            p = run_script(INIT_STATUS, *args, "--check", "--strict", "--json")
            rep = json.loads(p.stdout)
            self.assertEqual(
                (p.returncode, rep["valid"], rep["passed"]), (1, True, False)
            )
            self.assertEqual(len(rep["warnings"]), 2)
            p = run_script(VALIDATOR, *args, "--strict")
            self.assertEqual(p.returncode, 1)
            self.assertIn("FAIL", p.stdout)
            for flag in ("--json", "--strict"):
                p = run_script(INIT_STATUS, *args, "--prompt", "go", flag)
                self.assertEqual(p.returncode, 2)
            for flag, value in (("--work-dir", wd), ("--prompt", "go")):
                p = run_script(INIT_STATUS, "--yaml", wf, flag, value)
                self.assertEqual(p.returncode, 2)


if __name__ == "__main__":
    unittest.main()
