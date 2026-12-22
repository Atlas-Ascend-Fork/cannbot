# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Unit tests for read-only workflow diagnostics and ledger auditing."""

import json
import os
from pathlib import Path
import sys
import unittest

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_approval import SCRIPTS, make_workdir, run_script, write_approval
from test_nested_subgraphs import subgraph
from test_orchestrator import _node, _workflow_yaml, read_status
import diagnose as diag
import orchestrator as orch

CLI = SCRIPTS / "diagnose.py"


def _snapshot(root):
    files = (p for p in root.rglob("*") if p.is_file())
    return {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in files}


def _t(st, r=0, **kw):
    return {"status": st, "retries": r, **kw}


def _codes(rep):
    return {a["code"] for a in rep["anomalies"]}


class DiagnoseTest(unittest.TestCase):
    def test_lock_orphan_and_read_only(self):
        nodes = [_node("a"), _node("b", depends_on=["a"])]
        wd = make_workdir(self, nodes, {"a": _t("verifying"), "b": _t("pending")})
        with orch.acquire_lock(wd):
            rep = diag.diagnose(wd)
            self.assertEqual(rep["health"], "running")
            self.assertEqual(rep["lock"]["state"], "active")
            self.assertEqual(rep["lock"]["pid"], os.getpid())
        wf = Path(wd) / ".workflow"
        (wf / "orchestrator.lock").write_text("9" * 50)
        before = _snapshot(wf)
        proc = run_script(CLI, "--work-dir", wd, "--json")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        rep = json.loads(proc.stdout)
        self.assertEqual(rep["lock"]["state"], "stale")
        self.assertEqual([r["kind"] for r in rep["root_causes"]], ["orphan_transient"])
        self.assertEqual(rep["blocked_tasks"][0]["chain"], ["a", "b"])
        self.assertTrue(any("orchestrator.py" in r for r in rep["recommendations"]))
        self.assertEqual(_snapshot(wf), before)

    def test_subgraph_failure_propagation(self):
        nodes = [subgraph("outer", "o.yml"), _node("after", depends_on=["outer"])]
        tasks = {"outer/a": _t("fail", 2), "outer/b": _t("pending")}
        wd = make_workdir(self, nodes, dict(tasks, after=_t("pending")))
        a = _node("a", max_retries=1, on_exhaust="continue")
        outer = [a, _node("b", depends_on=["a"])]
        (Path(wd) / "o.yml").write_text(yaml.safe_dump({"nodes": outer}))
        rep = diag.diagnose(wd)
        (rc,) = rep["root_causes"]
        self.assertEqual(rc["kind"], "exhausted_continue")
        self.assertEqual(rc["downstream_count"], 2)
        by_id = {b["task_id"]: b for b in rep["blocked_tasks"]}
        self.assertEqual(set(by_id), {"outer/b", "after"})
        self.assertTrue(all(b["skipped"] for b in by_id.values()))
        self.assertEqual(by_id["after"]["chain"], "outer/a outer/b outer after".split())

    def test_session_and_event_evidence(self):
        wd = make_workdir(self, [subgraph("sg", "s.yml")], {"sg/t": _t("fail", 1)})
        (Path(wd) / "s.yml").write_text(yaml.safe_dump({"nodes": [_node("t")]}))
        wf = Path(wd) / ".workflow"
        sessions = wf / "sessions/sg"
        sessions.mkdir(parents=True)
        (sessions / "t.execute.20261211T100000.jsonl").write_text('{"ok":true}\n')
        (sessions / "t.verify.20261211T100500.jsonl").write_bytes(
            b'{"truncated":\n\xff\nexit=137\nOOMKilled\nexit=0\n'
        )
        (wf / "log.jsonl").write_text(
            '{"event":"crash","task_id":"sg/t"}\n'
            '{"event":"update","task_id":"sg/t","to":"fail","reply":"crash"}\n'
            '{"event":"verdict","task_id":"sg/t","verdict":"fail","reason":"a\u2028b"}\n'
            "{broken-json\n"
        )
        (wf / "events.jsonl").write_text("{broken\n")
        rep = diag.diagnose(wd)
        (rc,) = rep["root_causes"]
        self.assertEqual((rc["crash_count"], rc["verdict_reason"]), (1, "a\u2028b"))
        self.assertEqual(rc["session"]["malformed_lines"], 2)
        self.assertIn("OOMKilled", rc["session"]["error_tail"])
        self.assertEqual(rep["summary"]["corrupt_log_lines"], 2)
        self.assertIn("exit=137", diag.format_report(rep))
        (sessions / "t.verify.20261211T110000.jsonl").mkdir()
        self.assertIn("unreadable_session", _codes(diag.diagnose(wd)))

    def test_approvals_and_strict_mode(self):
        nodes = [_node(t, require_approval=True) for t in "ab"]
        tasks = {t: _t("awaiting_approval") for t in "ab"}
        nodes.append(_node("c", depends_on=["a", "b"]))
        wd = make_workdir(self, nodes, dict(tasks, c=_t("pending")))
        write_approval(wd, "a", {"decision": "redo", "comment": " "})
        warn = run_script(CLI, "--work-dir", wd)
        strict = run_script(CLI, "--work-dir", wd, "--strict")
        self.assertEqual((warn.returncode, strict.returncode), (0, 1))
        ap = write_approval(wd, "b", raw="{corrupt").parent
        for name in ("a", "sg%2Fsub"):
            (ap / f"{name}.json.bad").write_text("{bad")
        before = _snapshot(ap)
        rep = diag.diagnose(wd)
        self.assertEqual(_snapshot(ap), before)
        self.assertEqual(rep["summary"]["approvals"]["queued"], [])
        self.assertEqual(rep["blocked_tasks"][0]["root_causes"], ["a", "b"])
        by_tid = {(a["code"], a["task_id"]): a["severity"] for a in rep["anomalies"]}
        self.assertEqual(by_tid["bad_approval_file", "a"], "error")
        self.assertEqual(by_tid["bad_approval_file", "sg/sub"], "warning")
        self.assertEqual(by_tid["corrupt_approval_file", "b"], "error")

    def test_yaml_drift_and_missing_status(self):
        nodes = [_node("a"), _node("b", depends_on=["a"]), _node("gone"), _node("x")]
        tasks = dict(a=_t("pass", pass_seq=2), b=_t("pass", pass_seq=1))
        wd = make_workdir(self, nodes, dict(tasks, gone=_t("bogus"), x=_t("fail")))
        self.assertIn("yaml_drift_dependency_violation", _codes(diag.diagnose(wd)))
        alt = Path(wd) / "alt.yaml"
        changed = [_node("a"), _node("b"), _node("added"), subgraph("x", "x.yml")]
        alt.write_text(_workflow_yaml(changed))
        proc = run_script(CLI, "--work-dir", wd, "--yaml", alt, "--json")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        expected = {
            "invalid_task_status",
            "workflow_path_mismatch",
            "yaml_drift_dependency_change",
            "yaml_drift_missing_task",
            "yaml_drift_unknown_task",
            "yaml_drift_task_type",
        }
        self.assertFalse(expected - _codes(json.loads(proc.stdout)))
        self.assertIn("missing_status", _codes(diag.diagnose(Path(wd) / "empty")))

    def test_failed_advice_and_invalid_ledger(self):
        wd = make_workdir(self, [_node("a")], {"a": _t("pending")})
        path = Path(wd) / ".workflow/status.json"
        status = read_status(wd)
        status["advice_pending"] = {"task_id": "advice-b.to.a.1", "error": "agent 崩溃"}
        path.write_text(json.dumps(status))
        rep = diag.diagnose(wd)
        self.assertEqual(rep["health"], "unhealthy")
        self.assertIn("agent 崩溃", diag.format_report(rep))
        status.update(rollbacks_used=True, subgraph_members=["a"])
        status["tasks"]["a"] = _t("fail", "n/a")
        path.write_text(json.dumps(status))
        fields = ("rollbacks_used", "subgraph_members", "retries")
        self.assertFalse({"invalid_" + f for f in fields} - _codes(diag.diagnose(wd)))

    def test_subgraph_readiness(self):
        nodes = [_node("gen"), subgraph("outer", "o.yml", ["gen"])]
        wd = make_workdir(self, nodes, {"gen": _t("pending")})
        path = Path(wd) / "o.yml"
        path.write_text(yaml.safe_dump({"nodes": [subgraph("inner", "i.yml")]}))
        self.assertEqual(diag.diagnose(wd)["health"], "healthy")
        path.write_bytes(b"\xff")
        self.assertEqual(diag.diagnose(wd)["health"], "healthy")
        ready = make_workdir(self, nodes, {"gen": _t("pass")})
        (Path(ready) / "o.yml").write_bytes(b"\xff")
        (Path(ready) / ".workflow/log.jsonl").mkdir()
        codes = _codes(diag.diagnose(ready))
        self.assertEqual(codes, {"invalid_subgraph_yaml", "unreadable_log"})
        done = make_workdir(self, nodes, {"gen": _t("pass"), "outer/x": _t("pass")})
        ok = run_script(CLI, "--work-dir", done, "--strict")
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn("[HEALTHY]", ok.stdout)


if __name__ == "__main__":
    unittest.main()
