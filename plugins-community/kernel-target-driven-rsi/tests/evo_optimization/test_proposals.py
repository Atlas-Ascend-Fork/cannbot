# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

import hashlib
import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest
from test_search import write_simulator_manifest
from campaign_foundation.actions import (
    admit_action,
    catalog_records,
    catalog_revision,
    semantic_key,
)
from campaign_foundation.mechanisms import (
    normalized_source_digest,
    pipe_signal,
    proposal_pipe_rank,
    static_conformance,
    ub_budget,
)
from campaign_foundation.proposals import (
    contract,
    validate_implementation,
    validate_proposal,
)
from campaign_foundation.search import EvolutionSearch
from campaign_foundation.state import _digest
from test_foundation import FakeSteps
from test_foundation_reset import (
    decision as foundation_decision,
)
from test_foundation_reset import (
    setup as setup_foundation,
)
from test_search import report_with_score, setup


def _tile_action_identity(camp, parent, revision):
    return {
        "schema_version": 1,
        "operator": camp.config.operator,
        "contract_sha256": camp.config.task_hashes["proto.yaml"],
        "bench_commit": camp.config.bench_commit,
        "soc": camp.config.soc,
        "cann_version": camp.config.cann_version,
        "parent_candidate": parent["id"],
        "parent_source_sha256": parent["sha256"],
        "catalog_revision": revision,
        "family_id": "tiles",
        "scope": "local",
        "change": {"path": "opt.tile", "from": 256, "to": 512},
    }


def _assert_blocked_and_invalid_actions(action, camp, parent, revision, families):
    blocked = admit_action(
        {
            **action,
            "preconditions": [
                {
                    "name": "UB legality",
                    "kind": "hardware_check",
                    "expected": True,
                    "ub_plan": {"buffers": [{"elements": 512, "element_bytes": 2}]},
                }
            ],
        },
        camp.config,
        parent,
        ["level1/exp_1"],
        revision,
        families,
    )
    assert blocked["status"] == "blocked"
    invalid = admit_action(
        {
            **action,
            "preconditions": [{"name": "vague UB check", "kind": "hardware_check"}],
        },
        camp.config,
        parent,
        ["level1/exp_1"],
        revision,
        families,
    )
    assert invalid["status"] == "invalid"


def _assert_action_values(action, camp, parent, revision, families):
    for old_value, bad_value in (
        ({"tile": 256}, {"tile": 512}),
        ([256], [512]),
        ("old", ""),
    ):
        with pytest.raises(ValueError, match="source-checkable scalar"):
            admit_action(
                {
                    **action,
                    "change": {"path": "opt.tile", "from": old_value, "to": bad_value},
                },
                camp.config,
                parent,
                ["level1/exp_1"],
                revision,
                families,
            )


def test_action_identity_admission_and_catalog_pin(tmp_path):
    catalog = tmp_path / "ideas"
    catalog.mkdir()
    family = catalog / "tiles.md"
    family.write_text("tile family")
    revision, families = catalog_revision(catalog)
    camp, _ = setup(tmp_path)
    parent = {"id": "parent", "sha256": "a" * 64}
    action = {
        **_tile_action_identity(camp, parent, revision),
        "preconditions": [
            {"name": "parent pin", "kind": "parent_source_sha256", "expected": "a" * 64}
        ],
    }
    first = admit_action(
        action, camp.config, parent, ["level1/exp_1"], revision, families
    )
    second = admit_action(
        {**action, "family_id": "custom"},
        camp.config,
        parent,
        ["level1/exp_1"],
        revision,
        families,
    )
    assert first["action_id"] == second["action_id"]
    assert first["trial_key"] == second["trial_key"]
    assert first["status"] == "available"
    with pytest.raises(ValueError, match="parent_source_sha256"):
        admit_action(
            {**action, "parent_source_sha256": "b" * 64},
            camp.config,
            parent,
            ["level1/exp_1"],
            revision,
            families,
        )
    _assert_blocked_and_invalid_actions(action, camp, parent, revision, families)
    _assert_action_values(action, camp, parent, revision, families)
    family.write_text("changed")
    assert catalog_revision(catalog)[0] != revision


def test_catalog_records_extract_guidance_and_keep_revision(tmp_path):
    catalog = tmp_path / "ideas"
    catalog.mkdir()
    (catalog / "tiles.md").write_text(
        "# Tiling\n\n**Mechanism.** Larger tiles amortize setup.\n\n"
        "**Possible actions.** Compare tile sizes.\n\n"
        "**Prerequisites and risks.** Check UB capacity.\n\n"
        "**Falsification.** Reject a full-suite regression.\n"
    )
    revision, records = catalog_records(catalog)
    assert revision == catalog_revision(catalog)[0]
    assert records[0]["family_id"] == "tiles"
    assert records[0]["mechanism"] == "Larger tiles amortize setup."
    assert records[0]["possible_actions"] == "Compare tile sizes."
    assert records[0]["prerequisites_and_risks"] == "Check UB capacity."
    assert records[0]["falsification"] == "Reject a full-suite regression."


def test_proposal_contract_rejects_wrong_parent_and_cases():
    expected = contract("r001-p1", {"id": "parent", "sha256": "a" * 64})
    raw = {
        **expected,
        "decision": "go",
        "proposed_change": "wider tile",
        "supporting_evidence": "profile",
        "falsification_condition": "score does not improve",
        "expected_mechanism": "fewer launches",
        "expected_affected_cases": ["case-1"],
    }
    assert validate_proposal(raw, expected, ("case-1",))["proposal_id"] == "r001-p1"
    with pytest.raises(ValueError, match="parent_sha256"):
        validate_proposal({**raw, "parent_sha256": "b" * 64}, expected, ("case-1",))
    with pytest.raises(ValueError, match="open case IDs"):
        validate_proposal(
            {**raw, "expected_affected_cases": ["unknown"]}, expected, ("case-1",)
        )
    with pytest.raises(ValueError, match="implementation proposal_id"):
        validate_implementation(
            {
                **expected,
                "proposal_id": "other",
                "decision": "implemented",
                "summary": "done",
            },
            expected,
        )


class ProposalAgent:
    def __init__(self):
        self.calls = []

    def role(self, name, workspace, payload):
        self.calls.append((name, payload))
        usage = {"input_tokens": 1, "output_tokens": 1}
        if name == "hypothesis":
            sealed = payload["proposal_contract"]
            return (
                {
                    **sealed,
                    "decision": "go",
                    "proposed_change": f"tile option {sealed['proposal_id']}",
                    "supporting_evidence": "parent report",
                    "falsification_condition": "full score does not improve",
                    "expected_mechanism": "less work",
                    "expected_affected_cases": ["level1/exp_1"],
                    "usage": usage,
                },
                workspace,
            )
        if name == "candidate":
            sealed = payload["implementation_contract"]
            (workspace / "csrc/ops/exp/op_kernel/exp_kernel.cpp").write_text(
                sealed["proposal_id"]
            )
            return (
                {
                    **sealed,
                    "decision": "implemented",
                    "summary": "changed kernel",
                    "usage": usage,
                },
                workspace,
            )
        return ({"summary": name, "usage": usage}, workspace)


def semantic_action(payload, path, decision, before, after, literal):
    return {
        **payload["action_identity"],
        "catalog_revision": payload["catalog_revision"],
        "family_id": "custom",
        "scope": payload["allowed_scopes"][0],
        "change": {"decision": decision, "from": before, "to": after},
        "source_checks": [{"path": path, "contains": literal, "present": True}],
    }


def test_semantic_action_identity_ignores_labels_and_predicted_cases(tmp_path):
    camp, settings = setup(tmp_path)
    parent = {
        "id": "parent",
        "sha256": settings.baseline_sha256,
        "snapshot": settings.baseline_source,
    }
    kernel = "csrc/ops/exp/op_kernel/exp_kernel.cpp"
    payload = {
        "action_identity": {
            "schema_version": 2,
            "operator": camp.config.operator,
            "contract_sha256": camp.config.task_hashes["proto.yaml"],
            "bench_commit": camp.config.bench_commit,
            "soc": camp.config.soc,
            "cann_version": camp.config.cann_version,
            "parent_candidate": parent["id"],
            "parent_source_sha256": parent["sha256"],
        },
        "catalog_revision": None,
        "allowed_scopes": ["local"],
    }
    first = semantic_action(payload, kernel, "tileSize", 256, 512, "tile = 512")
    paraphrase = semantic_action(
        payload,
        kernel,
        "UB factor",
        {"tile_elements": 256, "blockDim": 8},
        {"tile_elements": 512, "blockDim": 8},
        "kTile = 512",
    )
    protocol = {"eval_seed": 0, "perf_batch_cases": True}

    def admit(raw, candidate=None, cases=None, mode=None):
        return admit_action(
            raw,
            camp.config,
            parent if candidate is None else candidate,
            list(camp.config.case_ids if cases is None else cases),
            None,
            set(),
            axis="tiling",
            measurement_protocol=protocol if mode is None else mode,
        )

    action = admit(first)
    assert (
        admit(paraphrase, cases=camp.config.case_ids[:1])["trial_key"]
        == action["trial_key"]
    )
    scoped = {**first, "change": {**first["change"], "when": {"dtype": "float16"}}}
    assert admit(scoped)["trial_key"] != action["trial_key"]
    assert (
        admit(first, mode={**protocol, "perf_batch_cases": False})["trial_key"]
        != action["trial_key"]
    )
    other = {**parent, "id": "other", "sha256": "b" * 64}
    moved = admit(
        {**first, "parent_candidate": "other", "parent_source_sha256": other["sha256"]},
        other,
    )
    assert moved["action_id"] == action["action_id"]
    assert moved["trial_key"] != action["trial_key"]


def test_exp_transfer_extent_key_ignores_axis_and_dispatch_alias():
    tiling = {
        "decision": "tile_size",
        "from": {"transfer_tile_elements": 8192},
        "to": {"transfer_tile_elements": 16384},
        "when": {"element_size_bytes": 2},
    }
    buffering = {**tiling, "decision": "buffering", "when": {"input_element_bytes": 2}}
    other_dtype = {**tiling, "when": {"input_element_bytes": 4}}
    assert semantic_key({"change": tiling}) == semantic_key({"change": buffering})
    assert semantic_key({"change": tiling}) != semantic_key({"change": other_dtype})


def test_exp_compute_extent_source_duplicate_only_for_same_initializer(tmp_path):
    roots = [tmp_path / name for name in ("tiling", "dataflow", "different_extent")]
    for root, expression in zip(
        roots,
        (
            "(sizeof(T) == 2 ? 8192 : 4096)",
            "sizeof(T) == 2 ? 8192 : 4096",
            "sizeof(T) == 2 ? 8192 : 2048",
        ),
    ):
        root.mkdir()
        (root / "exp.h").write_text(
            f"    static constexpr int64_t kComputeChunkElements = {expression};\n"
        )
    assert _digest(roots[0]) != _digest(roots[1])
    assert normalized_source_digest(roots[0]) == normalized_source_digest(roots[1])
    assert normalized_source_digest(roots[0]) != normalized_source_digest(roots[2])


def test_source_invariants_must_hold_after_transition(tmp_path):
    before, after = tmp_path / "parent", tmp_path / "child"
    rel = "csrc/ops/exp/op_kernel/exp.h"
    for root, text in (
        (before, "int tile = 8192;\nDataCopyPad();"),
        (after, "int tile = 16384;\nDataCopyPad();"),
    ):
        path = root / rel
        path.parent.mkdir(parents=True)
        path.write_text(text)
    change = {"decision": "tile_size", "from": 8192, "to": 16384}
    transition = {"path": rel, "contains": "tile = 16384", "present": True}
    invariant = {"path": rel, "contains": "DataCopyPad(", "present": True}
    result = static_conformance(
        before, after, change, source_checks=[transition, invariant]
    )
    assert result["status"] == "passed"
    assert result["evidence"] == [transition] and result["invariants"] == [invariant]
    (after / rel).write_text("int tile = 16384;\n// DataCopyPad();")
    result = static_conformance(
        before, after, change, source_checks=[transition], source_invariants=[invariant]
    )
    assert result["status"] == "failed"
    assert "source invariant" in result["reason"]


def test_structured_goal_skips_blocked_implementation_and_normalized_duplicate(
    tmp_path,
):
    camp, settings = setup(tmp_path, target=99, max_candidates=4)
    settings = replace(
        settings,
        proposal_axes=["tiling", "dataflow", "math"],
        parent_policy="best",
        proposals_per_round=3,
        target_ideas=3,
        max_role_calls=0,
        near_tie_points=0,
        max_near_tie_repeats_per_candidate=0,
    )
    kernel = "csrc/ops/exp/op_kernel/exp_kernel.cpp"

    class Agent(ProposalAgent):
        def role(self, name, workspace, payload):
            result, log = super().role(name, workspace, payload)
            if name == "hypothesis":
                axis = payload["search_axis"]["name"]
                decision = {
                    "tiling": "tile_size",
                    "dataflow": "buffering",
                    "math": "algorithm",
                }[axis]
                literal = (
                    "never_implemented"
                    if axis == "math"
                    else (
                        "extent = (sizeof(T) == 2 ? 8192 : 4096);"
                        if axis == "tiling"
                        else "extent = sizeof(T) == 2 ? 8192 : 4096;"
                    )
                )
                new_extent = 8192
                if result["proposal_id"].startswith("r002"):
                    new_extent = 16384 if axis == "tiling" else 24576
                    literal = f"extent = {new_extent};"
                result["action"] = semantic_action(
                    payload, kernel, decision, 4096, new_extent, literal
                )
            if name == "candidate":
                literal = payload["proposal"]["action"]["source_checks"][0]["contains"]
                (workspace / kernel).write_text(
                    "static constexpr int "
                    + ("unrelated = 1;" if literal == "never_implemented" else literal)
                )
            return result, log

    result = EvolutionSearch(
        camp,
        settings,
        Agent(),
        lambda _: FakeSteps(report_with_score(camp.config, 100)),
    ).run()
    slots = [slot for round_ in result["proposal_rounds"] for slot in round_["slots"]]
    assert any(slot["status"] == "coding_blocked" for slot in slots)
    assert any(slot["status"] == "duplicate_source" for slot in slots)
    assert result["ideas_generated"] == 3
    assert len(result["branches"]) == 3


def _record_prior_parent_trial(camp, settings, tmp_path):
    protocol = {"eval_seed": 0, "perf_batch_cases": True}
    old = {
        "baseline": {
            "candidate": "older-baseline",
            "sha256": "a" * 64,
            "metadata": {
                "bench_commit": camp.config.bench_commit,
                "task_hashes": camp.config.task_hashes,
            },
            "hardware": {
                "soc": camp.config.soc,
                "cann": camp.config.cann_version,
                "device": camp.config.device,
            },
            "measurement_protocol": protocol,
        },
        "branches": [
            {
                "candidate": "previous-parent",
                "sha256": settings.baseline_sha256,
                "parent": "older-baseline",
            },
            {
                "candidate": "previous-child",
                "sha256": "b" * 64,
                "parent": "previous-parent",
                "hypothesis": {
                    "action": {"change": {"path": "opt.tile", "from": 256, "to": 512}}
                },
            },
        ],
    }
    path = tmp_path / "history.json"
    path.write_text(json.dumps(old))
    return path


def test_semantic_duplicate_from_prior_nonbaseline_parent_skips_implementation(
    tmp_path,
):
    camp, settings = setup(tmp_path, target=99, max_candidates=2)
    kernel = "csrc/ops/exp/op_kernel/exp_kernel.cpp"
    path = _record_prior_parent_trial(camp, settings, tmp_path)
    settings = replace(
        settings,
        proposal_axes=["tiling"],
        prior_search_states=[
            {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        ],
    )

    class RepeatingAgent(ProposalAgent):
        def role(self, name, workspace, payload):
            result, log = super().role(name, workspace, payload)
            if name == "hypothesis":
                result["action"] = semantic_action(
                    payload, kernel, "tile_length", 256, 512, "tile = 512"
                )
            return result, log

    agent = RepeatingAgent()
    data = EvolutionSearch(
        camp, settings, agent, lambda _: FakeSteps(report_with_score(camp.config, 100))
    ).run()
    slot = data["proposal_rounds"][0]["slots"][0]
    assert slot["status"] == "duplicate"
    assert slot["rejected_ideas"][0]["duplicate_of"] == "previous-child"
    assert [name for name, _ in agent.calls] == [
        "performance",
        "hypothesis",
        "hypothesis",
    ]
    assert len(camp.candidates()) == 1


def _attach_foundation_architecture(payload, axis, result):
    plan = foundation_decision(payload["parent"])
    if axis == "math":
        plan["change_type"] = "algorithm"
    plan["foundation_type"] = plan.pop("change_type")
    plan["host_plan"] = plan.pop("host_tiling_changes")
    plan["kernel_plan"] = plan.pop("kernel_changes")
    plan["launch_plan"] = plan.pop("launch_changes")
    del plan["parent_candidate"], plan["kind"]
    result["supporting_evidence"] = ["official report", "pinned source"]
    result["architecture"] = plan


def _implement_diverse_proposal(payload, name, workspace, usage, kernel):
    proposal = payload["proposal"]
    if name == "foundation":
        for rel in payload["file_boundary"]["regenerated_files"]:
            (workspace / rel).write_text("int regenerated = 1;")
    (workspace / kernel).write_text(f"int {proposal['proposed_change']} = 1;")
    return (
        {
            **payload["implementation_contract"],
            "decision": "implemented",
            "summary": "done",
            "usage": usage,
        },
        workspace,
    )


@pytest.mark.parametrize("first_no_go", [False, True])
def test_foundation_budget_and_axes_survive_resume(tmp_path, first_no_go):
    initial, original, _ = setup_foundation(tmp_path)
    cfg = replace(initial.config, max_candidates=6, max_cycles=20, target_score=99)
    from campaign_foundation.state import Campaign

    camp = Campaign(tmp_path / "diverse", cfg)
    settings = replace(
        original,
        search_mode="general",
        parent_policy="best",
        max_codex_tokens=0,
        max_role_calls=0,
        near_tie_points=0,
        max_near_tie_repeats_per_candidate=0,
        target_ideas=3,
        proposals_per_round=3,
        foundation_trials=2,
        proposal_axes=["tiling", "dataflow", "math"],
    )
    kernel = "csrc/ops/bench_exp/op_kernel/bench_exp_kernel.cpp"
    choices = {
        "tiling": ("tile_size", 256, 512),
        "dataflow": ("buffering", "single", "ping_pong"),
        "math": ("algorithm", "direct", "range_reduced"),
    }

    class DiverseAgent(ProposalAgent):
        def role(self, name, workspace, payload):
            if name not in ("hypothesis", "candidate", "foundation"):
                return super().role(name, workspace, payload)
            self.calls.append((name, payload))
            usage = {"input_tokens": 1, "output_tokens": 1}
            if name == "hypothesis":
                axis = payload["search_axis"]["name"]
                scope = payload["allowed_scopes"][0]
                assert "reserved_round_ideas" not in payload
                tag = scope + "_" + axis
                if first_no_go and tag == "foundation_dataflow":
                    return (
                        {
                            **payload["proposal_contract"],
                            "decision": "no_go",
                            "reason": "no viable dataflow change",
                            "usage": usage,
                        },
                        workspace,
                    )
                choice = choices.get(axis)
                assert choice is not None, axis
                field, before, after = choice
                if scope == "local" and axis != "tiling":
                    after = "local_variant"
                action = semantic_action(
                    payload, kernel, field, before, after, f"int {tag} = 1;"
                )
                result = {
                    **payload["proposal_contract"],
                    "decision": "go",
                    "action": action,
                    "proposed_change": tag,
                    "supporting_evidence": "report",
                    "falsification_condition": "score regression",
                    "expected_mechanism": "less work",
                    "expected_affected_cases": [cfg.case_ids[0]],
                    "usage": usage,
                }
                if scope == "foundation":
                    _attach_foundation_architecture(payload, axis, result)
                return result, workspace
            return _implement_diverse_proposal(payload, name, workspace, usage, kernel)

    def steps(_):
        return FakeSteps(report_with_score(cfg, 100))

    agent = DiverseAgent()
    search = EvolutionSearch(camp, settings, agent, steps)
    evaluate = search.evaluate_candidate

    def interrupt(cid):
        if len(camp.candidates()) > 1:
            raise InterruptedError("after foundation submission")
        return evaluate(cid)

    search.evaluate_candidate = interrupt
    with pytest.raises(InterruptedError):
        search.run()

    data = EvolutionSearch(camp, settings, agent, steps).run()
    rounds = data["proposal_rounds"]
    assert [r["scope"] for r in rounds] == ["foundation", "foundation", "local"]
    assert [[s["axis"] for s in r["slots"]] for r in rounds] == [
        ["dataflow"],
        ["math"],
        ["tiling", "dataflow", "math"],
    ]
    slots = [slot for r in rounds for slot in r["slots"]]
    if first_no_go:
        assert slots.pop(0)["status"] == "no_go"
    assert all(slot["evaluation_state"] == "succeeded" for slot in slots)
    assert [name for name, _ in agent.calls].count("foundation") == 2 - first_no_go
    assert len(camp.candidates()) == 6 - first_no_go
    assert data["status"] == "idea target reached"
    assert data["ideas_generated"] == 3


def test_round_uses_one_parent_and_full_scores_for_three_ideas(tmp_path):
    camp, settings = setup(tmp_path, target=99, max_candidates=4)
    camp.host_lock = tmp_path / "host.lock"
    camp.host_marker = tmp_path / "host.json"
    settings = replace(
        settings, proposals_per_round=3, parent_policy="best", near_tie_points=0
    )
    agent = ProposalAgent()
    calls = []

    def steps(_):
        calls.append(None)
        return FakeSteps(
            report_with_score(camp.config, (100, 90, 95, 92)[len(calls) - 1])
        )

    result = EvolutionSearch(camp, settings, agent, steps).run()
    assert all(
        slot["proposal"]["score_opportunity"]["case_ids"] == ["level1/exp_1"]
        for slot in result["proposal_rounds"][0]["slots"]
        if slot.get("proposal")
    )
    round_ = result["proposal_rounds"][0]
    assert len(round_["slots"]) == 3
    assert [name for name, _ in agent.calls[:4]] == [
        "performance",
        "hypothesis",
        "hypothesis",
        "hypothesis",
    ]
    assert all(
        slot["proposal"]["parent_candidate"] == round_["parent"]
        for slot in round_["slots"]
    )
    assert all(branch["parent"] == round_["parent"] for branch in result["branches"])
    assert round_["winner"] == round_["slots"][0]["candidate"]
    assert len(camp.candidates()) == 4
    assert result["status"] == "candidate budget exhausted"


def _tile_action(payload, preconditions):
    return {
        **payload["action_identity"],
        "catalog_revision": payload["catalog_revision"],
        "family_id": "tiles",
        "scope": "local",
        "change": {"path": "opt.tile", "from": 256, "to": 512},
        "preconditions": preconditions,
    }


def _idea_goal_campaign(tmp_path, *, target, max_candidates, target_ideas, timings):
    camp, settings = setup(tmp_path, target=target, max_candidates=max_candidates)
    camp.host_lock = tmp_path / "host.lock"
    camp.host_marker = tmp_path / "host.json"
    settings = replace(
        settings,
        target_ideas=target_ideas,
        proposals_per_round=1,
        parent_policy="best",
        max_codex_tokens=0,
        max_role_calls=0,
        max_elapsed_s=0,
        near_tie_points=0,
    )
    calls = []

    def steps(_):
        calls.append(None)
        return FakeSteps(report_with_score(camp.config, timings[len(calls) - 1]))

    return camp, settings, steps, calls


def test_runtime_idea_goal_continues_after_early_target_and_selects_best(tmp_path):
    camp, settings, steps, _ = _idea_goal_campaign(
        tmp_path,
        target=80,
        max_candidates=3,
        target_ideas=2,
        timings=(100, 50, 50, 100),
    )

    result = EvolutionSearch(camp, settings, ProposalAgent(), steps).run()
    assert result["status"] == "idea target reached"
    assert result["ideas_generated"] == 2
    assert len(result["branches"]) == 2
    assert result["best_official_score"] == 100
    assert camp.is_complete()


def test_runtime_idea_goal_retries_duplicate_across_rounds(tmp_path):
    class DuplicateFirst(ProposalAgent):
        def role(self, name, workspace, payload):
            output, path = super().role(name, workspace, payload)
            if (
                name == "hypothesis"
                and payload["proposal_contract"]["proposal_id"] == "r002-p1"
                and not payload.get("rejected_ideas")
            ):
                output["proposed_change"] = "tile option r001-p1"
            return output, path

    camp, settings, steps, _ = _idea_goal_campaign(
        tmp_path, target=99, max_candidates=3, target_ideas=2, timings=(100, 120, 140)
    )

    agent = DuplicateFirst()
    result = EvolutionSearch(camp, settings, agent, steps).run()
    assert result["status"] == "idea target reached"
    assert result["ideas_generated"] == 2
    assert len([name for name, _ in agent.calls if name == "hypothesis"]) == 3
    assert len(result["branches"]) == 2


def test_runtime_idea_goal_retries_invalid_handoff(tmp_path):
    class InvalidFirst(ProposalAgent):
        def __init__(self):
            super().__init__()
            self.workspaces = []

        def role(self, name, workspace, payload):
            if name == "hypothesis":
                self.workspaces.append(workspace)
            output, path = super().role(name, workspace, payload)
            if name == "hypothesis" and not payload.get("rejected_ideas"):
                output["proposed_change"] = {"title": "typed instead of a string"}
            return output, path

    camp, settings, steps, _ = _idea_goal_campaign(
        tmp_path, target=99, max_candidates=2, target_ideas=1, timings=(100, 120)
    )

    agent = InvalidFirst()
    result = EvolutionSearch(camp, settings, agent, steps).run()
    assert result["status"] == "idea target reached"
    assert result["ideas_generated"] == 1
    assert len([name for name, _ in agent.calls if name == "hypothesis"]) == 2
    assert agent.workspaces[0] != agent.workspaces[1]
    assert agent.workspaces[0].parent == agent.workspaces[1].parent
    assert (
        result["proposal_rounds"][0]["slots"][0]["rejected_ideas"][0][
            "validation_error"
        ]
        == "go proposal requires nonempty proposed_change"
    )


def test_runtime_idea_goal_finishes_committed_round_after_restart(tmp_path):
    camp, settings, steps, calls = _idea_goal_campaign(
        tmp_path, target=99, max_candidates=2, target_ideas=1, timings=(100, 120)
    )

    search = EvolutionSearch(camp, settings, ProposalAgent(), steps)
    parent_id = search.evaluate_baseline()
    parent = next(c for c in camp.candidates() if c["id"] == parent_id)
    sealed = contract("r001-p1", parent)
    proposal = validate_proposal(
        {
            **sealed,
            "decision": "go",
            "proposed_change": "different tile",
            "supporting_evidence": "official report",
            "falsification_condition": "full score does not improve",
            "expected_mechanism": "reduce overhead",
            "expected_affected_cases": ["level1/exp_1"],
        },
        sealed,
        camp.config.case_ids,
    )
    search.data["proposal_rounds"] = [
        {
            "number": 1,
            "parent": parent_id,
            "parent_sha256": parent["sha256"],
            "status": "running",
            "slots": [{"number": 1, "status": "proposed", "proposal": proposal}],
        }
    ]
    search.save_state()
    resumed = EvolutionSearch(camp, settings, ProposalAgent(), steps).run()
    assert resumed["status"] == "idea target reached"
    assert resumed["ideas_generated"] == 1
    assert len(resumed["branches"]) == 1
    assert len(calls) == 2


def _write_prior_candidate_run(tmp_path, parent_source, settings, camp):
    prior_candidate = tmp_path / "prior-candidate"
    shutil.copytree(parent_source, prior_candidate)
    (prior_candidate / "csrc/ops/exp/op_kernel/exp_kernel.cpp").write_text("r001-p1")
    prior = {
        "baseline": {
            "candidate": "old-parent",
            "sha256": settings.baseline_sha256,
            "metadata": {
                "bench_commit": camp.config.bench_commit,
                "task_hashes": camp.config.task_hashes,
            },
            "hardware": {
                "soc": camp.config.soc,
                "cann": camp.config.cann_version,
                "device": camp.config.device,
            },
        },
        "branches": [
            {
                "candidate": "old-child",
                "parent": "old-parent",
                "sha256": _digest(prior_candidate),
                "hypothesis": {"proposed_change": "same source change"},
                "decision": "provisional: paired ranges overlap",
            }
        ],
    }
    old_state = tmp_path / "prior-state.json"
    old_state.write_text(json.dumps(prior))
    return prior_candidate, prior, old_state


def test_pinned_prior_search_is_in_prompt_and_prevents_same_source_evaluation(tmp_path):
    camp, settings = setup(tmp_path, target=99, max_candidates=2)
    parent_source = Path(settings.baseline_source)
    prior_candidate, prior, old_state = _write_prior_candidate_run(
        tmp_path, parent_source, settings, camp
    )
    settings = replace(
        settings,
        proposals_per_round=2,
        parent_policy="best",
        prior_search_states=[
            {
                "path": str(old_state),
                "sha256": hashlib.sha256(old_state.read_bytes()).hexdigest(),
            }
        ],
    )

    class InspectingAgent(ProposalAgent):
        def role(self, name, workspace, payload):
            if name in ("performance", "hypothesis"):
                assert payload["tested_hypotheses"][0][
                    "candidate_source_sha256"
                ] == _digest(prior_candidate)
            return super().role(name, workspace, payload)

    agent = InspectingAgent()
    result = EvolutionSearch(
        camp, settings, agent, lambda _: FakeSteps(report_with_score(camp.config, 100))
    ).run()
    assert result["proposal_rounds"][0]["slots"][0]["status"] == "duplicate_source"
    assert len(camp.candidates()) == 1
    old_state.write_text("{}")
    with pytest.raises(ValueError, match="changed"):
        EvolutionSearch(camp, settings, agent).prior_trials()


def test_later_slot_receives_reserved_idea_and_retries_duplicate(tmp_path):
    camp, settings = setup(tmp_path, target=99, max_candidates=3)
    settings = replace(
        settings,
        proposals_per_round=2,
        parent_policy="best",
        near_tie_points=0,
        max_role_calls=6,
    )

    class RepeatingAgent(ProposalAgent):
        def role(self, name, workspace, payload):
            result, path = super().role(name, workspace, payload)
            if name == "hypothesis":
                reserved = payload["reserved_round_ideas"]
                if payload["proposal_contract"]["proposal_id"] == "r001-p1":
                    assert reserved == []
                    result["proposed_change"] = "Wider tile"
                else:
                    assert reserved[0]["proposed_change"] == "Wider tile"
                    result["proposed_change"] = (
                        " wider   TILE "
                        if not payload["rejected_ideas"]
                        else "Double buffer"
                    )
                    if payload["rejected_ideas"]:
                        assert payload["rejected_ideas"][0]["duplicate_of"] == "r001-p1"
            return result, path

    agent = RepeatingAgent()
    evaluations = []

    def steps(_):
        evaluations.append(None)
        return FakeSteps(
            report_with_score(camp.config, (100, 90, 85)[len(evaluations) - 1])
        )

    result = EvolutionSearch(camp, settings, agent, steps).run()
    slots = result["proposal_rounds"][0]["slots"]
    assert [slot["proposal"]["proposed_change"] for slot in slots] == [
        "Wider tile",
        "Double buffer",
    ]
    assert slots[1]["idea_attempts"] == 2
    assert len(camp.candidates()) == 3


def test_persistent_duplicate_consumes_no_candidate_slot(tmp_path):
    camp, settings = setup(tmp_path, target=99, max_candidates=3)
    settings = replace(
        settings,
        proposals_per_round=2,
        parent_policy="best",
        near_tie_points=0,
        max_role_calls=5,
    )

    class RepeatingAgent(ProposalAgent):
        def role(self, name, workspace, payload):
            result, path = super().role(name, workspace, payload)
            if name == "hypothesis":
                result["proposed_change"] = "same tile plan"
            return result, path

    agent = RepeatingAgent()
    evaluations = []

    def steps(_):
        evaluations.append(None)
        return FakeSteps(
            report_with_score(camp.config, (100, 90)[len(evaluations) - 1])
        )

    result = EvolutionSearch(camp, settings, agent, steps).run()
    slots = result["proposal_rounds"][0]["slots"]
    assert slots[1]["status"] == "duplicate"
    assert slots[1]["idea_attempts"] == 2
    assert len(camp.candidates()) == 2
    assert len([name for name, _ in agent.calls if name == "candidate"]) == 1


def test_proposal_round_collects_simulator_before_idea_roles(tmp_path, monkeypatch):
    camp, settings = setup(tmp_path, target=99, max_candidates=2)
    settings = replace(
        settings,
        proposals_per_round=2,
        parent_policy="best",
        simulator_required=True,
        simulator_cases=["level1/exp_1"],
        near_tie_points=0,
    )
    captures = []

    def fake_collect(campaign, candidate_id, plan):
        captures.append((candidate_id, plan.case_ids))
        folder = tmp_path / "sim"
        folder.mkdir(exist_ok=True)
        summary = folder / "summary.json"
        summary.write_text(
            json.dumps(
                {
                    "case_id": "level1/exp_1",
                    "official_elapsed_us": 100,
                    "median_core_span_us": 3,
                    "max_core_span_us": 4,
                    "core_count": 1,
                    "official_case_elements": 128,
                    "simulated_elements": 128,
                    "shape_is_sampled": False,
                    "critical_core": {
                        "name": "core0",
                        "pipe_busy_us": {"VECTOR": 2},
                        "pipe_share": {"VECTOR": 0.5},
                    },
                    "top_instructions_critical_core": [],
                }
            )
        )
        return write_simulator_manifest(folder, summary, campaign)

    class InspectingAgent(ProposalAgent):
        def role(self, name, workspace, payload):
            assert captures
            assert (
                payload["simulator_evidence"]["cases"][0]["case_id"] == "level1/exp_1"
            )
            return super().role(name, workspace, payload)

    monkeypatch.setattr("campaign_foundation.search.collect_simulator", fake_collect)
    evaluations = []

    def steps(_):
        evaluations.append(None)
        return FakeSteps(
            report_with_score(camp.config, (100, 90)[len(evaluations) - 1])
        )

    result = EvolutionSearch(camp, settings, InspectingAgent(), steps).run()
    assert captures == [(result["proposal_rounds"][0]["parent"], ("level1/exp_1",))]
    assert result["proposal_rounds"][0]["slots"][0]["status"] == "evaluated"


def test_round_resumes_submitted_candidate_without_new_idea(tmp_path):
    camp, settings = setup(tmp_path, target=99, max_candidates=3)
    camp.host_lock = tmp_path / "host.lock"
    camp.host_marker = tmp_path / "host.json"
    settings = replace(
        settings,
        proposals_per_round=2,
        parent_policy="best",
        near_tie_points=0,
        max_near_tie_repeats_per_candidate=0,
    )
    agent = ProposalAgent()
    search = EvolutionSearch(
        camp, settings, agent, lambda _: FakeSteps(report_with_score(camp.config, 100))
    )
    original = search.evaluate_candidate
    fail_once = {"value": True}

    def interrupt(candidate_id, **kwargs):
        if fail_once["value"] and len(camp.candidates()) == 2:
            fail_once["value"] = False
            raise RuntimeError("simulated interruption before evaluation")
        return original(candidate_id, **kwargs)

    search.evaluate_candidate = interrupt
    with pytest.raises(RuntimeError, match="simulated interruption"):
        search.run()
    assert len(camp.candidates()) == 2
    resumed = EvolutionSearch(
        camp, settings, agent, lambda _: FakeSteps(report_with_score(camp.config, 100))
    ).run()
    assert len(camp.candidates()) == 3
    assert len(resumed["proposal_rounds"]) == 1
    assert len([name for name, _ in agent.calls if name == "hypothesis"]) == 2


def test_fixed_scaffold_edit_is_rejected_before_submission(tmp_path):
    camp, settings = setup(tmp_path, target=99, max_candidates=3)
    camp.host_lock = tmp_path / "host.lock"
    camp.host_marker = tmp_path / "host.json"
    settings = replace(settings, proposals_per_round=2, parent_policy="best")

    class TamperingAgent(ProposalAgent):
        def role(self, name, workspace, payload):
            output, path = super().role(name, workspace, payload)
            if name == "candidate":
                (workspace / "build.sh").write_text("changed scaffold")
            return output, path

    with pytest.raises(ValueError, match="fixed project scaffold"):
        EvolutionSearch(
            camp,
            settings,
            TamperingAgent(),
            lambda _: FakeSteps(report_with_score(camp.config, 100)),
        ).run()
    assert len(camp.candidates()) == 1


def test_no_go_slot_does_not_block_independent_idea(tmp_path):
    camp, settings = setup(tmp_path, target=99, max_candidates=3)
    camp.host_lock = tmp_path / "host.lock"
    camp.host_marker = tmp_path / "host.json"
    settings = replace(
        settings,
        proposals_per_round=2,
        parent_policy="best",
        near_tie_points=0,
        max_near_tie_repeats_per_candidate=0,
        max_role_calls=4,
    )

    class MixedAgent(ProposalAgent):
        def role(self, name, workspace, payload):
            if (
                name == "hypothesis"
                and payload["proposal_contract"]["proposal_id"] == "r001-p1"
            ):
                self.calls.append((name, payload))
                return (
                    {
                        **payload["proposal_contract"],
                        "decision": "no_go",
                        "reason": "no legal first idea",
                        "usage": {"input_tokens": 1, "output_tokens": 1},
                    },
                    workspace,
                )
            return super().role(name, workspace, payload)

    agent = MixedAgent()
    evaluations = []

    def steps(_):
        evaluations.append(None)
        return FakeSteps(
            report_with_score(camp.config, (100, 90, 90)[len(evaluations) - 1])
        )

    result = EvolutionSearch(camp, settings, agent, steps).run()
    first_round = result["proposal_rounds"][0]
    assert first_round["slots"][0]["status"] == "no_go"
    assert first_round["slots"][1]["status"] == "evaluated"
    assert len(camp.candidates()) == 2


def test_catalog_action_is_pinned_and_recorded_through_evaluation(tmp_path):
    camp, settings = setup(tmp_path, target=99, max_candidates=2)
    settings = replace(
        settings, proposals_per_round=1, parent_policy="best", near_tie_points=0
    )
    ideas = tmp_path / "ideas"
    ideas.mkdir()
    (ideas / "tiles.md").write_text("tile family")
    revision, _ = catalog_revision(ideas)
    camp.agent_settings.data["ideas_directory"] = str(ideas)

    class ActionAgent(ProposalAgent):
        def role(self, name, workspace, payload):
            result, path = super().role(name, workspace, payload)
            if name == "hypothesis":
                result["action"] = _tile_action(payload, [])
            if name == "candidate":
                (workspace / "csrc/ops/exp/op_kernel/exp_kernel.cpp").write_text(
                    "constexpr int tile = 512;"
                )
            return result, path

    evaluations = []

    def steps(_):
        evaluations.append(None)
        return FakeSteps(
            report_with_score(camp.config, 100 if len(evaluations) == 1 else 90)
        )

    result = EvolutionSearch(camp, settings, ActionAgent(), steps).run()
    assert result["catalog_revision"] == revision
    assert [entry["event"] for entry in result["action_ledger"]] == [
        "admitted",
        "selected",
        "submitted",
        "evaluated",
    ]
    assert result["branches"][0]["action_id"] == result["action_ledger"][0]["action_id"]
    assert result["recipes"][0]["candidate"] == result["branches"][0]["candidate"]
    assert result["recipes"][0]["official_score"] > result["recipes"][0]["parent_score"]
    (ideas / "tiles.md").write_text("changed")
    with pytest.raises(ValueError, match="catalog changed"):
        EvolutionSearch(
            camp,
            settings,
            ActionAgent(),
            lambda _: FakeSteps(report_with_score(camp.config, 100)),
        ).run()


def test_unresolved_action_waits_without_consuming_candidate_slot(tmp_path):
    camp, settings = setup(tmp_path, target=99, max_candidates=2)
    settings = replace(settings, proposals_per_round=1, parent_policy="best")
    ideas = tmp_path / "ideas"
    ideas.mkdir()
    (ideas / "tiles.md").write_text("tile family")
    camp.agent_settings.data["ideas_directory"] = str(ideas)

    class BlockedAgent(ProposalAgent):
        def role(self, name, workspace, payload):
            result, path = super().role(name, workspace, payload)
            if name == "hypothesis":
                result["action"] = _tile_action(
                    payload,
                    [
                        {
                            "name": "UB legality",
                            "kind": "hardware_check",
                            "expected": True,
                            "ub_plan": {
                                "buffers": [{"elements": 512, "element_bytes": 2}]
                            },
                        }
                    ],
                )
            return result, path

    agent = BlockedAgent()
    search = EvolutionSearch(
        camp, settings, agent, lambda _: FakeSteps(report_with_score(camp.config, 100))
    )
    result = search.run()
    assert result["status"] == "waiting_for_evidence"
    assert len(camp.candidates()) == 1
    calls = len(agent.calls)
    assert search.run()["status"] == "waiting_for_evidence"
    assert len(agent.calls) == calls


def _source_and_capacity_action(camp, parent, revision):
    raw = {
        **_tile_action_identity(camp, parent, revision),
        "preconditions": [
            {
                "kind": "source_property",
                "name": "tile exists",
                "expected": True,
                "path": "csrc/ops/exp/op_kernel/exp_kernel.cpp",
                "contains": "kTile = 256",
                "observed": False,
            },
            {
                "kind": "hardware_check",
                "name": "UB budget",
                "expected": True,
                "ub_plan": {
                    "buffers": [{"elements": 512, "element_bytes": 2, "slots": 2}],
                    "overhead_bytes": 1024,
                },
            },
        ],
    }
    return raw


def test_controller_resolves_typed_source_and_ub_checks(tmp_path):
    catalog = tmp_path / "ideas"
    catalog.mkdir()
    (catalog / "tiles.md").write_text("tiles")
    revision, families = catalog_revision(catalog)
    camp, _ = setup(tmp_path)
    parent = {"id": "parent", "sha256": "a" * 64}
    kernel = tmp_path / "parent-source" / "csrc/ops/exp/op_kernel/exp_kernel.cpp"
    kernel.parent.mkdir(parents=True)
    kernel.write_text("constexpr int kTile = 256;")
    parent["snapshot"] = str(tmp_path / "parent-source")
    raw = _source_and_capacity_action(camp, parent, revision)
    admitted = admit_action(
        raw,
        camp.config,
        parent,
        ["level1/exp_1"],
        revision,
        families,
        hardware={"ub_capacity_bytes": 4096},
    )
    assert admitted["status"] == "available"
    assert admitted["preconditions"][0]["observed"] is True
    assert admitted["preconditions"][1]["controller_evidence"]["peak_bytes"] == 3072
    assert (
        admit_action(
            raw,
            camp.config,
            parent,
            ["level1/exp_1"],
            revision,
            families,
            hardware={"ub_capacity_bytes": 2048},
        )["status"]
        == "invalid"
    )
    assert (
        ub_budget(
            {"buffers": [{"elements": 512, "element_bytes": 2, "slots": 2}]}, None
        )
        is None
    )


def test_static_conformance_requires_changed_code_not_comment(tmp_path):
    parent, child = tmp_path / "parent", tmp_path / "child"
    for root, text in (
        (parent, "constexpr int tile = 256;"),
        (child, "constexpr int tile = 256;\n// 512 proposed"),
    ):
        file = root / "csrc/ops/exp/op_kernel/exp_kernel.cpp"
        file.parent.mkdir(parents=True)
        file.write_text(text)
    change = {"path": "opt.tile", "from": 256, "to": 512}
    assert static_conformance(parent, child, change)["status"] == "failed"
    (child / "csrc/ops/exp/op_kernel/exp_kernel.cpp").write_text(
        "constexpr int tile = 512;"
    )
    assert static_conformance(parent, child, change)["status"] == "passed"


def test_pipe_signal_marks_unaccounted_structure():
    signal = pipe_signal(
        {
            "cases": [
                {
                    "case_id": "x",
                    "critical_pipe_share": {"MTE2": 0.3, "VECTOR": 0.25},
                    "shape_is_sampled": True,
                }
            ]
        }
    )
    assert signal["cases"][0]["dominant_pipe"] == "MTE2"
    assert signal["cases"][0]["unaccounted_share"] == 0.45
    assert signal["cases"][0]["structural_trigger"] is True
    priorities = [{"case_id": "x", "score_headroom": 4.0}]
    matched = {
        "proposal_id": "a",
        "expected_affected_cases": ["x"],
        "targets_pipe": ["MTE2"],
    }
    unmatched = {**matched, "proposal_id": "b", "targets_pipe": ["VECTOR"]}
    assert proposal_pipe_rank(matched, signal, priorities) > proposal_pipe_rank(
        unmatched, signal, priorities
    )


def test_failed_official_trial_does_not_poison_next_round_and_history_has_error(
    tmp_path,
):
    camp, settings = setup(tmp_path, target=99, max_candidates=3)
    settings = replace(
        settings,
        proposals_per_round=1,
        parent_policy="best",
        near_tie_points=0,
        max_near_tie_repeats_per_candidate=0,
    )
    ideas = tmp_path / "ideas"
    ideas.mkdir()
    (ideas / "tiles.md").write_text("tile family")
    camp.agent_settings.data["ideas_directory"] = str(ideas)

    class SameIdeaAgent(ProposalAgent):
        def role(self, name, workspace, payload):
            result, path = super().role(name, workspace, payload)
            if name == "hypothesis":
                result["proposed_change"] = "same tile change"
                result["action"] = _tile_action(payload, [])
            if name == "candidate":
                (workspace / "csrc/ops/exp/op_kernel/exp_kernel.cpp").write_text(
                    "constexpr int tile = 512;"
                )
            return result, path

    class CompileFails(FakeSteps):
        def build(self, snapshot):
            raise RuntimeError("synthetic compiler failure")

    calls = []

    def steps(_):
        calls.append(None)
        return (
            CompileFails({})
            if len(calls) == 2
            else FakeSteps(report_with_score(camp.config, 100))
        )

    agent = SameIdeaAgent()
    result = EvolutionSearch(camp, settings, agent, steps).run()
    assert result["proposal_rounds"][0]["slots"][0]["evaluation_state"] == "failed"
    assert result["proposal_rounds"][1]["slots"][0]["status"] == "evaluated"
    second_performance = [
        payload for name, payload in agent.calls if name == "performance"
    ][1]
    history = second_performance["tested_hypotheses"][0]
    assert history["evaluation_state"] == "failed"
    assert history["official_score"] is None
    assert "synthetic compiler failure" in history["error"]
    assert history["diagnosis"] is not None


def test_static_failure_repaired_before_candidate_submission(tmp_path):
    camp, settings = setup(tmp_path, target=99, max_candidates=2)
    settings = replace(
        settings, proposals_per_round=1, parent_policy="best", near_tie_points=0
    )
    ideas = tmp_path / "ideas"
    ideas.mkdir()
    (ideas / "tiles.md").write_text("tile family")
    camp.agent_settings.data["ideas_directory"] = str(ideas)

    class RepairAgent(ProposalAgent):
        def role(self, name, workspace, payload):
            result, path = super().role(name, workspace, payload)
            if name == "hypothesis":
                result["action"] = _tile_action(payload, [])
            if name == "candidate" and payload.get("repair_attempt"):
                (workspace / "csrc/ops/exp/op_kernel/exp_kernel.cpp").write_text(
                    "constexpr int tile = 512;"
                )
            return result, path

    agent = RepairAgent()
    result = EvolutionSearch(
        camp, settings, agent, lambda _: FakeSteps(report_with_score(camp.config, 100))
    ).run()
    slot = result["proposal_rounds"][0]["slots"][0]
    assert slot["coding_attempts"] == 1
    assert slot["evaluation_state"] == "succeeded"
    assert len(camp.candidates()) == 2
    repairs = [
        payload
        for name, payload in agent.calls
        if name == "candidate" and payload.get("repair_attempt")
    ]
    assert len(repairs) == 1
    assert "512" in repairs[0]["repair_feedback"]


def test_precheck_build_failure_is_repaired_before_submission(tmp_path):
    from campaign_foundation.execution import CannBenchSteps
    from campaign_foundation.search import CodexSearchAgent

    camp, settings = setup(tmp_path, target=99, max_candidates=2)
    settings = replace(
        settings, proposals_per_round=2, parent_policy="best", near_tie_points=0
    )

    class RepairAgent(CodexSearchAgent):
        def __init__(self):
            super().__init__(camp)
            self.inner = ProposalAgent()

        def role(self, name, workspace, payload, *, timeout_s=None):
            return self.inner.role(name, workspace, payload)

    class CheckedSteps(CannBenchSteps):
        def precheck(self, source):
            attempts.append(None)
            if len(attempts) == 1:
                raise RuntimeError("compiler: missing template argument")

    attempts = []

    def steps(cid):
        return (
            CheckedSteps(camp, cid)
            if cid.startswith("precheck-")
            else FakeSteps(report_with_score(camp.config, 100))
        )

    agent = RepairAgent()
    result = EvolutionSearch(camp, settings, agent, steps).run()
    assert len(attempts) >= 2
    repaired = [
        payload
        for name, payload in agent.inner.calls
        if name == "candidate" and payload.get("repair_attempt")
    ]
    assert repaired
    assert "missing template argument" in repaired[0]["repair_feedback"]
    assert result["proposal_rounds"][0]["slots"][0]["evaluation_state"] == "succeeded"


def test_blocked_ub_action_resumes_when_controller_evidence_appears(tmp_path):
    camp, settings = setup(tmp_path, target=99, max_candidates=2)
    settings = replace(
        settings, proposals_per_round=1, parent_policy="best", near_tie_points=0
    )
    ideas = tmp_path / "ideas"
    ideas.mkdir()
    (ideas / "tiles.md").write_text("tile family")
    camp.agent_settings.data["ideas_directory"] = str(ideas)

    class HardwareAgent(ProposalAgent):
        def role(self, name, workspace, payload):
            result, path = super().role(name, workspace, payload)
            if name == "hypothesis":
                result["action"] = _tile_action(
                    payload,
                    [
                        {
                            "kind": "hardware_check",
                            "name": "UB budget",
                            "expected": True,
                            "ub_plan": {
                                "buffers": [
                                    {"elements": 512, "element_bytes": 2, "slots": 2}
                                ]
                            },
                        }
                    ],
                )
            if name == "candidate":
                (workspace / "csrc/ops/exp/op_kernel/exp_kernel.cpp").write_text(
                    "constexpr int tile = 512;"
                )
            return result, path

    agent = HardwareAgent()
    search = EvolutionSearch(
        camp, settings, agent, lambda _: FakeSteps(report_with_score(camp.config, 100))
    )
    assert search.run()["status"] == "waiting_for_evidence"

    def hardware_evidence(parent):
        return {"ub_capacity_bytes": 4096}

    search.hardware_evidence = hardware_evidence
    resumed = search.run()
    assert resumed["proposal_rounds"][0]["slots"][0]["evaluation_state"] == "succeeded"
    assert len(camp.candidates()) == 2
