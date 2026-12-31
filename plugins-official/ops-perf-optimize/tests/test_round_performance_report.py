# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Exercise round completion and the user-visible report through the CLI."""

import csv
import json
from pathlib import Path
import subprocess
import sys

import pytest

SCRIPTS = (
    Path(__file__).resolve().parents[1]
    / "skills"
    / "ops-perf-optimize-workflow"
    / "scripts"
)


class Run:
    def __init__(
        self,
        root: Path,
        mode: str = "standard",
        standard=None,
        objective: dict | None = None,
        *,
        manifest: Path | None = None,
    ):
        self.root = root
        self.state = root / "workflow-state.json"
        self.report = root / "性能调优报告.md"
        if manifest is not None:
            self.command("start", "--manifest", manifest)
            return
        configuration = {
            "performance_standard": standard or {"mode": "strict"},
            "experience_policy": {"id": "disabled", "version": 1},
            "precision_diagnosis_policy": "persistent",
            "target_socs": ["Ascend950"],
            "tuning_mode": mode,
            "functional_mode": "reuse_performance",
        }
        if objective is not None:
            configuration["optimization_objective"] = objective
        if mode == "generalization":
            configuration["generalization"] = {"competitor": {"source": "file"}}
        manifest = root / "run-manifest.json"
        manifest.write_text(
            json.dumps(
                {
                    "configuration": configuration,
                    "inputs": {},
                    "collections": {},
                }
            )
        )
        self.command("start", "--manifest", manifest)

    def command(self, *args, expected=0):
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "workflow_state.py"),
                str(args[0]),
                "--state",
                str(self.state),
                *map(str, args[1:]),
            ],
            text=True,
            capture_output=True,
            cwd=self.root,
        )
        assert result.returncode == expected, result.stdout + result.stderr
        return json.loads(result.stdout)

    def performance(self, name, values, ids=("a", "b", "c")):
        path = self.root / f"{name}.csv"
        with path.open("w", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["case_id", "total_us"])
            writer.writerows(zip(ids, values))
        return path

    def effects(self, name, baseline, candidate):
        path = self.root / f"{name}.json"
        subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "summarize_performance_effects.py"),
                "--manifest",
                str(self.root / "run-manifest.json"),
                "--baseline",
                str(baseline),
                "--candidate",
                str(candidate),
                "--out-json",
                str(path),
                "--out-csv",
                str(path.with_suffix(".csv")),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        return path

    def complete(self, stage, summaries, candidate="winner", **options):
        current, cumulative = summaries
        return self.command(
            "mark",
            "--stage",
            stage,
            "--status",
            "complete",
            "--performance-summary",
            current,
            "--cumulative-performance-summary",
            cumulative,
            "--selected-candidate",
            candidate,
            "--performance-scope",
            options.get("scope", "tuning_subset"),
            expected=options.get("expected", 0),
        )


def table_row(report: str, first_cell: str) -> list[str]:
    report = report.split("## 当前性能结果\n", 1)[1].split("\n## ", 1)[0]
    prefix = f"| {first_cell} |"
    rows = [line for line in report.splitlines() if line.startswith(prefix)]
    assert len(rows) == 1, rows
    return [cell.strip() for cell in rows[0].split("|")[1:-1]]


def test_median_policy_flows_through_cli_checkpoint_and_report(tmp_path):
    run = Run(tmp_path, standard={"mode": "tolerant"})
    base = run.performance("base", (100, 100, 100))
    candidate = run.performance("candidate", (103, 10, 100))
    summary = run.effects("effect", base, candidate)
    run.complete("integration.performance.Ascend950", (summary, summary), scope="full")
    run.command("verify")
    report = run.report.read_text()
    assert "宽容（预设）" in report and "2.133311" in report
    assert "容忍内变慢" in report and "持平" in report
    assert "确认超限" not in report
    candidate.write_text("case_id,total_us\na,900\n")
    assert run.command("verify", expected=2)["status"] == "invalid"


def test_inspect_reads_selected_context_without_history_or_state_writes(tmp_path):
    run = Run(tmp_path)
    manifest = tmp_path / "run-manifest.json"
    value = json.loads(manifest.read_text())
    value["collections"]["performance_tuning"] = {
        "path": "/frozen/cases.csv",
        "sha256": "abc",
        "count": 1000,
        "selection": {"case_ids": [f"case-{i}" for i in range(1000)]},
    }
    manifest.write_text(json.dumps(value))
    run.command("sync-manifest")
    for stage, message in [
        ("round1.impl", "old"),
        ("round2.impl", "first"),
        ("round2.impl", "latest"),
    ]:
        run.command("progress", "--stage", stage, "--message", message)
    state_before, report_before = run.state.read_bytes(), run.report.read_bytes()
    result = run.command("inspect", "--stage", "round2.impl", "--recent", 1)
    assert [event["message"] for event in result["recent_events"]] == ["latest"]
    assert result["stages"] == {"round2.impl": None}
    assert result["collections"]["performance_tuning"] == {
        "path": "/frozen/cases.csv",
        "sha256": "abc",
        "count": 1000,
    }
    assert run.state.read_bytes() == state_before
    assert run.report.read_bytes() == report_before
    assert run.command("inspect", "--recent", 0)["recent_events"] == []
    manifest.write_text(manifest.read_text() + "\n")
    assert "stale_inputs" in run.command("inspect", expected=2)["error"]


def test_each_round_refreshes_current_and_cumulative_results_and_keeps_history(
    tmp_path,
):
    run = Run(tmp_path, standard={"mode": "tolerant"})
    original = run.performance("original", [10, 20, 100])
    for index, values in enumerate(([8, 21, 101], [7, 19, 101], [10, 20, 100]), 1):
        candidate = run.performance(f"candidate-{index}", values)
        effects = run.effects(f"effects-{index}", original, candidate)
        run.command(
            "mark",
            "--stage",
            f"round{index}.complete",
            "--status",
            "complete",
            "--performance-summary",
            effects,
            "--selected-candidate",
            f"candidate-{index}",
            "--performance-scope",
            "full",
        )
        report = run.report.read_text()
        for n in range(1, index + 1):
            row = table_row(report, f"`round{n}.complete`")
            assert row[1].startswith(f"[candidate-{n}](")
            assert row[2] == "全集 3"
            assert (
                row[3]
                == f"{json.loads((tmp_path / f'effects-{n}.json').read_bytes())['aggregate_speedup']:.6f}x"
            )
        assert table_row(report, "a")[1:3] == ["10.000000", f"{values[0]:.6f}"]
        assert table_row(report, "c")[-1] == ("持平" if index == 3 else "容忍内变慢")
    assert table_row(report, "`round3.complete`")[7].startswith("candidate-2 ")
    assert (
        "cases"
        not in json.loads(run.state.read_bytes())["stages"]["round3.complete"][
            "performance"
        ]
    )
    run.command("verify")
    run.command("render")
    assert table_row(run.report.read_text(), "`round3.complete`") == table_row(
        report, "`round3.complete`"
    )
    run.complete("final.performance", (effects, effects), "rebuilt", scope="full")
    assert (
        table_row(run.report.read_text(), "`final.performance`")[7]
        == "rebuilt 1.000000x"
    )


@pytest.mark.parametrize(
    "stage",
    ["round1.complete", "gen.round1.complete", "gen.outer1.exit", "final.performance"],
)
def test_completion_requires_performance_without_mutating_state_or_report(
    tmp_path, stage
):
    run = Run(tmp_path)
    before = (run.state.read_bytes(), run.report.read_bytes())
    result = run.command("mark", "--stage", stage, "--status", "complete", expected=2)
    assert "--performance-summary" in result["error"]
    assert (run.state.read_bytes(), run.report.read_bytes()) == before


@pytest.mark.parametrize(
    "problem",
    [
        "wrong-count",
        "different-candidate",
        "invalid-json",
        "missing-source",
        "missing-metric",
    ],
)
def test_invalid_performance_cannot_complete_round(tmp_path, problem):
    run = Run(tmp_path)
    original = run.performance("original", [10, 20, 100])
    winner = run.performance("winner", [8, 21, 101])
    effects = run.effects("effects", original, winner)
    cumulative = effects
    if problem == "wrong-count":
        payload = json.loads(effects.read_text())
        payload["total_case_count"] = 99
        effects.write_text(json.dumps(payload))
    elif problem == "different-candidate":
        other = run.performance("other", [8, 21, 101])
        cumulative = run.effects("other-effects", original, other)
    elif problem == "invalid-json":
        effects.write_text("[]")
    elif problem == "missing-metric":
        run.effects("effects", original, original)
        payload = json.loads(effects.read_text())
        payload.pop("aggregate_speedup")
        effects.write_text(json.dumps(payload))
    else:
        winner.unlink()
    before = (run.state.read_bytes(), run.report.read_bytes())
    run.complete("round1.complete", (effects, cumulative), expected=2)
    assert (run.state.read_bytes(), run.report.read_bytes()) == before


@pytest.mark.parametrize(
    "damage", ["modify-summary", "delete-source", "invalidate-stage"]
)
def test_invalidated_evidence_is_not_shown_as_current_performance(tmp_path, damage):
    run = Run(tmp_path)
    original = run.performance("original", [10, 20, 100])
    winner = run.performance("winner", [8, 21, 101])
    effects = run.effects("effects", original, winner)
    run.complete("round1.complete", (effects, effects))
    if damage == "modify-summary":
        effects.write_text("{}")
    elif damage == "delete-source":
        winner.unlink()
    else:
        run.command("mark", "--stage", "round1.complete", "--status", "invalid")
    run.command("render")
    report = run.report.read_text()
    assert "最近实测" not in report
    assert "| a |" not in report
    if damage != "invalidate-stage":
        run.command("verify", expected=2)
        assert (
            json.loads(run.state.read_text())["stages"]["round1.complete"]["status"]
            == "invalid"
        )
    run.command(
        "finish",
        "--status",
        "blocked",
        "--reason-code",
        "external_blocker",
        "--message",
        "repair evidence",
    )


def test_generalization_subset_and_full_results_do_not_mix_case_sets(tmp_path):
    run = Run(tmp_path, "generalization")
    original = run.performance("original-subset", [10], ids=["a|special"])
    winner = run.performance("winner-subset", [8], ids=["a|special"])
    effects = run.effects("subset-effects", original, winner)
    run.complete("gen.round1.complete", (effects, effects))
    report = run.report.read_text()
    assert table_row(report, "a&#124;special")[2] == "8.000000"
    assert table_row(report, "`gen.round1.complete`")[2] == "调优子集 1"

    full_original = run.performance("original-full", [10, 20, 100])
    full_winner = run.performance("winner-full", [8, 21, 101])
    full_effects = run.effects("full-effects", full_original, full_winner)
    run.complete("gen.outer1.exit", (full_effects, full_effects), scope="full")
    report = run.report.read_text()
    assert table_row(report, "`gen.round1.complete`")[2] == "调优子集 1"
    assert table_row(report, "`gen.outer1.exit`")[2] == "全集 3"
    assert "| a&#124;special |" not in report


def conclusion(report):
    return report.split("## 当前结论\n", 1)[1].split("\n## ", 1)[0]


def test_progress_reuses_checkpoint_and_matches_full_render(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import workflow_state as ws

    run = Run(tmp_path)
    effects = run.effects(
        "effect",
        run.performance("baseline", [10, 20, 30]),
        run.performance("candidate", [9, 18, 27]),
    )
    run.complete("round1.complete", (effects, effects))
    state = json.loads(run.state.read_text())
    ws.append_event(state, "progress", message="检查尾块", next_action="评估结果")
    with monkeypatch.context() as patch:

        def fail_replay(*args):
            pytest.fail("ordinary progress should not replay historical evidence")

        patch.setattr(ws, "performance_view", fail_replay)
        patch.setattr(ws.search_policy, "view", fail_replay)
        ws.commit(run.state, state, refresh=False)
    incremental = run.report.read_text()
    assert "检查尾块" in incremental
    run.command("render")
    assert incremental == run.report.read_text()
    # A damaged derived report is rebuilt. Only registered data is trusted.
    run.report.write_text("tampered")
    run.command("progress", "--message", "继续")
    assert "tampered" not in run.report.read_text()
    assert table_row(run.report.read_text(), "a") == table_row(incremental, "a")
    (tmp_path / "candidate.csv").write_text("changed")
    run.command("progress", "--message", "已更新")
    assert "| a |" not in run.report.read_text()
    assert "changed" in run.report.read_text()


def test_legacy_progress_and_manifest_drift(tmp_path):
    run = Run(tmp_path)
    state = json.loads(run.state.read_text())
    state.pop("report_snapshot")
    run.state.write_text(json.dumps(state))
    run.command("progress", "--message", "旧保存点")
    assert "旧保存点" in run.report.read_text()
    before = run.state.read_bytes(), run.report.read_bytes()
    (tmp_path / "run-manifest.json").write_text("{}")
    value = run.command("progress", "--message", "拒绝", expected=2)
    assert "stale_inputs" in value["error"]
    assert before == (run.state.read_bytes(), run.report.read_bytes())


def test_dispatch_and_acceptance_refresh_conclusion_without_publishing_intermediate_results(
    tmp_path,
):
    run = Run(tmp_path)
    original = run.performance("original", [10, 20, 100])
    first = run.performance("first", [8, 21, 101])
    effects = run.effects("effects", original, first)
    run.command("mark", "--stage", "round1.impl", "--status", "in_progress")
    run.command(
        "progress",
        "--stage",
        "round1.impl",
        "--message",
        "diagnosing",
        "--next-action",
        "inspect candidate scratch memory",
    )
    assert "inspect candidate scratch memory" in conclusion(run.report.read_text())
    run.command(
        "mark",
        "--stage",
        "round1.complete",
        "--status",
        "complete",
        "--performance-summary",
        effects,
        "--cumulative-performance-summary",
        effects,
        "--selected-candidate",
        "first",
        "--message",
        "保留已验收实现",
        "--next-action",
        "分析剩余性能差距",
    )
    report = run.report.read_text()
    assert "保留已验收实现" in conclusion(report)
    assert "分析剩余性能差距" in conclusion(report)
    assert "inspect candidate scratch memory" not in conclusion(report)
    assert "当前阶段：`阶段间歇`" in conclusion(report)
    current = table_row(report, "a")

    run.command("mark", "--stage", "round2.analysis", "--status", "in_progress")
    report = run.report.read_text()
    assert "当前阶段：`round2.analysis`" in conclusion(report)
    assert "等待 `round2.analysis` 产出并复核" in conclusion(report)
    assert "分析剩余性能差距" not in conclusion(report)
    assert "保留已验收实现" in conclusion(report)
    run.command(
        "progress",
        "--stage",
        "round2.analysis",
        "--message",
        "unverified candidate is faster",
    )
    assert "unverified candidate" not in conclusion(run.report.read_text())
    assert table_row(run.report.read_text(), "a") == current
    run.command("render")
    assert table_row(run.report.read_text(), "a") == current


def test_equal_completion_times_use_event_order_after_reload(tmp_path):
    run = Run(tmp_path, standard={"mode": "tolerant"})
    original = run.performance("original", [10, 20, 100])
    first = run.performance("first", [8, 21, 101])
    effects = run.effects("effects", original, first)
    for stage in ("round9.complete", "round10.complete", "final.performance"):
        run.complete(stage, (effects, effects), candidate=stage)
    state = json.loads(run.state.read_text())
    for record in state["stages"].values():
        record["completed_at"] = "2026-01-01T00:00:00Z"
    run.state.write_text(json.dumps(state, sort_keys=True))
    run.command("render")
    report = run.report.read_text()
    assert "最近实测　final.performance · final.performance" in report
    assert table_row(report, "`final.performance`")[-1] == "final.performance"
    run.command("mark", "--stage", "round11.analysis", "--status", "in_progress")
    assert "最近实测　final.performance · final.performance" in run.report.read_text()


def test_invalidated_checkpoint_does_not_keep_success_conclusion(tmp_path):
    run = Run(tmp_path)
    original = run.performance("original", [10, 20, 100])
    effects = run.effects("effects", original, original)
    run.complete("round1.complete", (effects, effects))
    run.command("mark", "--stage", "round1.complete", "--status", "invalid")
    assert "原结论待复核" in conclusion(run.report.read_text())


def _modern_run(tmp_path):
    run = Run(
        tmp_path,
        standard={"warmup": 2},
        objective={
            "mode": "target",
            "metric": "geomean_speedup",
            "unit": "x",
            "value": 1.5,
            "scope": "aggregate",
            "comparison": "ge",
        },
    )
    return run


def test_one_score_user_fields_reclassify_without_overwriting_measurements(tmp_path):
    run = _modern_run(tmp_path)
    original = run.performance("original", [10, 20, 100])
    trial = run.performance("candidate", [10.5, 10, 105])
    effect = run.effects("measurement", original, trial)
    saved = effect.read_bytes()
    run.command(
        "mark",
        "--stage",
        "round1.complete",
        "--status",
        "complete",
        "--performance-summary",
        effect,
        "--selected-candidate",
        "R1",
        "--performance-scope",
        "full",
    )
    assert run.command("inspect")["best_performance"]["candidate"] == "baseline"
    run.command(
        "decision",
        "--decision",
        "accept 5%",
        "--performance-standard",
        '{"mode":"tolerant","tolerance":"custom","max_regression_percent":5}',
    )
    inspected = run.command("inspect")
    assert inspected["best_performance"]["candidate"] == "R1"
    assert inspected["performance_standard"]["warmup"] == 2
    assert inspected["performance_standard"]["samples_per_variant"] == 1
    run.command(
        "decision",
        "--decision",
        "use minimum",
        "--performance-standard",
        '{"aggregation":"minimum","objective":{"value":1.3}}',
    )
    inspected = run.command("inspect")
    assert inspected["configuration"]["optimization_objective"]["value"] == 1.3
    assert inspected["performance_standard"]["max_regression_percent"] == 5
    assert inspected["best_performance"]["candidate"] == "baseline"
    assert effect.read_bytes() == saved
    assert "波动" in run.report.read_text()
    run.command(
        "decision",
        "--decision",
        "protocol changes",
        "--performance-standard",
        '{"samples_per_variant":5}',
    )
    assert "采样协议已变更" in run.report.read_text()
    run.command(
        "mark",
        "--stage",
        "final.performance",
        "--status",
        "complete",
        "--performance-summary",
        effect,
        "--selected-candidate",
        "R1",
        "--performance-scope",
        "full",
        expected=2,
    )
    run.command("verify")


def test_user_objective_changes_apply_to_success_and_budget_stop(tmp_path):
    run = _modern_run(tmp_path)
    base = run.performance("base", [10, 20, 100])
    trial = run.performance("trial", [8, 16, 80])
    effect = run.effects("result", base, trial)
    run.command(
        "mark",
        "--stage",
        "final.performance",
        "--status",
        "complete",
        "--performance-summary",
        effect,
        "--selected-candidate",
        "V1",
        "--performance-scope",
        "full",
    )
    run.command(
        "finish",
        "--status",
        "success",
        "--reason-code",
        "completed",
        "--message",
        "inaccurate",
        expected=2,
    )
    run.command(
        "finish",
        "--status",
        "failed",
        "--reason-code",
        "budget_exhausted",
        "--message",
        "done",
    )
    terminal = json.loads(run.state.read_bytes())["terminal"]
    assert not terminal["performance_accepted"] and terminal["target_met"] is None
    run.command(
        "decision",
        "--decision",
        "lower target",
        "--performance-standard",
        '{"objective":{"value":1.2}}',
    )
    from baseline_fixture import complete_phases
    from test_case_ledger import LedgerRun

    root = tmp_path / "integration"
    root.mkdir()
    run = LedgerRun(
        root, objective=run.command("inspect")["performance_standard"]["objective"]
    )
    complete_phases(root / "run-manifest.json", run.command, [80, 80, 80])
    run.command(
        "finish",
        "--status",
        "success",
        "--reason-code",
        "completed",
        "--message",
        "done",
    )
    assert json.loads(run.state.read_bytes())["terminal"]["target_met"]


@pytest.mark.parametrize(
    "settings",
    [
        '{"samples_per_variant":0}',
        '{"warmup":-1}',
        '{"aggregation":"invisible"}',
        '{"max_regression_percent":-0.1}',
        '{"statistic":"bogus"}',
    ],
)
def test_unsupported_settings_are_not_silently_accepted(tmp_path, settings):
    run = _modern_run(tmp_path)
    before = run.state.read_bytes()
    run.command(
        "decision",
        "--decision",
        "change",
        "--performance-standard",
        settings,
        expected=2,
    )
    assert run.state.read_bytes() == before


def test_rebuilt_score_supersedes_exploratory_score(tmp_path):
    run = _modern_run(tmp_path)
    base = run.performance("base", [10, 20, 100])
    for stage, values, expected in [
        ("round1.complete", (5, 10, 50), 2.0),
        ("integration.performance.Ascend950", (8, 16, 80), 1.25),
    ]:
        trial = run.performance(stage, values)
        effect = run.effects(stage + "-effect", base, trial)
        run.command(
            "mark",
            "--stage",
            stage,
            "--status",
            "complete",
            "--performance-summary",
            effect,
            "--selected-candidate",
            "V1",
            "--performance-scope",
            "full",
        )
        assert run.command("inspect")["best_performance"]["score"] == pytest.approx(
            expected
        )
    run.command(
        "finish",
        "--status",
        "success",
        "--reason-code",
        "completed",
        "--message",
        "not achievable",
        expected=2,
    )


def test_performance_summaries_can_list_the_same_cases_in_different_orders(tmp_path):
    run = Run(tmp_path)
    base = run.performance("base", (100, 200, 300))
    previous = run.performance("previous", (280, 190, 90), ("c", "b", "a"))
    candidate = run.performance("candidate", (80, 170, 260))
    current = run.effects("current", previous, candidate)
    cumulative = run.effects("cumulative", base, candidate)
    run.complete("round1.complete", (current, cumulative))
    assert run.command("verify")["status"] == "valid"
