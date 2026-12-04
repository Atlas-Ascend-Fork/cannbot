# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

import json
import multiprocessing as mp
from pathlib import Path
import os
import signal
import subprocess
import sys
import time

from test_foundation import (
    source_fixture,
    valid_report,
    FakeSteps,
    start_slow_install_worker,
)
from campaign_foundation.process import DirtyEnvironment
from campaign_foundation.process import _escaped_evaluation_children
import pytest
from campaign_foundation.state import Campaign, _digest
from campaign_foundation.search import (
    EvolutionSearch,
    SearchConfig,
    _single_hypothesis,
    _diagnostic_analysis,
)
from campaign_foundation.decisions import (
    case_priorities,
    official_evidence,
    affected_opportunity,
    classify_close,
)


def source_tree(path):
    for part in ("op_kernel", "op_host", "op_api", "op_plugin"):
        p = path / "csrc/ops/exp" / part
        p.mkdir(parents=True)
        (p / ("exp_kernel.cpp" if part == "op_kernel" else "exp.cpp")).write_text(
            "baseline"
        )


def test_single_nested_hypothesis_handoff_is_accepted():
    proposal = {"parent_candidate": "parent", "proposed_change": "prefetch input"}
    assert _single_hypothesis({"hypotheses": [proposal]}) == proposal
    with pytest.raises(ValueError, match="exactly one proposal"):
        _single_hypothesis({"hypotheses": [proposal, proposal]})


def test_performance_proposal_is_replaced_by_controller_diagnosis():
    evidence = {
        "official_score": 79.5,
        "target_gap_points": 5.5,
        "top_two_gain_to_hw_points": 3.0,
        "report": "/p/report.json",
        "all_cases": [
            {"case_id": "case-4", "elapsed_us": 350},
            {"case_id": "case-5", "elapsed_us": 750},
        ],
    }
    analysis = _diagnostic_analysis({"proposed_change": "larger tile"}, evidence)
    assert analysis["format_status"] == "controller_fallback"
    assert "proposed_change" not in analysis
    assert "5.5000" in analysis["summary"]
    assert [x["claim"].split()[0] for x in analysis["observations"]] == [
        "case-4",
        "case-5",
    ]


def test_search_requires_simulator_cases_by_default(tmp_path):
    camp, settings = setup(tmp_path)
    with pytest.raises(ValueError, match="simulator settings"):
        SearchConfig(
            settings.baseline_source, settings.baseline_sha256, settings.source_campaign
        )


@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux /proc")
def test_escaped_eval_child_is_detected_by_candidate(tmp_path):
    candidate_id = "candidate_escaped_eval_test"
    child = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import time; time.sleep(30)",
            "kernel_eval.cli",
            "eval-child",
            f"/tmp/reports/{candidate_id}",
        ],
        start_new_session=True,
    )
    try:
        assert child.pid in _escaped_evaluation_children(candidate_id)
        assert child.pid not in _escaped_evaluation_children("another_candidate")
    finally:
        child.terminate()
        child.wait(timeout=5)


class Agent:
    def __init__(self):
        self.calls = []

    def role(self, name, workspace, payload):
        self.calls.append(name)
        if name == "hypothesis":
            return (
                {
                    "parent_candidate": payload["parent"],
                    "proposed_change": "tile size",
                    "expected_affected_cases": ["level1/exp_1"],
                    "supporting_evidence": "case latency",
                    "falsification_condition": "official score does not improve",
                    "usage": {"input_tokens": 1, "output_tokens": 1},
                },
                workspace,
            )
        if name == "candidate":
            (workspace / "csrc/ops/exp/op_kernel/exp_kernel.cpp").write_text(
                f"changed-{len(self.calls)}"
            )
        return (
            {"summary": name, "usage": {"input_tokens": 1, "output_tokens": 1}},
            workspace,
        )


def test_hypothesis_no_go_stops_before_candidate(tmp_path):
    class NoGoAgent(Agent):
        def role(self, name, workspace, payload):
            output, path = super().role(name, workspace, payload)
            if name == "hypothesis":
                output["decision"] = "no_go"
                output["reason"] = "no supported experiment"
            return output, path

    camp, settings = setup(tmp_path)
    agent = NoGoAgent()
    result = EvolutionSearch(
        camp, settings, agent, lambda _: FakeSteps(report_with_score(camp.config, 100))
    ).run()
    assert agent.calls == ["performance", "hypothesis"]
    assert result["status"].startswith("no_go:")
    assert result["hypothesis_decision"]["decision"] == "no_go"
    assert len(camp.candidates()) == 1


def test_unchanged_operator_source_stops_before_evaluation(tmp_path):
    class NoEditAgent(Agent):
        def role(self, name, workspace, payload):
            if name == "candidate":
                self.calls.append(name)
                return (
                    {
                        "summary": "no source edit",
                        "usage": {"input_tokens": 1, "output_tokens": 1},
                    },
                    workspace,
                )
            return super().role(name, workspace, payload)

    camp, settings = setup(tmp_path)
    agent = NoEditAgent()
    result = EvolutionSearch(
        camp, settings, agent, lambda _: FakeSteps(report_with_score(camp.config, 100))
    ).run()
    assert agent.calls == ["performance", "hypothesis", "candidate"]
    assert result["status"] == "no_go: candidate left operator source unchanged"
    assert (
        result["candidate_no_change"]["candidate_handoff"]["summary"]
        == "no source edit"
    )
    assert len(camp.candidates()) == 1


def test_candidate_no_go_reason_is_preserved(tmp_path):
    class NoGoAgent(Agent):
        def role(self, name, workspace, payload):
            if name == "candidate":
                self.calls.append(name)
                return (
                    {
                        "decision": "no_go",
                        "reason": "no safe barrier removal",
                        "usage": {"input_tokens": 1, "output_tokens": 1},
                    },
                    workspace,
                )
            return super().role(name, workspace, payload)

    camp, settings = setup(tmp_path)
    result = EvolutionSearch(
        camp,
        settings,
        NoGoAgent(),
        lambda _: FakeSteps(report_with_score(camp.config, 100)),
    ).run()
    assert result["status"] == "no_go: no safe barrier removal"
    assert result["candidate_no_change"]["candidate_handoff"]["decision"] == "no_go"
    assert len(camp.candidates()) == 1


def test_pairing_ignores_failed_attempt_before_successful_retry(tmp_path):
    camp, settings = setup(tmp_path)
    parent_source = tmp_path / "parent"
    source_tree(parent_source)
    child_source = tmp_path / "child"
    source_tree(child_source)
    (child_source / "csrc/ops/exp/op_kernel/exp_kernel.cpp").write_text("changed")
    parent_id = camp.submit(parent_source)
    child_id = camp.submit(child_source)
    camp.run_next(FakeSteps(report_with_score(camp.config, 100)))
    camp.run_next(FakeSteps(report_with_score(camp.config, 90)))
    parent, child = camp.candidates()
    search = EvolutionSearch(camp, settings, Agent())
    search.data["measurements"] = [
        {"candidate": parent_id, "official_score": None},
        {"candidate": parent_id, "official_score": parent["score"]},
        {"candidate": child_id, "official_score": child["score"]},
    ]
    search.confirm_near_tie(parent, child)
    assert search.data.get("pairing_plan") is None


def setup(tmp_path, target=90, max_candidates=3):
    cfg = source_fixture(tmp_path, target)
    from dataclasses import replace

    cfg = replace(cfg, max_candidates=max_candidates, max_cycles=6)
    source = tmp_path / "saved"
    source_tree(source)
    camp = Campaign(tmp_path / "new", cfg)
    settings = SearchConfig(
        str(source),
        _digest(source),
        "prior-completed",
        max_elapsed_s=60,
        simulator_required=False,
    )
    return camp, settings


def report_with_score(cfg, elapsed):
    report = valid_report(cfg)
    perf = 50 / (elapsed + 100 - 100)
    score = 50 + 50 * perf
    for case in report["operators"][0]["cases"]:
        case["elapsed_us"] = elapsed
        case["perf_score"] = perf
    report["operators"][0]["performance_score"] = score - 50
    report["operators"][0]["score"] = score
    report["overall_score"] = report["summary"]["overall_score"] = score
    return report


def test_search_ranks_official_score_and_retains_branch(tmp_path):
    camp, settings = setup(tmp_path)
    calls = []

    def factory(cid):
        calls.append(cid)
        return FakeSteps(report_with_score(camp.config, (100, 95, 90)[len(calls) - 1]))

    result = EvolutionSearch(camp, settings, Agent(), factory).run()
    assert result["status"] == "candidate budget exhausted"
    assert len(camp.candidates()) == 3
    assert all(
        b["decision"] == "retained by official score" for b in result["branches"]
    )
    assert all(
        b["hypothesis"]["parent_candidate"] == b["parent"] for b in result["branches"]
    )
    assert all(
        b["hypothesis"]["score_opportunity"]["case_ids"] == ["level1/exp_1"]
        for b in result["branches"]
    )
    assert result["branches"][1]["parent"] == result["branches"][0]["candidate"]
    assert camp.candidates()[0]["score"] == 75
    assert result["baseline"]["measurement"] == "fresh full evaluation"
    assert result["baseline"]["metadata"]["ascend910b4_fallback"] == "910b2"
    assert result["tokens"] == 12


def test_zero_token_cap_runs_until_candidate_cycle_budget(tmp_path):
    from dataclasses import replace

    camp, settings = setup(tmp_path)
    settings = replace(
        settings,
        max_codex_tokens=0,
        near_tie_points=0.0,
        planned_role_tokens={k: 1000000 for k in settings.planned_role_tokens},
    )
    calls = []

    def steps(_):
        calls.append(None)
        return FakeSteps(report_with_score(camp.config, (100, 95, 90)[len(calls) - 1]))

    result = EvolutionSearch(camp, settings, Agent(), steps).run()
    assert result["status"] == "candidate budget exhausted"
    assert result["tokens"] > 0
    assert result["possible_overshoot_tokens"] == 0
    assert result["token_limit_kind"].startswith("audit only")


def test_unknown_role_usage_stays_audited_without_blocking_unlimited_budget(tmp_path):
    from dataclasses import replace

    camp, settings = setup(tmp_path)
    search = EvolutionSearch(
        camp,
        replace(settings, max_codex_tokens=0, max_role_calls=0, max_elapsed_s=0),
        Agent(),
    )
    search.data["usage_unknown"] = True
    assert search.budget_stop_reason() is None
    search.settings = replace(search.settings, max_codex_tokens=100)
    assert (
        search.budget_stop_reason()
        == "Codex usage unknown after failed role; inspect command logs"
    )


def test_search_caps_each_full_evaluation_wall_time(tmp_path):
    from dataclasses import replace

    camp, settings = setup(tmp_path)
    search = EvolutionSearch(camp, replace(settings, evaluation_timeout_s=600), Agent())
    assert search.evaluation_steps("candidate").timeouts[2] == 600


def write_simulator_manifest(folder, summary, campaign):
    manifest = folder / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "source_sha256": campaign.candidates()[0]["sha256"],
                "official_report_sha256": "report-sha",
                "exact_soc": "Ascend910B4",
                "cases": [{"summary_path": str(summary)}],
            }
        )
    )
    return manifest


def test_simulator_evidence_is_required_before_roles(tmp_path, monkeypatch):
    from dataclasses import replace

    camp, settings = setup(tmp_path, max_candidates=2)
    settings = replace(settings, simulator_cases=["level1/exp_1"])
    captures = []

    def fake_collect(campaign, candidate_id, plan):
        captures.append((candidate_id, plan.case_ids, plan.max_kernel_s))
        folder = tmp_path / "sim"
        folder.mkdir(exist_ok=True)
        summary = folder / "summary.json"
        summary.write_text(
            json.dumps(
                {
                    "case_id": "level1/exp_1",
                    "official_elapsed_us": 100.0,
                    "median_core_span_us": 3.0,
                    "max_core_span_us": 3.1,
                    "core_count": 40,
                    "official_case_elements": 1048576,
                    "simulated_elements": 1048576,
                    "shape_is_sampled": False,
                    "critical_core": {
                        "name": "core0.veccore0",
                        "pipe_busy_us": {"MTE2": 2.4},
                        "pipe_share": {"MTE2": 0.8},
                    },
                    "top_instructions_critical_core": [],
                }
            )
        )
        return write_simulator_manifest(folder, summary, campaign)

    class InspectingAgent(Agent):
        def role(self, name, workspace, payload):
            if name == "performance":
                assert (
                    payload["simulator_evidence"]["cases"][0]["case_id"]
                    == "level1/exp_1"
                )
            return super().role(name, workspace, payload)

    monkeypatch.setattr("campaign_foundation.search.collect_simulator", fake_collect)
    result = EvolutionSearch(
        camp,
        settings,
        InspectingAgent(),
        lambda cid: FakeSteps(report_with_score(camp.config, 100)),
    ).run()
    assert captures and captures[0][1:] == (("level1/exp_1",), 6.0)
    assert result["simulator"][captures[0][0]]["case_ids"] == ["level1/exp_1"]


def test_device_profile_reaches_performance_and_hypothesis_before_candidate(
    tmp_path, monkeypatch
):
    from dataclasses import replace

    camp, settings = setup(tmp_path, max_candidates=2)
    settings = replace(
        settings, device_profile_cases=["level1/exp_1"], near_tie_points=0
    )
    captures = []

    def fake_collect(campaign, candidate_id, plan):
        captures.append((candidate_id, plan.case_ids))
        folder = tmp_path / "device-profile"
        folder.mkdir(exist_ok=True)
        summary = folder / "summary.json"
        summary.write_text(
            json.dumps(
                {
                    "case_id": "level1/exp_1",
                    "pipe_utilization": {"mte2": 0.98, "vec": 0.1},
                    "official_elapsed_us": 100,
                    "profiled_kernel_us": 110,
                }
            )
        )
        manifest = folder / "manifest.json"
        manifest.write_text(
            json.dumps(
                {
                    "source_sha256": campaign.candidates()[0]["sha256"],
                    "official_report_sha256": "report-sha",
                    "cases": [{"summary_path": str(summary)}],
                }
            )
        )
        return manifest

    class InspectingAgent(Agent):
        def role(self, name, workspace, payload):
            if name in ("performance", "hypothesis"):
                assert (
                    payload["device_profile_evidence"]["cases"][0]["pipe_utilization"][
                        "mte2"
                    ]
                    == 0.98
                )
                assert len(payload["official_evidence"]["all_cases"]) == len(
                    camp.config.case_ids
                )
            return super().role(name, workspace, payload)

    monkeypatch.setattr(
        "campaign_foundation.search.collect_device_profile", fake_collect
    )
    result = EvolutionSearch(
        camp,
        settings,
        InspectingAgent(),
        lambda _: FakeSteps(report_with_score(camp.config, 100)),
    ).run()
    assert captures == [(result["baseline"]["candidate"], ("level1/exp_1",))]
    assert result["device_profiles"][captures[0][0]]["case_ids"] == ["level1/exp_1"]


def test_simulator_failure_stops_before_any_role(tmp_path, monkeypatch):
    from dataclasses import replace

    camp, settings = setup(tmp_path, max_candidates=2)
    settings = replace(settings, simulator_cases=["level1/exp_1"])
    monkeypatch.setattr(
        "campaign_foundation.search.collect_simulator",
        lambda *args: (_ for _ in ()).throw(RuntimeError("trace unavailable")),
    )
    agent = Agent()
    result = EvolutionSearch(
        camp,
        settings,
        agent,
        lambda cid: FakeSteps(report_with_score(camp.config, 100)),
    ).run()
    assert result["status"] == "simulator unavailable: trace unavailable"
    assert len(camp.candidates()) == 1 and agent.calls == []


def test_forced_paired_comparison_after_initial_gap_exceeds_band(tmp_path):
    camp, settings = setup(tmp_path, max_candidates=2)
    calls = []

    def factory(cid):
        calls.append(cid)
        elapsed = (100, 120, 120, 100, 100, 120)[len(calls) - 1]
        return FakeSteps(report_with_score(camp.config, elapsed))

    agent = Agent()
    search = EvolutionSearch(camp, settings, agent, factory)
    first = search.run()
    assert not first.get("near_ties")
    candidate_id = first["branches"][0]["candidate"]
    with pytest.raises(ValueError, match="audit reason"):
        search.paired_compare(candidate_id, "")
    result = search.paired_compare(
        candidate_id, "observed host score drift exceeds fixed near-tie band"
    )
    assert len(result) == 1
    assert result[0]["classification"] == "confirmed_regression"
    assert len(search.data["measurements"]) == 6
    assert sum(row["cycles"] for row in camp.candidates()) == 6
    assert len(agent.calls) == 3
    assert search.data["manual_pairings"][0]["reason"].startswith(
        "observed host score drift"
    )


def test_target_needs_second_full_report_same_snapshot(tmp_path):
    camp, settings = setup(tmp_path, target=75, max_candidates=1)
    calls = []

    def factory(cid):
        calls.append(cid)
        return FakeSteps(valid_report(camp.config))

    result = EvolutionSearch(camp, settings, Agent(), factory).run()
    assert result["status"] == "complete" and camp.is_complete()
    assert calls == [calls[0], calls[0]]
    assert (
        result["confirmations"][0]["first_report"]
        != result["confirmations"][0]["repeat_report"]
    )
    assert camp.candidates()[0]["cycles"] == 2


def test_confirmation_failure_does_not_complete(tmp_path):
    camp, settings = setup(tmp_path, target=75, max_candidates=1)
    calls = []

    def factory(cid):
        calls.append(cid)
        bad = valid_report(camp.config)
        if len(calls) == 2:
            bad["passed_cases"] = 1
        return FakeSteps(bad)

    result = EvolutionSearch(camp, settings, Agent(), factory).run()
    assert not camp.is_complete()
    assert result["status"] == "candidate budget exhausted"
    assert camp.candidates()[0]["state"] == "failed"
    assert camp.candidates()[0]["score"] is None


def test_cycle_budget_prevents_target_confirmation(tmp_path):
    from dataclasses import replace

    camp, settings = setup(tmp_path, target=75, max_candidates=1)
    camp = Campaign(tmp_path / "other", replace(camp.config, max_cycles=1))
    calls = []

    def factory(cid):
        calls.append(cid)
        return FakeSteps(valid_report(camp.config))

    result = EvolutionSearch(camp, settings, Agent(), factory).run()
    assert result["status"] == "cycle budget exhausted"
    assert len(calls) == 1 and not camp.is_complete()


def test_codex_budget_stops_before_extra_branch(tmp_path):
    from dataclasses import replace

    camp, settings = setup(tmp_path)
    settings = replace(
        settings,
        max_codex_tokens=6,
        planned_role_tokens={k: 2 for k in settings.planned_role_tokens},
    )
    agent = Agent()
    result = EvolutionSearch(
        camp, settings, agent, lambda cid: FakeSteps(valid_report(camp.config))
    ).run()
    assert result["status"] == "Codex usage budget exhausted"
    assert len(result["branches"]) == 1
    assert agent.calls == ["performance", "hypothesis", "candidate"]


def test_codex_budget_exhausted_by_analysis_stops_normally(tmp_path):
    from dataclasses import replace

    camp, settings = setup(tmp_path)
    settings = replace(
        settings,
        max_codex_tokens=2,
        planned_role_tokens={k: 2 for k in settings.planned_role_tokens},
    )
    agent = Agent()
    result = EvolutionSearch(
        camp, settings, agent, lambda cid: FakeSteps(valid_report(camp.config))
    ).run()
    assert result["status"] == "Codex usage budget exhausted"
    assert result["tokens"] == 2
    assert result["branches"] == []
    assert agent.calls == ["performance"]
    assert len(camp.candidates()) == 1


def test_planned_role_budget_rejects_boundary_before_call(tmp_path):
    from dataclasses import replace

    camp, settings = setup(tmp_path)
    settings = replace(
        settings,
        max_codex_tokens=5,
        planned_role_tokens={k: 6 for k in settings.planned_role_tokens},
    )
    agent = Agent()
    result = EvolutionSearch(
        camp, settings, agent, lambda cid: FakeSteps(valid_report(camp.config))
    ).run()
    assert (
        result["status"] == "planned role budget does not fit remaining Codex allowance"
    )
    assert agent.calls == [] and result["tokens"] == 0


def test_cached_and_uncached_usage_and_soft_overshoot(tmp_path):
    from dataclasses import replace

    camp, settings = setup(tmp_path)
    settings = replace(
        settings,
        max_codex_tokens=3,
        planned_role_tokens={k: 2 for k in settings.planned_role_tokens},
    )

    class ExpensiveAgent(Agent):
        def role(self, name, workspace, payload):
            output, logdir = super().role(name, workspace, payload)
            output["usage"] = {
                "input_tokens": 4,
                "cached_input_tokens": 3,
                "output_tokens": 1,
            }
            return output, logdir

    agent = ExpensiveAgent()
    result = EvolutionSearch(
        camp, settings, agent, lambda cid: FakeSteps(valid_report(camp.config))
    ).run()
    assert agent.calls == ["performance"]
    assert (
        result["tokens"],
        result["cached_input_tokens"],
        result["uncached_input_tokens"],
        result["output_tokens"],
        result["possible_overshoot_tokens"],
    ) == (5, 3, 1, 1, 2)
    assert result["roles"][0]["usage"]["uncached_input_tokens"] == 1
    assert "usage" not in result["roles"][0]["output"]


def test_role_call_limit_stops_before_second_role(tmp_path):
    from dataclasses import replace

    camp, settings = setup(tmp_path)
    settings = replace(settings, max_role_calls=1)
    agent = Agent()
    result = EvolutionSearch(
        camp, settings, agent, lambda cid: FakeSteps(valid_report(camp.config))
    ).run()
    assert result["status"] == "role call budget exhausted"
    assert result["role_calls_started"] == 1 and agent.calls == ["performance"]


def test_near_tie_requires_repeated_disjoint_ranges():
    assert classify_close([79.5066], [79.6557]) == "unconfirmed_near_tie"
    assert classify_close([79.5066, 79.60], [79.6557, 79.62]) == "unconfirmed_near_tie"
    assert (
        classify_close([79.5066, 79.60, 79.55], [79.6557, 79.62, 79.65])
        == "confirmed_gain"
    )
    assert (
        classify_close([79.5066, 79.70, 79.55], [79.6557, 79.62, 79.66])
        == "unresolved_variation"
    )
    assert classify_close([79.5066], [80.5]) == "outside_near_tie_band"


def test_case_priority_uses_equal_score_weight_and_valid_report(tmp_path):
    camp, _ = setup(tmp_path)
    report = valid_report(camp.config)
    cases = report["operators"][0]["cases"]
    cases[0]["elapsed_us"] = 150
    cases[0]["perf_score"] = 50 / 150
    report["operators"][0]["performance_score"] = (
        50 * sum(c["perf_score"] for c in cases) / len(cases)
    )
    score = 50 + report["operators"][0]["performance_score"]
    report["operators"][0]["score"] = report["overall_score"] = report["summary"][
        "overall_score"
    ] = score
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report))
    priorities = case_priorities(path, camp.config)
    assert priorities[0]["case_id"] == "level1/exp_1"
    assert priorities[0]["score_headroom"] == pytest.approx(25 * (1 - 1 / 3))
    assert priorities[0]["gain_at_baseline_us"] == pytest.approx(25 * (0.5 - 1 / 3))


def test_official_evidence_has_all_cases_and_numeric_proposal_opportunity(tmp_path):
    from dataclasses import replace
    import hashlib

    camp, _ = setup(tmp_path)
    path = Path(camp.config.bench_checkout) / "tasks/level1/exp/cases.yaml"
    contents = (
        "cases:\n- operator: Exp\n  case_id: 1\n  input_shape: [[1024, 1024]]\n"
        "  dtype: [float16]\n- operator: Exp\n  case_id: 2\n"
        "  input_shape: [[2048, 2048]]\n  dtype: [float32]\n"
    )
    path.write_bytes(contents.encode())
    hashes = {
        **camp.config.task_hashes,
        "cases.yaml": hashlib.sha256(contents.encode()).hexdigest(),
    }
    cfg = replace(camp.config, task_hashes=hashes)
    report = tmp_path / "report.json"
    report.write_text(json.dumps(valid_report(cfg)))
    evidence = official_evidence(report, cfg, device_name="Ascend910B4")
    assert {case["case_id"] for case in evidence["all_cases"]} == set(cfg.case_ids)
    assert evidence["all_cases"][0]["minimum_input_output_bytes"] == 2 * 1024 * 1024 * 2
    assert evidence["score_anchor"]["exact_device_metadata_present"] is False
    metadata = Path(cfg.bench_checkout) / "tasks/metadata"
    metadata.mkdir()
    (metadata / "910b2.json").write_text("{}")
    assert (
        official_evidence(report, cfg, device_name="Ascend910B2")["score_anchor"][
            "exact_device_metadata_present"
        ]
        is True
    )
    opportunity = affected_opportunity(evidence, ["level1/exp_1"])
    assert opportunity["gain_to_modeled_hw_anchor_points"] == pytest.approx(12.5)
    assert opportunity["remaining_gap_after_anchor_points"] == pytest.approx(2.5)
    assert opportunity["beyond_anchor_or_other_cases_required"] is True


def test_near_tie_repeats_full_evaluations_and_records_variation(tmp_path):
    camp, settings = setup(tmp_path, max_candidates=2)
    calls = []

    def factory(cid):
        calls.append(cid)
        return FakeSteps(
            report_with_score(
                camp.config, (100, 99.5, 99.4, 100, 100, 99.3)[len(calls) - 1]
            )
        )

    result = EvolutionSearch(camp, settings, Agent(), factory).run()
    assert len(calls) == 6
    assert [c["cycles"] for c in camp.candidates()] == [3, 3]
    tie = result["near_ties"][0]
    assert tie["classification"] == "confirmed_gain"
    assert tie["candidate_range"] > 0
    assert len(result["measurements"]) == 6


def test_pool_rejects_low_score_even_when_all_cases_pass(tmp_path):
    camp, settings = setup(tmp_path, max_candidates=4)
    calls = []

    def factory(cid):
        calls.append(cid)
        return FakeSteps(
            report_with_score(camp.config, (100, 90, 125, 110)[len(calls) - 1])
        )

    result = EvolutionSearch(camp, settings, Agent(), factory).run()
    assert [b["decision"] for b in result["branches"]] == [
        "retained by official score",
        "rejected: below pool cutoff",
        "retained by official score",
    ]
    assert camp.candidates()[2]["state"] == "succeeded"
    assert camp.candidates()[2]["score"] < camp.candidates()[0]["score"]


def _cross_worker(root, cfg, active, overlap, ready):
    class Steps:
        @staticmethod
        def install(snapshot):
            with active.get_lock():
                active.value += 1
                if active.value > 1:
                    overlap.value = 1
            ready.set()
            time.sleep(0.4)

        @staticmethod
        def evaluate(snapshot, path):
            path.write_text(json.dumps(valid_report(cfg)))
            with active.get_lock():
                active.value -= 1

        def build(self, snapshot):
            pass

    Campaign(root, cfg).run_next(Steps())


@pytest.mark.skipif(
    sys.platform != "linux", reason="requires Linux process groups and file locks"
)
def test_host_lock_excludes_separate_campaign_roots(tmp_path):
    cfg = source_fixture(tmp_path)
    source = tmp_path / "source"
    source.mkdir()
    (source / "kernel.cpp").write_text("x")
    a = Campaign(tmp_path / "a", cfg)
    b = Campaign(tmp_path / "b", cfg)
    a.submit(source)
    b.submit(source)
    ctx = mp.get_context("fork")
    active, overlap, ready = ctx.Value("i", 0), ctx.Value("i", 0), ctx.Event()
    p = ctx.Process(target=_cross_worker, args=(a.root, cfg, active, overlap, ready))
    q = ctx.Process(target=_cross_worker, args=(b.root, cfg, active, overlap, ready))
    p.start()
    assert ready.wait(5)
    q.start()
    q.join(5)
    p.join(5)
    assert (p.exitcode, q.exitcode, overlap.value) == (0, 0, 0)
    assert b.candidates()[0]["state"] == "queued"


@pytest.mark.skipif(
    sys.platform != "linux", reason="requires Linux process groups and file locks"
)
def test_dead_worker_blocks_other_root_until_owner_recovers(tmp_path):
    cfg = source_fixture(tmp_path)
    source = tmp_path / "source"
    source.mkdir()
    (source / "kernel.cpp").write_text("x")
    a = Campaign(tmp_path / "a", cfg)
    b = Campaign(tmp_path / "b", cfg)
    a.submit(source)
    b.submit(source)
    worker = start_slow_install_worker(a.root, cfg, tmp_path)
    os.kill(worker.pid, signal.SIGKILL)
    worker.join(5)
    with pytest.raises(DirtyEnvironment, match="host installation marker"):
        b.run_next(FakeSteps(valid_report(cfg)))
    assert a.recover_process(confirm_external_children_stopped=True)
    b.run_next(FakeSteps(valid_report(cfg)))
    assert b.candidates()[0]["state"] == "succeeded"
