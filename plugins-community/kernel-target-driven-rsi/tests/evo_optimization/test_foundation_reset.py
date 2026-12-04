# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

import json
import hashlib
from dataclasses import replace
from pathlib import Path
import pytest
from test_foundation import source_fixture, valid_report, FakeSteps
from campaign_foundation.foundation import (
    prepare_fresh_source,
    verify_generated,
    validate_architecture,
    sealed_contract,
    computational_files,
)
from campaign_foundation.search import EvolutionSearch, SearchConfig
from campaign_foundation.state import Campaign, _digest

FILES = (
    "op_kernel/bench_exp_kernel.cpp",
    "op_kernel/bench_exp_tiling_data.h",
    "op_host/bench_exp_tiling.cpp",
    "op_api/bench_exp.cpp",
)
FIXED = (
    "op_host/bench_exp_def.cpp",
    "op_api/aclnn_bench_exp.cpp",
    "op_plugin/bench_exp_plugin.cpp",
)


def setup(tmp_path):
    cfg = replace(source_fixture(tmp_path), max_candidates=2, max_cycles=6)
    source = tmp_path / "saved"
    for rel in FILES + FIXED:
        f = source / "csrc/ops/bench_exp" / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("parent " + rel)
    camp = Campaign(tmp_path / "new", cfg)
    settings = SearchConfig(
        str(source),
        _digest(source),
        "saved",
        foundation_enabled=True,
        simulator_required=False,
        search_mode="foundation_only",
        planned_role_tokens={
            "performance": 2,
            "hypothesis": 2,
            "candidate": 2,
            "diagnosis": 2,
            "architecture": 2,
            "foundation": 2,
        },
        max_elapsed_s=60,
        max_role_calls=3,
    )
    return camp, settings, source


def decision(parent):
    return {
        "parent_candidate": parent,
        "kind": "foundation",
        "change_type": "dataflow",
        "affected_computational_files": [
            "csrc/ops/bench_exp/op_kernel/bench_exp_kernel.cpp",
            "csrc/ops/bench_exp/op_host/bench_exp_tiling.cpp",
        ],
        "architectural_change": "different dataflow",
        "affected_case_classes": ["large contiguous"],
        "host_tiling_changes": "change tile",
        "kernel_changes": "change math flow",
        "launch_changes": "update launch",
        "expected_mechanism": "reduce passes",
        "risks": "precision",
        "falsification_condition": "full score fails to improve",
        "supporting_evidence": "case gap; no profile",
    }


class Agent:
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    def role(self, name, workspace, payload):
        self.calls.append((name, workspace, payload))
        if name == "architecture":
            result = decision(payload["parent"])
        elif name == "foundation":
            assert not any(
                (workspace / p).exists()
                for p in payload["file_boundary"]["regenerated_files"]
            )
            assert "double-buffered branch" not in json.dumps(payload)
            for p in payload["file_boundary"]["regenerated_files"]:
                f = workspace / p
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text("new " + p)
            if self.fail:
                (workspace / "csrc/ops/bench_exp/op_host/bench_exp_def.cpp").write_text(
                    "bad"
                )
            result = {
                "regenerated_files": payload["file_boundary"]["regenerated_files"]
            }
        else:
            result = {"summary": name}
        result["usage"] = {"input_tokens": 1, "output_tokens": 1}
        return result, workspace


def test_decision_and_complete_path_boundary(tmp_path):
    camp, settings, source = setup(tmp_path)
    (source / "handoff.json").write_text("prior agent output")
    with pytest.raises(ValueError):
        validate_architecture({**decision("a"), "kernel_changes": ""}, "a")
    target = tmp_path / "fresh"
    boundary = prepare_fresh_source(source, target, "Exp")
    assert not (target / "handoff.json").exists()
    assert "handoff.json" not in boundary["fixed_sha256"]
    assert len(boundary["regenerated_files"]) == len(FILES)
    assert not any((target / p).exists() for p in boundary["regenerated_files"])
    for p in boundary["regenerated_files"]:
        (target / p).write_text("generated")
    assert verify_generated(target, boundary) == _digest(target)
    (target / "csrc/ops/bench_exp/op_api/aclnn_bench_exp.cpp").write_text("mutated")
    with pytest.raises(ValueError, match="fixed scaffold"):
        verify_generated(target, boundary)


def test_manifest_selects_nonstandard_computational_files(tmp_path):
    source = tmp_path / "source"
    root = source / "csrc/ops/bench_exp"
    files = ["op_kernel/device.asc", "op_host/launch_tiling.cpp", "op_api/launch.cpp"]
    for name in files + ["op_api/aclnn_bench_exp.cpp"]:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)
    (root / "foundation_files.json").write_text(
        json.dumps(
            {"regenerated_files": [f"csrc/ops/bench_exp/{name}" for name in files]}
        )
    )
    assert len(computational_files(source, "Exp")) == 3
    target = tmp_path / "fresh"
    boundary = prepare_fresh_source(source, target, "Exp")
    assert len(boundary["regenerated_files"]) == 3
    assert (target / "csrc/ops/bench_exp/op_api/aclnn_bench_exp.cpp").is_file()


def test_foundation_proposal_slot_uses_fresh_boundary(tmp_path):
    camp, settings, _ = setup(tmp_path)
    settings = replace(settings, proposals_per_round=2)

    class SlotAgent(Agent):
        def role(self, name, workspace, payload):
            if name == "hypothesis":
                self.calls.append((name, workspace, payload))
                return (
                    {
                        **payload["proposal_contract"],
                        "decision": "go",
                        "proposed_change": "different dataflow",
                        "supporting_evidence": "case gap",
                        "falsification_condition": "full score does not improve",
                        "expected_mechanism": "fewer passes",
                        "expected_affected_cases": ["level1/exp_1"],
                        "scope": "foundation",
                        "architecture": decision(payload["parent"]),
                        "usage": {"input_tokens": 1, "output_tokens": 1},
                    },
                    workspace,
                )
            return super().role(name, workspace, payload)

    result = EvolutionSearch(
        camp, settings, SlotAgent(), lambda _: FakeSteps(valid_report(camp.config))
    ).run()
    branch = result["branches"][0]
    assert branch["scope"] == "foundation"
    assert branch["candidate"] == result["proposal_rounds"][0]["slots"][0]["candidate"]


def test_repair_legacy_handoff_seal_reuses_committed_foundation(tmp_path):
    camp, settings, _ = setup(tmp_path)
    search = EvolutionSearch(
        camp, settings, Agent(), lambda cid: FakeSteps(valid_report(camp.config))
    )
    search.evaluate_baseline()
    parent = camp.candidates()[0]
    workspace = search.root / "branches/001"
    workspace.mkdir(parents=True)
    fresh = workspace / "source"
    boundary = prepare_fresh_source(Path(parent["snapshot"]), fresh, "Exp")
    for rel in boundary["regenerated_files"]:
        file = fresh / rel
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("generated")
    boundary["fixed_sha256"]["handoff.json"] = hashlib.sha256(b"old").hexdigest()
    architecture = decision(parent["id"])
    search.data["branches"].append(
        {
            "kind": "foundation",
            "parent": parent["id"],
            "architecture": architecture,
            "workspace": str(workspace),
            "agent_context": str(fresh),
            "boundary": boundary,
            "status": "failed_before_evaluation",
            "error": "foundation agent changed fixed scaffold: handoff.json",
        }
    )
    search.data["roles"].append(
        {
            "role": "foundation",
            "input_hash": "committed",
            "prompt": {
                "selected_architecture": architecture,
                "file_boundary": boundary,
            },
        }
    )
    search.save_state()
    assert search.repair_handoff_artifact() == _digest(fresh)
    assert search.data["branches"][0]["status"] == "generating"
    assert search.data["repairs"][-1]["foundation_input_hash"] == "committed"


def test_sealed_contract_preserves_crlf_csv_hash(tmp_path):
    camp, settings, source = setup(tmp_path)
    csv_path = (
        Path(camp.config.bench_checkout) / "tasks" / camp.config.rel_path / "cases.csv"
    )
    csv_path.write_bytes(b"operator,case_id\r\nExp,1\r\nExp,2\r\n")
    cfg = replace(
        camp.config,
        task_hashes={
            **camp.config.task_hashes,
            "cases.csv": hashlib.sha256(csv_path.read_bytes()).hexdigest(),
        },
    )
    assert "\r\n" in sealed_contract(cfg)["task_files"]["cases.csv"]


def test_fresh_handoff_and_branch_provenance(tmp_path):
    camp, settings, source = setup(tmp_path)
    agent = Agent()
    result = EvolutionSearch(
        camp, settings, agent, lambda cid: FakeSteps(valid_report(camp.config))
    ).run()
    branch = result["branches"][0]
    assert branch["parent"] == result["baseline"]["candidate"]
    assert branch["kind"] == "foundation" and branch["status"] == "submitted"
    assert branch["sha256"] == _digest(Path(branch["source"]))
    assert [x[0] for x in agent.calls] == ["performance", "architecture", "foundation"]
    context = agent.calls[-1][2]
    assert context["sealed_contract"]["task_files"]["golden.py"] == "golden.py"
    assert "Exp,1" in context["sealed_contract"]["task_files"]["cases.csv"]
    assert (
        context["selected_architecture"]["architectural_change"] == "different dataflow"
    )
    assert camp.candidates()[0]["sha256"] == settings.baseline_sha256


def test_local_architecture_stops_without_candidate(tmp_path):
    camp, settings, source = setup(tmp_path)

    class LocalAgent(Agent):
        def role(self, name, workspace, payload):
            if name == "architecture":
                self.calls.append((name, workspace, payload))
                return {
                    **decision(payload["parent"]),
                    "kind": "local",
                    "usage": {"input_tokens": 1, "output_tokens": 1},
                }, workspace
            return super().role(name, workspace, payload)

    agent = LocalAgent()
    result = EvolutionSearch(
        camp, settings, agent, lambda cid: FakeSteps(valid_report(camp.config))
    ).run()
    assert result["status"] == "local decision out of scope for foundation_only"
    assert len(camp.candidates()) == 1
    assert [call[0] for call in agent.calls] == ["performance", "architecture"]


def test_general_architecture_local_continues_to_candidate(tmp_path):
    camp, settings, _ = setup(tmp_path)
    settings = replace(
        settings,
        search_mode="general",
        max_role_calls=4,
        search_brief="do local identity shortcut",
    )

    class LocalAgent(Agent):
        def role(self, name, workspace, payload):
            if name == "architecture":
                self.calls.append((name, workspace, payload))
                result = {**decision(payload["parent"]), "kind": "local"}
            elif name == "hypothesis":
                self.calls.append((name, workspace, payload))
                result = {
                    "parent_candidate": payload["parent"],
                    "proposed_change": "identity shortcut",
                    "expected_affected_cases": ["level1/exp_1"],
                    "supporting_evidence": "zero shift in task",
                    "falsification_condition": "full score does not improve",
                }
            elif name == "candidate":
                self.calls.append((name, workspace, payload))
                (
                    workspace / "csrc/ops/bench_exp/op_kernel/bench_exp_kernel.cpp"
                ).write_text("local change")
                (workspace / "handoff.json").write_text("{}")
                result = {"summary": "changed source"}
            else:
                return super().role(name, workspace, payload)
            result["usage"] = {"input_tokens": 1, "output_tokens": 1}
            return result, workspace

    agent = LocalAgent()
    result = EvolutionSearch(
        camp, settings, agent, lambda cid: FakeSteps(valid_report(camp.config))
    ).run()
    assert len(camp.candidates()) == 2
    assert result["branches"][0]["kind"] == "local"
    assert not (Path(result["branches"][0]["source"]) / "handoff.json").exists()
    assert [x[0] for x in agent.calls] == [
        "performance",
        "architecture",
        "hypothesis",
        "candidate",
    ]
    assert result["branches"][0]["hypothesis"]["source_decision"] == "architecture"
    assert all(
        call[2].get("search_brief") == settings.search_brief
        for call in agent.calls
        if call[0] in ("performance", "hypothesis", "candidate")
    )


def test_general_architecture_can_evolve_from_best_measured_parent(tmp_path):
    from test_search import report_with_score

    camp, settings, _ = setup(tmp_path)
    camp = Campaign(
        tmp_path / "multi", replace(camp.config, max_candidates=3, max_cycles=8)
    )
    settings = replace(
        settings,
        search_mode="general",
        parent_policy="best",
        max_role_calls=8,
        near_tie_points=0.0,
    )

    class LocalAgent(Agent):
        def role(self, name, workspace, payload):
            self.calls.append((name, workspace, payload))
            if name == "architecture":
                result = {**decision(payload["parent"]), "kind": "local"}
            elif name == "hypothesis":
                result = {
                    "parent_candidate": payload["parent"],
                    "proposed_change": "new tile",
                    "expected_affected_cases": ["level1/exp_1"],
                    "supporting_evidence": "measured score gap",
                    "falsification_condition": "full score does not improve",
                }
            elif name == "candidate":
                kernel = workspace / "csrc/ops/bench_exp/op_kernel/bench_exp_kernel.cpp"
                kernel.write_text(kernel.read_text() + " changed")
                result = {"summary": "changed source"}
            else:
                result = {"summary": name}
            result["usage"] = {"input_tokens": 1, "output_tokens": 1}
            return result, workspace

    runs = []

    def steps(_):
        runs.append(None)
        return FakeSteps(report_with_score(camp.config, (100, 95, 90)[len(runs) - 1]))

    result = EvolutionSearch(camp, settings, LocalAgent(), steps).run()
    assert len(result["branches"]) == 2
    assert result["branches"][1]["parent"] == result["branches"][0]["candidate"]


def test_fixed_aclnn_api_decision_is_recorded_as_local(tmp_path):
    camp, settings, source = setup(tmp_path)
    settings = replace(settings, search_mode="general")
    search = EvolutionSearch(camp, settings, Agent())
    raw = {
        **decision("parent"),
        "kind": "foundation",
        "affected_case_classes": "large contiguous",
        "affected_computational_files": [
            "csrc/ops/bench_exp/op_api/aclnn_bench_exp.cpp",
            "csrc/ops/bench_exp/op_api/bench_exp.cpp",
        ],
        "kernel_changes": "None; preserve the existing kernel",
        "host_tiling_changes": "None; preserve the existing tiling",
    }
    raw.pop("architectural_change")
    raw["experiment"] = "Use a guarded API output path"
    normalized = search.normalize_architecture(raw, source, "parent")
    assert normalized["kind"] == "local"
    assert normalized["architectural_change"] == raw["experiment"]
    assert normalized["affected_case_classes"] == ["large contiguous"]
    assert search.data["architecture_adaptations"][0]["raw"] == raw
    assert search.normalize_architecture(raw, source, "parent") == normalized
    assert len(search.data["architecture_adaptations"]) == 1


def test_parent_device_code_dependency_routes_to_local(tmp_path):
    camp, settings, source = setup(tmp_path)
    settings = replace(settings, search_mode="general")
    search = EvolutionSearch(camp, settings, Agent())
    raw = {
        **decision("parent"),
        "architectural_change": "Inspect exact-parent generated device code before preserving its tile loop.",
    }
    normalized = search.normalize_architecture(raw, source, "parent")
    assert normalized["kind"] == "local"
    assert search.data["architecture_adaptations"][0]["raw"] == raw


def test_local_handoff_aliases_preserve_explicit_evidence(tmp_path):
    camp, settings, source = setup(tmp_path)
    settings = replace(settings, search_mode="general")
    search = EvolutionSearch(camp, settings, Agent())
    raw = {
        "parent_candidate": "parent",
        "kind": "local",
        "experiment": "dispatch outside tile loop",
        "expected_affected_cases": ["level1/exp_4"],
        "supporting_evidence": [
            "Potential reduction in repeated predicate overhead is an inference."
        ],
        "risks": ["code growth"],
        "falsification_condition": "no full score gain",
    }
    normalized = search.normalize_architecture(raw, source, "parent")
    assert normalized["architectural_change"] == raw["experiment"]
    assert normalized["affected_case_classes"] == raw["expected_affected_cases"]
    assert normalized["expected_mechanism"] == raw["supporting_evidence"][0]
    assert validate_architecture(normalized, "parent")["kind"] == "local"


def test_proposed_change_alias_preserves_local_decision(tmp_path):
    camp, settings, source = setup(tmp_path)
    settings = replace(settings, search_mode="general")
    search = EvolutionSearch(camp, settings, Agent())
    raw = {
        "parent_candidate": "parent",
        "kind": "local",
        "proposed_change": "unroll two sequential tiles",
        "expected_affected_cases": ["level1/exp_4"],
        "expected_mechanism": "Possible scalar loop control reduction",
        "supporting_evidence": ["source has a tile loop"],
        "risks": ["larger code"],
        "falsification_condition": "no paired score gain",
    }
    normalized = search.normalize_architecture(raw, source, "parent")
    assert normalized["architectural_change"] == raw["proposed_change"]
    assert normalized["affected_case_classes"] == raw["expected_affected_cases"]
    assert validate_architecture(normalized, "parent")["kind"] == "local"


def test_failure_preserves_baseline_and_records_branch(tmp_path):
    camp, settings, source = setup(tmp_path)
    search = EvolutionSearch(
        camp,
        settings,
        Agent(fail=True),
        lambda cid: FakeSteps(valid_report(camp.config)),
    )
    with pytest.raises(ValueError, match="fixed scaffold"):
        search.run()
    assert len(camp.candidates()) == 1
    assert camp.candidates()[0]["sha256"] == settings.baseline_sha256
    assert search.data["branches"][0]["status"] == "failed_before_evaluation"


def test_failed_full_evaluation_keeps_immutable_branch_and_baseline(tmp_path):
    camp, settings, source = setup(tmp_path)
    bad = valid_report(camp.config)
    bad["passed_cases"] = 0
    calls = []

    def factory(cid):
        calls.append(cid)
        return FakeSteps(valid_report(camp.config) if len(calls) == 1 else bad)

    result = EvolutionSearch(camp, settings, Agent(), factory).run()
    branch = result["branches"][0]
    rows = camp.candidates()
    assert rows[0]["sha256"] == settings.baseline_sha256
    assert rows[1]["state"] == "failed"
    assert branch["source"] == rows[1]["snapshot"]
    assert branch["sha256"] == _digest(Path(rows[1]["snapshot"]))
    assert branch["build_and_evaluation"]["state"] == "failed"


def test_failed_foundation_evaluation_runs_diagnosis_at_candidate_limit(tmp_path):
    camp, settings, _ = setup(tmp_path)
    settings = replace(settings, max_role_calls=4, max_codex_tokens=0)
    bad = valid_report(camp.config)
    bad["passed_cases"] = 0
    calls = []

    def factory(_):
        calls.append(None)
        return FakeSteps(valid_report(camp.config) if len(calls) == 1 else bad)

    agent = Agent()
    result = EvolutionSearch(camp, settings, agent, factory).run()
    assert (
        result["status"] == "role call budget exhausted"
        or result["status"] == "candidate budget exhausted"
    )
    assert result["branches"][0]["diagnosis"]["summary"] == "diagnosis"
    assert [call[0] for call in agent.calls][-1] == "diagnosis"


def test_foundation_only_rejects_misclassified_identity_shortcut(tmp_path):
    camp, settings, _ = setup(tmp_path)

    class IdentityAgent(Agent):
        def role(self, name, workspace, payload):
            if name == "architecture":
                self.calls.append((name, workspace, payload))
                result = {
                    **decision(payload["parent"]),
                    "architectural_change": "omit exact identity scale and shift arithmetic",
                }
                result["usage"] = {"input_tokens": 1, "output_tokens": 1}
                return result, workspace
            return super().role(name, workspace, payload)

    agent = IdentityAgent()
    with pytest.raises(ValueError, match="identity-attribute"):
        EvolutionSearch(
            camp, settings, agent, lambda cid: FakeSteps(valid_report(camp.config))
        ).run()
    assert [x[0] for x in agent.calls] == ["performance", "architecture"]
    assert len(camp.candidates()) == 1


def test_foundation_only_reasoned_no_go(tmp_path):
    camp, settings, _ = setup(tmp_path)

    class NoGoAgent(Agent):
        def role(self, name, workspace, payload):
            if name == "architecture":
                self.calls.append((name, workspace, payload))
                return {
                    "parent_candidate": payload["parent"],
                    "kind": "no_go",
                    "reason": "Timing report does not identify a coherent dataflow change",
                    "usage": {"input_tokens": 1, "output_tokens": 1},
                }, workspace
            return super().role(name, workspace, payload)

    agent = NoGoAgent()
    result = EvolutionSearch(
        camp, settings, agent, lambda cid: FakeSteps(valid_report(camp.config))
    ).run()
    assert result["status"].startswith("no_go: ")
    assert [x[0] for x in agent.calls] == ["performance", "architecture"]
    with pytest.raises(ValueError, match="requires a reason"):
        validate_architecture({"parent_candidate": "p", "kind": "no_go"}, "p")


@pytest.mark.parametrize("crash_after", ["performance", "architecture", "foundation"])
def test_resume_reuses_committed_roles(tmp_path, crash_after):
    camp, settings, _ = setup(tmp_path)
    agent = Agent()

    def factory(cid):
        return FakeSteps(valid_report(camp.config))

    search = EvolutionSearch(camp, settings, agent, factory)
    original = search.run_role

    def crash(name, workspace, payload):
        output = original(name, workspace, payload)
        if name == crash_after:
            raise RuntimeError("unrelated harness fault")
        return output

    search.run_role = crash
    with pytest.raises(RuntimeError, match="unrelated harness fault"):
        search.run()
    committed = len(search.data["roles"])
    assert (
        committed == {"performance": 1, "architecture": 2, "foundation": 3}[crash_after]
    )
    assert all(r.get("input_hash") for r in search.data["roles"])
    resumed = EvolutionSearch(camp, settings, agent, factory).run()
    assert resumed["branches"][0]["status"] == "submitted"
    assert [x[0] for x in agent.calls] == ["performance", "architecture", "foundation"]
    assert resumed["role_calls_started"] == 3


def test_foundation_sequence_reservation_before_call(tmp_path):
    camp, settings, _ = setup(tmp_path)
    settings = replace(settings, max_codex_tokens=5)
    agent = Agent()
    result = EvolutionSearch(
        camp, settings, agent, lambda cid: FakeSteps(valid_report(camp.config))
    ).run()
    assert (
        result["status"]
        == "planned foundation sequence does not fit remaining Codex allowance"
    )
    assert agent.calls == []


def test_explicit_monotonic_token_budget_amendment(tmp_path):
    camp, settings, _ = setup(tmp_path)
    EvolutionSearch(camp, settings, Agent())
    larger = replace(settings, max_codex_tokens=settings.max_codex_tokens + 100000)
    with pytest.raises(ValueError, match="explicit reason"):
        EvolutionSearch(camp, larger, Agent())
    resumed = EvolutionSearch(
        camp, larger, Agent(), amend_token_budget_reason="observed role usage"
    )
    assert (
        resumed.data["budget_amendments"][-1]["old_max_codex_tokens"]
        == settings.max_codex_tokens
    )
    assert (
        resumed.data["budget_amendments"][-1]["new_max_codex_tokens"]
        == larger.max_codex_tokens
    )
    assert resumed.data["budget_amendments"][-1]["reason"] == "observed role usage"
    with pytest.raises(ValueError, match="explicit reason"):
        EvolutionSearch(
            camp,
            replace(larger, max_codex_tokens=larger.max_codex_tokens - 1),
            Agent(),
            amend_token_budget_reason="decrease",
        )


def test_existing_campaign_can_disable_token_cap_with_audit_reason(tmp_path):
    camp, settings, _ = setup(tmp_path)
    EvolutionSearch(camp, settings, Agent())
    unlimited = replace(settings, max_codex_tokens=0)
    with pytest.raises(ValueError, match="explicit reason"):
        EvolutionSearch(camp, unlimited, Agent())
    resumed = EvolutionSearch(
        camp,
        unlimited,
        Agent(),
        amend_token_budget_reason="Use evaluation cycles as the search limit",
    )
    assert resumed.data["budget_amendments"][-1]["new_max_codex_tokens"] == 0
    assert resumed.data["token_limit_kind"].startswith("audit only")


def test_observed_stage7c_usage_leaves_implementation_reserve(tmp_path):
    camp, settings, _ = setup(tmp_path)
    settings = replace(
        settings,
        max_codex_tokens=750000,
        planned_role_tokens={
            **settings.planned_role_tokens,
            "performance": 135000,
            "architecture": 240000,
            "foundation": 300000,
        },
    )
    search = EvolutionSearch(camp, settings, Agent())
    search.data["tokens"] = 108985 + 201483
    assert search.role_budget("foundation") is None
    assert settings.max_codex_tokens - search.data["tokens"] == 439532
    search.data["tokens"] = 500000 - 189532
    search.settings = replace(settings, max_codex_tokens=500000)
    assert (
        search.role_budget("foundation")
        == "planned role budget does not fit remaining Codex allowance"
    )


def exploratory_settings(tmp_path, camp, settings):
    review = tmp_path / "stage7f-review.md"
    review.write_text(
        "Diagnostic timings only; pipe counters unavailable.\n"
        + settings.baseline_sha256
        + "\n"
        + camp.config.bench_commit
        + "\n"
        + camp.config.skills_commit
    )
    return replace(
        settings,
        search_mode="exploratory_foundation",
        profile_review=str(review),
        profile_sha256=hashlib.sha256(review.read_bytes()).hexdigest(),
    )


def test_general_search_receives_pinned_direct_profile(tmp_path):
    camp, settings, _ = setup(tmp_path)
    review = tmp_path / "direct-profile.md"
    review.write_text(
        "Direct profile with limitations\n"
        + settings.baseline_sha256
        + "\n"
        + camp.config.bench_commit
        + "\n"
        + camp.config.skills_commit
    )
    settings = replace(
        settings,
        search_mode="general",
        profile_review=str(review),
        profile_sha256=hashlib.sha256(review.read_bytes()).hexdigest(),
    )
    search = EvolutionSearch(
        camp, settings, Agent(), lambda cid: FakeSteps(valid_report(camp.config))
    )
    search.evaluate_baseline()
    parent = camp.candidates()[0]
    payload = search.architecture_payload(parent, [], {"summary": "analysis"})
    assert "Direct profile with limitations" in payload["profile_review"]
    assert payload["profile_sha256"] == settings.profile_sha256
    review.write_text("mutated")
    with pytest.raises(ValueError, match="pinned profile review changed"):
        search.profile_evidence()


class ExploratoryAgent(Agent):
    def role(self, name, workspace, payload):
        if name == "architecture":
            self.calls.append((name, workspace, payload))
            assert "pipe counters unavailable" in payload["profile_review"]
            priority_effects = {
                item["case_id"]: "possible tile schedule effect"
                for item in payload["case_priorities"][:3]
            }
            result = {
                **decision(payload["parent"]),
                "evidence_status": "inference",
                "measurement_limitations": "No per-pipe or per-core counters",
                "novelty_against_prior": "Replace serial tile organization, not copy/compute double buffering",
                "predicted_case_effects": priority_effects,
                "usage": {"input_tokens": 1, "output_tokens": 1},
            }
            return result, workspace
        return super().role(name, workspace, payload)


def test_exploratory_requires_honest_architecture_and_sealed_profile(tmp_path):
    camp, settings, _ = setup(tmp_path)
    settings = exploratory_settings(tmp_path, camp, settings)
    proposal = {
        **decision("p"),
        "evidence_status": "measured",
        "measurement_limitations": "No counters",
        "novelty_against_prior": "different tile schedule",
        "predicted_case_effects": "exp_4 exp_5 exp_9",
    }
    with pytest.raises(ValueError, match="inference"):
        validate_architecture(proposal, "p", exploratory=True)
    assert validate_architecture(
        {**proposal, "evidence_status": "inference"}, "p", exploratory=True
    )
    detailed = validate_architecture(
        {
            **proposal,
            "evidence_status": "inference",
            "change_type": "dtype-aware UB buffer lifetime and tile organization",
            "predicted_case_effects": {
                "level1/exp_4": "larger tile",
                "level1/exp_5": "possibly neutral",
                "level1/exp_9": "irregular BF16 path",
            },
        },
        "p",
        exploratory=True,
    )
    assert detailed["change_type"] == "dataflow"
    assert (
        detailed["change_type_detail"]
        == "dtype-aware UB buffer lifetime and tile organization"
    )
    Path(settings.profile_review).write_text("changed")
    with pytest.raises(ValueError, match="pinned profile review changed"):
        EvolutionSearch(
            camp,
            settings,
            ExploratoryAgent(),
            lambda cid: FakeSteps(valid_report(camp.config)),
        ).run()
    assert camp.candidates() == []


def test_exploratory_one_candidate_and_forced_paired_measurement(tmp_path):
    camp, settings, _ = setup(tmp_path)
    settings = exploratory_settings(tmp_path, camp, settings)
    agent = ExploratoryAgent()
    search = EvolutionSearch(
        camp, settings, agent, lambda cid: FakeSteps(valid_report(camp.config))
    )
    result = search.run()
    assert len(camp.candidates()) == 2
    assert sum(row["cycles"] for row in camp.candidates()) == 6
    assert result["near_ties"][0]["forced_exploratory_pairing"] is True
    assert result["near_ties"][0]["classification"] == "unresolved_variation"
    assert (
        result["branches"][0]["decision"] == "provisional: paired score ranges overlap"
    )
    assert len(result["measurements"]) == 6
    assert [x[0] for x in agent.calls] == ["performance", "architecture", "foundation"]
    result["near_ties"][0]["classification"] = "confirmed_regression"
    search.retain_candidates()
    assert (
        result["branches"][0]["decision"]
        == "rejected: confirmed regression in paired full evaluations"
    )


def test_paired_measurement_resumes_after_cycle_commits(tmp_path):
    camp, settings, _ = setup(tmp_path)
    settings = exploratory_settings(tmp_path, camp, settings)
    agent = ExploratoryAgent()
    search = EvolutionSearch(
        camp, settings, agent, lambda cid: FakeSteps(valid_report(camp.config))
    )
    original_run_next = camp.run_next
    interrupted = False

    def interrupt_after_commit(*args, **kwargs):
        nonlocal interrupted
        result = original_run_next(*args, **kwargs)
        if kwargs.get("remeasure_for") and not interrupted:
            interrupted = True
            raise RuntimeError("worker stopped after official report commit")
        return result

    camp.run_next = interrupt_after_commit
    with pytest.raises(RuntimeError, match="worker stopped"):
        search.run()
    assert sum(row["cycles"] for row in camp.candidates()) == 3
    assert search.data["pairing_plan"]["cursor"] == 0
    assert len(search.data["measurements"]) == 2

    camp.run_next = original_run_next
    resumed = EvolutionSearch(
        camp, settings, agent, lambda cid: FakeSteps(valid_report(camp.config))
    ).run()
    assert sum(row["cycles"] for row in camp.candidates()) == 6
    assert len(resumed["measurements"]) == 6
    assert len({m["report"] for m in resumed["measurements"]}) == 6
    assert resumed["pairing_plan"]["status"] == "complete"
    assert len(resumed["near_ties"]) == 1
    assert [x[0] for x in agent.calls] == ["performance", "architecture", "foundation"]
