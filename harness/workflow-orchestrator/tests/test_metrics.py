# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Unit tests for execution metrics, critical-path analysis, and portable snapshots."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import yaml

SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = SKILL_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import get_task  # noqa: E402
import metrics  # noqa: E402
import orchestrator as orch  # noqa: E402
from test_approval import make_workdir, run_script  # noqa: E402
from test_orchestrator import _node, run_orchestrator  # noqa: E402

POLL, METRICS_CLI = SCRIPTS / "poll_workflow.py", SCRIPTS / "metrics.py"
BASE_TS = datetime(2026, 12, 10, 10, 0, 0)


def _ev(offset, event, **kw):
    data = {"event": event, **kw}
    if offset is not None:
        data["timestamp"] = (BASE_TS + timedelta(seconds=offset)).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
    return json.dumps(data, ensure_ascii=False)


def _upd(offset, tid, frm, to):
    return _ev(offset, "update", task_id=tid, **{"from": frm, "to": to})


def _pass(tid, t0, t1, t2, t3):
    return [
        _upd(t0, tid, "pending", "running"),
        _upd(t1, tid, "running", "executed"),
        _upd(t2, tid, "executed", "verifying"),
        _upd(t3, tid, "verifying", "pass"),
    ]


def _write_log(wd, lines):
    (Path(wd) / ".workflow/log.jsonl").write_text("\n".join(lines) + "\n")


def _sub(tid, fpath, deps=()):
    return {
        "id": tid,
        "task_type": "subgraph",
        "file": fpath,
        "depends_on": list(deps),
    }


class CriticalPathMetricsTest(unittest.TestCase):
    def test_linear_dag_metrics_and_bottleneck(self):
        nodes = [_node("a"), _node("b", depends_on=["a"]), _node("c", depends_on=["b"])]
        tasks = {t: {"status": "pass", "retries": 0} for t in ("a", "b", "c")}
        wd = make_workdir(self, nodes, tasks)
        _write_log(
            wd,
            [_ev(0, "init", workflow="linear", tasks=3)]
            + _pass("a", 2, 12, 14, 20)
            + _pass("b", 25, 65, 65, 75)
            + _pass("c", 75, 80, 80, 85)
            + [_ev(85, "finish", result="ok")],
        )
        rep = metrics.collect_metrics(wd)
        self.assertEqual(rep["critical_path"]["tasks"], ["a", "b", "c"])
        self.assertEqual(rep["critical_path"]["duration_seconds"], 76.0)
        self.assertEqual(rep["critical_path"]["bottleneck"]["task_id"], "b")
        self.assertEqual(
            rep["critical_path"]["bottleneck"]["dominant_phase"], "execute"
        )
        self.assertEqual(rep["summary"]["wall_clock_seconds"], 85.0)
        self.assertEqual(rep["tasks"]["a"]["queue_wait_seconds"], 4.0)
        self.assertEqual(rep["tasks"]["b"]["queue_wait_seconds"], 5.0)
        self.assertTrue(all(rep["tasks"][t]["on_critical_path"] for t in tasks))

    def test_diamond_parallel_dag_picks_heavier_branch(self):
        nodes = [
            _node("start"),
            _node("fast", depends_on=["start"]),
            _node("slow", depends_on=["start"], require_approval=True),
            _node("join", depends_on=["fast", "slow"]),
        ]
        tasks = {n["id"]: {"status": "pass", "retries": 0} for n in nodes}
        wd = make_workdir(self, nodes, tasks, max_parallel=2)
        _write_log(
            wd,
            [_ev(0, "init", workflow="diamond", tasks=4)]
            + _pass("start", 0, 10, 10, 15)
            + _pass("fast", 15, 25, 25, 30)
            + [
                _upd(15, "slow", "pending", "running"),
                _upd(35, "slow", "running", "executed"),
                _upd(35, "slow", "executed", "verifying"),
                _upd(45, "slow", "verifying", "awaiting_approval"),
                _ev(75, "approval", task_id="slow", decision="approve"),
            ]
            + _pass("join", 75, 85, 85, 90)
            + [_ev(90, "finish", result="ok")],
        )
        rep = metrics.collect_metrics(wd)
        cp = rep["critical_path"]
        self.assertEqual(cp["tasks"], ["start", "slow", "join"])
        self.assertEqual(cp["duration_seconds"], 90.0)
        self.assertEqual(cp["bottleneck"]["dominant_phase"], "approval_wait")
        self.assertEqual(rep["tasks"]["slow"]["approval_wait_seconds"], 30.0)
        self.assertFalse(rep["tasks"]["fast"]["on_critical_path"])

    def test_nested_subgraph_critical_path_and_traversal(self):
        nodes = [
            _node("pre"),
            _sub("outer", "outer.yaml", ["pre"]),
            _node("final", depends_on=["outer"]),
        ]
        tids = ("pre", "outer/inner/x", "outer/inner/y", "outer/side", "final")
        tasks = {t: {"status": "pass", "retries": 0} for t in tids}
        wd = make_workdir(self, nodes, tasks, max_parallel=2)
        outer = {"nodes": [_sub("inner", "inner.yaml"), _node("side")]}
        inner = {"nodes": [_node("x"), _node("y", depends_on=["x"])]}
        (Path(wd) / "outer.yaml").write_text(yaml.safe_dump(outer))
        (Path(wd) / "inner.yaml").write_text(yaml.safe_dump(inner))
        _write_log(
            wd,
            [_ev(0, "init", workflow="nested", tasks=5)]
            + _pass("pre", 0, 10, 10, 10)
            + _pass("outer/side", 10, 20, 20, 20)
            + _pass("outer/inner/x", 10, 30, 30, 35)
            + _pass("outer/inner/y", 35, 65, 65, 70)
            + _pass("final", 70, 75, 75, 80)
            + [_ev(80, "finish", result="ok")],
        )
        rep = metrics.collect_metrics(wd)
        cp = rep["critical_path"]
        self.assertEqual(
            cp["tasks"], ["pre", "outer/inner/x", "outer/inner/y", "final"]
        )
        self.assertEqual(cp["duration_seconds"], 80.0)
        self.assertEqual(cp["bottleneck"]["task_id"], "outer/inner/y")
        self.assertGreater(rep["summary"]["parallelism_ratio"], 1.0)
        st = json.loads((Path(wd) / ".workflow/status.json").read_text())
        children, parents, _ = metrics.load_dag(st, wd, list(tasks))
        self.assertIn("final", get_task.descendants(children, "outer/inner/x"))
        self.assertIn("outer/inner/y", get_task.ancestors(parents, "final"))

    def test_repeated_rollbacks_count_each_discarded_run_once(self):
        wd = make_workdir(self, [_node("a")], {"a": {"status": "pass", "retries": 0}})
        _write_log(
            wd,
            [_ev(0, "init", workflow="rb", tasks=1)]
            + _pass("a", 0, 8, 8, 10)
            + [_ev(10, "rollback", rollbacks_used=1)]
            + _pass("a", 10, 13, 13, 15)
            + [_ev(15, "rollback", rollbacks_used=2)]
            + _pass("a", 15, 17, 17, 18),
        )
        summary = metrics.collect_metrics(wd)["summary"]
        self.assertEqual(summary["rollback_rework_seconds"], 15.0)
        self.assertEqual(summary["rollback_cost_seconds"], 15.0)

    def test_retry_and_rollback_overhead_accounting(self):
        b = _node(
            "b", depends_on=["a"], max_retries=1, on_exhaust="rollback", rollback_to="a"
        )
        tasks = {t: {"status": "pass", "retries": 0} for t in ("a", "b")}
        wd = make_workdir(self, [_node("a"), b], tasks)
        sp = Path(wd) / ".workflow/status.json"
        st = json.loads(sp.read_text())
        st["rollbacks_used"] = 1
        sp.write_text(json.dumps(st))
        _write_log(
            wd,
            [_ev(0, "init", workflow="rb", tasks=2)]
            + _pass("a", 0, 8, 8, 10)
            + [
                _upd(10, "b", "pending", "running"),
                _upd(16, "b", "running", "executed"),
                _upd(16, "b", "executed", "verifying"),
                _upd(20, "b", "verifying", "fail"),
                _ev(20, "rollback", **{"from": "b", "to": "a", "rollbacks_used": 1}),
                _ev(26, "advice", task_id="advice-b", result="ready"),
            ]
            + _pass("a", 26, 34, 34, 36)
            + _pass("b", 36, 46, 46, 50)
            + [_ev(50, "finish", result="ok")],
        )
        s = metrics.collect_metrics(wd)["summary"]
        self.assertEqual((s["total_retries"], s["retry_overhead_seconds"]), (1, 10.0))
        self.assertEqual((s["rollback_count"], s["rollback_advice_seconds"]), (1, 6.0))
        self.assertEqual(
            (s["rollback_rework_seconds"], s["rollback_cost_seconds"]), (20.0, 26.0)
        )

    def test_cli_poll_metrics_json_and_orchestrator_report(self):
        nodes = [_node("a"), _node("b", depends_on=["a"])]
        wd = make_workdir(
            self, nodes, {t: {"status": "pass", "retries": 0} for t in ("a", "b")}
        )
        _write_log(
            wd,
            [_ev(0, "init", workflow="cli", tasks=2)]
            + _pass("a", 0, 10, 10, 15)
            + _pass("b", 15, 25, 25, 30),
        )
        r_txt = run_script(POLL, "--work-dir", wd, "--metrics")
        self.assertEqual(r_txt.returncode, 0, r_txt.stderr)
        self.assertIn("关键路径（30s）：a → b", r_txt.stdout)
        r_json = run_script(POLL, "--work-dir", wd, "--json")
        self.assertEqual(r_json.returncode, 0, r_json.stderr)
        self.assertEqual(
            json.loads(r_json.stdout)["metrics"]["critical_path"]["tasks"], ["a", "b"]
        )
        r_cli = run_script(METRICS_CLI, "--work-dir", wd, "--json")
        self.assertEqual(
            json.loads(r_cli.stdout)["summary"]["total_work_seconds"], 30.0
        )
        code, out, run_wd = run_orchestrator(nodes=nodes)
        self.addCleanup(shutil.rmtree, run_wd, True)
        self.assertEqual(code, 0, out)
        self.assertIn("执行指标：", out)

    def test_missing_timestamps_empty_and_failed_workflows(self):
        with tempfile.TemporaryDirectory() as empty_wd:
            rep = metrics.collect_metrics(empty_wd)
            self.assertEqual(rep["summary"]["total_tasks"], 0)
            self.assertIsNone(rep["critical_path"]["bottleneck"])
            self.assertIn("暂无任务数据", metrics.format_metrics(rep))
        wd = make_workdir(self, [_node("a")], {"a": {"status": "fail", "retries": 2}})
        (Path(wd) / "workflow.yaml").unlink()
        _write_log(
            wd,
            [
                "corrupted{",
                _upd(None, "a", "pending", "running"),
                _upd(10, "a", "running", "fail"),
                json.dumps({"event": "stuck", "reason": "x", "timestamp": "bad-ts"}),
            ],
        )
        rep = metrics.collect_metrics(wd)
        self.assertEqual(rep["summary"]["total_retries"], 2)
        self.assertEqual(rep["summary"]["wall_clock_seconds"], 0.0)
        self.assertEqual(rep["critical_path"]["tasks"], ["a"])

    def test_portable_copy_tree_without_reflink(self):
        with tempfile.TemporaryDirectory() as src, tempfile.TemporaryDirectory() as dst:
            (Path(src) / "data.txt").write_text("ok\n")
            (Path(src) / "sub").mkdir()
            (Path(src) / "sub/nested.txt").write_text("hi\n")
            (Path(src) / ".workflow").mkdir()
            (Path(src) / ".workflow/status.json").write_text("{}")
            os.symlink("data.txt", Path(src) / "link.txt")
            with patch.object(orch, "_CP_REFLINK_SUPPORTED", False):
                orch.copy_tree(src, dst)
            self.assertEqual((Path(dst) / "sub/nested.txt").read_text(), "hi\n")
            self.assertTrue((Path(dst) / "link.txt").is_symlink())
            self.assertFalse((Path(dst) / ".workflow").exists())


if __name__ == "__main__":
    unittest.main()
