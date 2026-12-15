# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

import csv
import json
import subprocess
import sys
from dataclasses import asdict, replace
from pathlib import Path
from typing import NamedTuple

import pytest
from campaign_foundation.cost_models import COST_MODELS, CostModelBackend
from campaign_foundation.executables import executable_path
from campaign_foundation.realization import SCHEMA as REALIZATION_SCHEMA
from campaign_foundation.realization import source_hashes
from campaign_foundation.staged import (
    OptimizationConfig,
    StagedOptimization,
    verify_result,
)
from campaign_foundation.staged_plans import _check_changes
from campaign_foundation.state import Campaign
from test_foundation import FakeSteps, source_fixture, valid_report
from test_search import source_tree

import cost_model
from cost_model.contracts import SCHEMA, SELECTED_SCHEMA, read_campaign
from cost_model.plan import GraphPlan, OperatorPlan
from cost_model.profile import (
    CSV_SCHEMA,
    digest,
    file_digest,
    write_manifest,
)
from cost_model.profile import (
    SCHEMA as PROFILE_SCHEMA,
)
from examples.cube_plan import cube_plans
from examples.fake_exp import FAKE_DEVICE

MODEL_DEVICE = replace(FAKE_DEVICE, soc="Ascend910B1")


class StagedRunInputs(NamedTuple):
    campaign: Campaign
    campaign_file: Path
    settings: OptimizationConfig
    reference: Path
    profile_file: Path
    baseline: Path


def _staged_campaign_files(tmp_path, config):
    cases = Path(config.bench_checkout) / "tasks" / config.rel_path / "cases.csv"
    with cases.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(("operator", "case_id", "input_shape", "dtype", "attrs"))
        writer.writerows(("Exp", n, "[[128]]", '["float16"]', "{}") for n in (1, 2))
    subprocess.run(
        [executable_path("git"), "-C", config.bench_checkout, "add", str(cases)],
        check=True,
    )
    subprocess.run(
        [
            executable_path("git"),
            "-C",
            config.bench_checkout,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=t@example.com",
            "commit",
            "-qm",
            "typed cases",
        ],
        check=True,
    )
    bench_commit = subprocess.check_output(
        [executable_path("git"), "-C", config.bench_checkout, "rev-parse", "HEAD"],
        text=True,
    ).strip()
    config = replace(
        config,
        max_cycles=5,
        max_candidates=3,
        soc=MODEL_DEVICE.soc,
        bench_commit=bench_commit,
        task_hashes={**config.task_hashes, "cases.csv": file_digest(cases)},
    )
    campaign_file = tmp_path / "campaign.json"
    campaign_file.write_text(json.dumps(asdict(config)))
    identity = read_campaign(campaign_file)
    return config, campaign_file, identity


def _write_reference_graph(tmp_path, identity):
    tensor = cost_model.TensorType((128,), "float16")
    graph = cost_model.MathGraph(
        {"x": tensor},
        (
            cost_model.Node("tmp", "Muls", ("x",), tensor, attrs={"scalar": 1.0}),
            cost_model.Node("y", "Exp", ("tmp",), tensor),
        ),
        ("y",),
    )
    reference = tmp_path / "reference.json"
    reference.write_text(
        json.dumps(
            {
                "schema": SCHEMA,
                "identity": identity.identity,
                "reference": [
                    asdict(GraphPlan(name, graph, cost_model.Case(name), 64))
                    for name in identity.case_ids
                ],
            }
        )
    )
    return reference


def _write_staged_profile(tmp_path):
    records = [
        cost_model.Record(
            cost_model.Primitive.tile(op, "float16", "float16", n, 32),
            ns,
            "test calibration",
        )
        for n in (64, 128)
        for op, ns in (("GM->UB", 5), ("Muls", 20), ("Exp", 10), ("UB->GM", 7))
    ] + [
        cost_model.Record(
            cost_model.Primitive("Sync", path=path), 1, "test calibration"
        )
        for path in ("MTE2->Vector", "Vector->MTE3", "slot_reuse")
    ]
    profile_identity = {
        "schema": PROFILE_SCHEMA,
        "csv_schema": CSV_SCHEMA,
        "device": asdict(MODEL_DEVICE),
        "grid": [asdict(record.key) for record in records],
        "overheads": [],
    }
    profile_dir = tmp_path / digest(profile_identity)
    profile_dir.mkdir()
    profile_file = profile_dir / "profile.json"
    write_manifest(profile_file, profile_identity, records)
    return profile_file


@pytest.fixture(name="run_inputs")
def staged_run_inputs(tmp_path):
    config = source_fixture(tmp_path, target=85)
    config, campaign_file, identity = _staged_campaign_files(tmp_path, config)
    reference = _write_reference_graph(tmp_path, identity)
    profile_file = _write_staged_profile(tmp_path)
    baseline = tmp_path / "baseline"
    source_tree(baseline)
    settings = OptimizationConfig(
        max_cycles=3,
        max_codex_tokens=100,
        planned_role_tokens={"explore": 3, "contract": 3, "implement": 5},
        ideas_per_stage={"math": 1, "dataflow": 1, "tiling": 2},
        convergence_cycles=1,
        selection_policy="model_only",
        calibrate_from_reports=True,
        ub_capacity_fraction=0.8,
        improvement_repeats=0,
        require_realization=False,
    )
    campaign = Campaign(tmp_path / "run", config)
    campaign.host_lock = tmp_path / "host.lock"
    campaign.host_marker = tmp_path / "host.json"
    return StagedRunInputs(
        campaign, campaign_file, settings, reference, profile_file, baseline
    )


class Agent:
    def __init__(self):
        self.stages = []
        self.contract = None

    @staticmethod
    def _complete(workspace):
        (workspace / "codex_events.jsonl").write_text(
            json.dumps(
                {
                    "type": "turn.completed",
                    "usage": {"input_tokens": 2, "output_tokens": 1},
                }
            )
            + "\n"
        )
        log = workspace / "fake-log"
        log.mkdir(exist_ok=True)
        (workspace / "codex_events.jsonl").replace(log / "codex_events.jsonl")
        return log

    def role(self, name, workspace, extra):
        if name == "explore":
            inputs = json.loads(extra)
            stage = inputs["stage"]
            self.stages.append((stage, inputs))
            by_name = inputs["reference"]
            plan = by_name[0]
            ideas = []
            if stage == "math" and len(plan["graph"]["nodes"]) == 2:
                graph = plan["graph"]
                node = {**graph["nodes"][-1], "inputs": ["x"]}
                plan = {**plan, "graph": {**graph, "nodes": [node]}}
            elif stage == "dataflow" and plan.get("slots") == 1:
                assert len(plan["graph"]["nodes"]) == 1
                plan = {**plan, "slots": 2}
            elif stage == "tiling" and plan["tile_elements"] == 64:
                assert plan["slots"] == 2
                plan = {**plan, "tile_elements": 128}
            else:
                plan = None
            if plan:
                ideas.append(
                    {
                        "id": stage,
                        "title": stage,
                        "affected_case_ids": [plan["name"]],
                        "cases": [plan],
                    }
                )
                if stage == "tiling":
                    ideas.append(
                        {
                            **ideas[0],
                            "id": "out-of-scope",
                            "cases": [{**plan, "slots": 1}],
                        }
                    )
            (workspace / "handoff.json").write_text(json.dumps({"ideas": ideas}))
        elif name == "contract":
            (workspace / "CONTRACT.md").write_text("exp semantics")
        else:
            assert name == "implement"
            self.contract, _ = json.JSONDecoder().raw_decode(extra[extra.index("{"):])
            assert self.contract["schema"] == SELECTED_SCHEMA
            kernel = next(workspace.rglob("*kernel.cpp"))
            kernel.write_text(f"changed kernel {len(self.stages)}")
        return self._complete(workspace)


class PlanAgent(Agent):
    def __init__(self, proposal):
        super().__init__()
        self.proposal = proposal

    def role(self, name, workspace, extra):
        if name != "explore":
            return super().role(name, workspace, extra)
        inputs = json.loads(extra)
        stage = inputs["stage"]
        self.stages.append((stage, inputs))
        plan = self.proposal(stage, inputs["reference"][0])
        ideas = (
            []
            if plan is None
            else [
                {
                    "id": stage,
                    "title": stage,
                    "affected_case_ids": [plan["name"]],
                    "cases": [plan],
                }
            ]
        )
        (workspace / "handoff.json").write_text(json.dumps({"ideas": ideas}))
        return self._complete(workspace)


def without_identity(plan):
    graph = plan["graph"]
    if len(graph["nodes"]) > 1:
        exp = {**graph["nodes"][-1], "inputs": ["x"]}
        return {**plan, "graph": {**graph, "nodes": [exp]}}
    return None


def _allocation_fields(allocation):
    entries = {}
    for key in ("name", "dtype", "space", "elements"):
        entries[key] = allocation[key]
    return entries


def _source_checks(kernel, host, workspace):
    items = []
    for kind, path, line in (
        ("graph", kernel, "ProcessCube();"),
        ("allocation", kernel, "ReserveL0C();"),
        ("synchronization", kernel, "WaitForCube();"),
        ("tiling", host, "tiling->slots = 2;"),
    ):
        items.append(
            dict(kind=kind, path=path.relative_to(workspace).as_posix(), contains=line)
        )
    return items


def _plan_buffers(row):
    items = []
    for phase_id, phase in enumerate(row["phases"]):
        for group_id, group in enumerate(phase["groups"]):
            for allocation in group["allocations"]:
                items.append(
                    _allocation_fields(allocation)
                    | dict(phase=phase_id, group=group_id, slots=group["slots"])
                )
    return items


def _write_cube_profile(plan, campaign_file):
    device = replace(
        MODEL_DEVICE,
        cube_cores=1,
        local_memory_bytes={
            "L1": 8192,
            "L0A": 4096,
            "L0B": 8192,
            "L0C": 8192,
        },
    )
    estimate = (
        cost_model.CostModel(cost_model.Profile(device, ()))
        .evaluate_plans((plan,))
        .variants[0]
        .cases[0]
    )
    records = [
        cost_model.Record(key, 2.0, "test calibration")
        for key in sorted({use.primitive for use in estimate.costs})
    ]
    profile_identity = {
        "schema": PROFILE_SCHEMA,
        "csv_schema": CSV_SCHEMA,
        "device": asdict(device),
        "grid": [asdict(row.key) for row in records],
        "overheads": [],
    }
    root = campaign_file.parent
    profile = root / digest(profile_identity) / "profile.json"
    profile.parent.mkdir()
    write_manifest(profile, profile_identity, records)
    return root, profile


def _prepare_cube_reference(root, identity, plan, campaign_file, baseline):
    handoff = root / "baseline-plan.json"
    handoff.write_text(
        json.dumps(
            {
                "schema": "device-execution-plan-v1",
                "case_ids": identity.case_ids,
                "variants": [asdict(plan)],
            }
        )
    )
    reference = root / "explicit-reference.json"
    prepare = Path(__file__).resolve().parents[2] / "scripts/prepare_reference.py"
    subprocess.run(
        [
            sys.executable,
            str(prepare),
            "--campaign",
            str(campaign_file),
            "--baseline-source",
            str(baseline),
            "--plan",
            str(handoff),
            "--output",
            str(reference),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return reference


def test_explicit_cube_plan_calibrates_and_runs_an_optimization_cycle(run_inputs):
    campaign, campaign_file, settings, _, _, baseline = run_inputs
    identity = read_campaign(campaign_file)
    case = cube_plans()[0].cases[0]
    plan = OperatorPlan(
        "reference", tuple(replace(case, name=name) for name in identity.case_ids)
    )
    root, profile = _write_cube_profile(plan, campaign_file)
    reference = _prepare_cube_reference(root, identity, plan, campaign_file, baseline)

    def proposal(stage, case):
        if stage == "dataflow":
            case["phases"][0]["groups"][0]["slots"] = 2
            return case
        return None

    class ExplicitAgent(PlanAgent):
        def role(self, name, workspace, extra):
            if name == "explore":
                assert (
                    campaign.root / "optimization/baseline-calibration.json"
                ).is_file()
            result = super().role(name, workspace, extra)
            if name == "implement":
                kernel = workspace / "csrc/ops/exp/op_kernel/exp_kernel.cpp"
                host = workspace / "csrc/ops/exp/op_host/exp.cpp"
                kernel.write_text("ProcessCube();\nReserveL0C();\nWaitForCube();\n")
                host.write_text("tiling->slots = 2;\n")
                checks = _source_checks(kernel, host, workspace)
                (workspace / "implementation.json").write_text(
                    json.dumps(
                        {
                            "schema": REALIZATION_SCHEMA,
                            "selected_contract_sha256": file_digest(
                                workspace.parent / "crc-selected-contract.json"
                            ),
                            "plan": self.contract["plan"],
                            "files_sha256": source_hashes(workspace, "Exp"),
                            "cases": [
                                dict(
                                    name=row["name"],
                                    source_checks=checks,
                                    buffers=_plan_buffers(row),
                                )
                                for row in self.contract["plan"]["variants"][0]["cases"]
                            ],
                        }
                    )
                )
            return result

    def steps(candidate_id):
        row = next(row for row in campaign.candidates() if row["id"] == candidate_id)
        return FakeSteps(
            report_with_first_time(campaign.config, 75 if row["seq"] > 1 else 100)
        )

    optimization = StagedOptimization(
        campaign,
        campaign_file,
        replace(settings, max_cycles=1, require_realization=True),
        reference,
        profile,
        baseline,
        adapter=ExplicitAgent(proposal),
        steps_factory=steps,
    )
    result = optimization.run()
    assert result["evaluation_cycles"] == 2
    assert result["official_score"] > 75
    assert result["realization"]
    assert verify_result(campaign, optimization.result_path) == result


def test_profiles_only_the_baseline_and_confirmed_parent_without_extra_cycles(
    run_inputs,
    monkeypatch,
):
    campaign, campaign_file, settings, *rest = run_inputs
    calls, captures = [], []
    installed = None

    class Steps(FakeSteps):
        def __init__(self, row):
            self.row = row
            super().__init__(
                report_with_first_time(
                    campaign.config,
                    100 if row["seq"] == 1 else 75,
                )
            )

        def build(self, snapshot):
            calls.append(self.row["seq"])

        def install(self, snapshot):
            nonlocal installed
            installed = self.row["id"]

    def capture(campaign, candidate_id, plan, *, already_installed):
        assert already_installed and installed == candidate_id
        row = next(r for r in campaign.candidates() if r["id"] == candidate_id)
        captures.append((row["seq"], row["cycles"]))
        assert len(plan.case_ids) == 1
        path = campaign.root / f"profile-{candidate_id}.json"
        path.write_text(
            json.dumps(
                {
                    "source_sha256": row["sha256"],
                    "evidence_kind": "fake vector counters",
                    "cases": [],
                }
            )
        )
        return path

    monkeypatch.setattr("campaign_foundation.staged.collect_device_profile", capture)
    agent = PlanAgent(lambda stage, plan: without_identity(plan))
    optimization = StagedOptimization(
        campaign,
        campaign_file,
        replace(
            settings,
            device_profile_cases=1,
            stage_mode="isolated",
            improvement_repeats=1,
        ),
        *rest,
        adapter=agent,
        steps_factory=lambda cid: Steps(
            next(r for r in campaign.candidates() if r["id"] == cid)
        ),
    )
    result = optimization.run()
    assert captures == [(1, 1), (2, 2)]
    assert calls == [1, 2, 1, 2, 2]  # four official evaluations and existing restore
    assert result["evaluation_cycles"] == 4
    assert agent.stages[0][1]["device_profile_evidence"]["status"] == "captured"
    assert agent.stages[1][1]["device_profile_evidence"]["status"] == "captured"


@pytest.mark.parametrize("available", [False, True])
def test_missing_costs_get_one_bounded_attempt_and_rerank(
    run_inputs, monkeypatch, available
):
    campaign, campaign_file, settings, *rest = run_inputs
    measurements = []

    def initialize(cache, device, keys, backend, **kwargs):
        assert kwargs["max_scenarios"] == len(keys) == 4
        assert kwargs["timeout_s"] == 15
        measurements.append(keys)
        identity = {
            "schema": PROFILE_SCHEMA,
            "csv_schema": CSV_SCHEMA,
            "device": asdict(device),
            "grid": [asdict(key) for key in keys],
            "overheads": [],
        }
        path = cache / digest(identity) / "profile.json"
        path.parent.mkdir(parents=True)
        records = [
            cost_model.Record(
                key,
                1 if available else None,
                "test supplement",
                None if available else "simulator unavailable",
            )
            for key in keys
        ]
        write_manifest(path, identity, records)
        return path, False

    monkeypatch.setattr("campaign_foundation.staged.initialize", initialize)
    agent = PlanAgent(
        lambda _, plan: (
            {**plan, "tile_elements": 32} if plan["tile_elements"] != 32 else None
        )
    )
    optimization = StagedOptimization(
        campaign,
        campaign_file,
        replace(
            settings,
            stage_mode="isolated",
            measurement_scenarios=4,
            convergence_cycles=2,
        ),
        *rest,
        adapter=agent,
        steps_factory=lambda cid: FakeSteps(
            report_with_first_time(
                campaign.config,
                100 if campaign.candidates()[0]["id"] == cid else 75,
            )
        ),
    )
    result = optimization.run()
    assert len(measurements) == 1
    assert len(agent.stages) == (3 if available else 2)
    assert result["evaluation_cycles"] == (2 if available else 1)
    if available:
        assert optimization.state["cycles"][0]["improved"]
    else:
        assert result["stop_reason"] == "incomplete_model_coverage"
        assert all(
            list(t["stage_status"].values()) == ["incomplete_coverage"]
            for t in optimization.state["cycles"]
        )


@pytest.mark.parametrize("improves", [False, True])
def test_plateau_spends_an_existing_slot_on_one_architecture_proposal(
    run_inputs, improves
):
    campaign, campaign_file, settings, *rest = run_inputs
    agent = PlanAgent(
        lambda stage, plan: without_identity(plan) if stage == "architecture" else None
    )
    optimization = StagedOptimization(
        campaign,
        campaign_file,
        replace(settings, stage_mode="isolated", architecture_on_plateau=True),
        *rest,
        adapter=agent,
        steps_factory=lambda cid: FakeSteps(
            report_with_first_time(
                campaign.config,
                75 if improves and campaign.candidates()[0]["id"] != cid else 100,
            )
        ),
    )
    result = optimization.run()
    stages = ["math", "architecture"] + (["dataflow"] if improves else [])
    assert [stage for stage, _ in agent.stages] == stages
    assert agent.stages[1][1]["max_ideas"] == 1
    assert result["optimization_cycles"] == len(stages) <= settings.max_cycles
    assert result["evaluation_cycles"] == 2
    assert optimization.state["cycles"][1]["improved"] is improves


@pytest.mark.parametrize("stage", ["dataflow", "tiling"])
def test_math_reformulation_allowed_by_default_in_every_stage(stage):
    tensor = cost_model.TensorType((128,), "float16")
    graph = cost_model.MathGraph(
        {"x": tensor},
        (
            cost_model.Node("scaled", "Muls", ("x",), tensor, attrs={"scalar": 1.0}),
            cost_model.Node("y", "Exp", ("scaled",), tensor),
        ),
        ("y",),
    )
    base = GraphPlan("case", graph, cost_model.Case("case"), 64)
    simplified = replace(graph, nodes=(replace(graph.nodes[-1], inputs=("x",)),))
    reference = OperatorPlan("reference", (base,))
    idea = OperatorPlan("simplify", (replace(base, graph=simplified),))
    _check_changes(stage, reference, idea)
    with pytest.raises(ValueError, match=f"outside the {stage} stage"):
        _check_changes(stage, reference, idea, restrict_stage_changes=True)
    invalid = replace(
        simplified,
        nodes=(
            replace(
                simplified.nodes[0],
                op="Cast",
                result=cost_model.TensorType((128,), "float32"),
            ),
        ),
    )
    with pytest.raises(ValueError, match="tensor interface"):
        _check_changes(
            stage, reference, OperatorPlan("invalid", (replace(base, graph=invalid),))
        )


def _plan_alternatives(case):
    items = []
    for name, fields in (("long", {"tile_elements": 128}), ("buffered", {"slots": 2})):
        items.append(
            {
                "id": name,
                "title": name,
                "affected_case_ids": [case.name],
                "cases": [asdict(replace(case, **fields))],
            }
        )
    return items


def test_undefined_prediction_uses_latency_only_for_selection(run_inputs):
    from campaign_foundation.staged_plans import rank_stage
    from cost_model.scoring import official_score

    optimization = StagedOptimization(*run_inputs)
    reference = optimization.reference
    case = reference.cases[0]
    ideas = _plan_alternatives(case)[:1]

    def rank(anchors):
        return rank_stage(
            "tiling", ideas, 2, reference, optimization.identity, optimization.model,
            model_only=True, scales=None, ub_capacity_fraction=0.8, score_anchors=anchors,
        )

    normal = {c.name: (200, 100) for c in reference.cases}
    evidence, selected = rank(normal)
    assert "latency_fallback" not in evidence
    assert selected["selection"]["predicted_official_score"] is not None
    timing = selected["selection"]["predictions"][0]["device_time_ns"]
    anchors = {**normal, case.name: (timing * 3, timing * 2)}
    assert official_score({case.name: timing}, {case.name: anchors[case.name]}) is None
    evidence, selected = rank(anchors)
    assert evidence["latency_fallback"]["variants"] == ["long"]
    assert evidence["evaluation"]["evaluation"]["ranking_metric"] == "latency"
    assert selected["idea"]["id"] == "long"
    assert selected["selection"]["predicted_official_score"] is None
    assert evidence["measurement_requests"] == []

    ideas.append(dict(ideas[0], id="missing", cases=[asdict(replace(case, tile_elements=32))]))
    evidence, selected = rank(anchors)
    assert selected is None
    assert evidence["status"] == "incomplete_coverage"
    assert "latency_fallback" not in evidence
    assert evidence["measurement_requests"]


def test_ascend_compile_notes_apply_to_910_cann_90_implementation_only(run_inputs):
    from campaign_foundation.execution import _role_prompt

    campaign = run_inputs.campaign
    work = campaign.root
    assert "DataCopyPad" not in _role_prompt(campaign, "implement", work)
    campaign.config = replace(campaign.config, cann_version="9.0.0")
    for extra in ("Selected CostModel contract", "Repair the implementation"):
        prompt = _role_prompt(campaign, "implement", work, extra)
        assert "q.template AllocTensor<T>()" in prompt
        assert "q.EnQue(t)" in prompt and "q.template EnQue" not in prompt
        assert "DataCopyPad(global, local, params)" in prompt
    assert "DataCopyPad" not in _role_prompt(campaign, "contract", work)
    campaign.config = replace(campaign.config, soc="Ascend310P3")
    assert "DataCopyPad" not in _role_prompt(campaign, "implement", work)


def test_measurement_policy_exports_unmeasured_plans_even_if_renamed(run_inputs):
    from campaign_foundation.staged_plans import (
        plan_fingerprint,
        plan_from_contract,
        rank_stage,
        read_reference,
    )

    _, campaign_file, settings, reference_file, profile_file, _ = run_inputs
    settings = replace(settings, selection_policy="measurement")
    identity = read_campaign(campaign_file)
    reference = read_reference(json.loads(reference_file.read_text()), identity)
    case = reference.cases[0]
    ideas = _plan_alternatives(case)
    measured = {plan_fingerprint(reference)}
    model = cost_model.CostModel(cost_model.Profile.load(profile_file))

    def rank_remaining():
        return rank_stage(
            "tiling",
            ideas,
            2,
            reference,
            identity,
            model,
            model_only=False,
            scales=None,
            ub_capacity_fraction=settings.ub_capacity_fraction,
            measured_plans=measured,
        )

    for _ in range(2):
        evidence, selected = rank_remaining()
        assert evidence["status"] == "selected for measurement"
        assert evidence["measurement_queue"][0]["candidate"] == selected["idea"]["id"]
        assert selected["selection"]["policy"] == "measurement"
        fingerprint = plan_fingerprint(plan_from_contract(selected, identity))
        assert fingerprint not in measured
        measured.add(fingerprint)
        for idea in ideas:
            idea["id"] += "-renamed"
    evidence, selected = rank_remaining()
    assert evidence["measurement_queue"] == [] and selected is None


def _verify_saved_winner(run_inputs, campaign, result):
    runner = Path(__file__).resolve().parents[2] / "scripts" / "run_optimization.py"
    verify = subprocess.run(
        [
            sys.executable,
            str(runner),
            "--verify",
            "--campaign",
            str(run_inputs[1]),
            "--root",
            str(campaign.root),
        ],
        cwd=campaign.root,
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(verify.stdout) == result
    baseline = campaign.candidates()[0]
    stale_result = {
        **result,
        "candidate": baseline["id"],
        "source": baseline["snapshot"],
        "source_sha256": baseline["sha256"],
        "report": baseline["report"],
        "official_score": baseline["score"],
        "report_sha256": file_digest(Path(baseline["report"])),
        "selected_contract": None,
        "selected_contract_sha256": None,
    }
    stale_path = campaign.root / "stale-result.json"
    stale_path.write_text(json.dumps(stale_result), encoding="utf-8")
    with pytest.raises(ValueError, match="best passing candidate"):
        verify_result(campaign, stale_path)


@pytest.mark.parametrize("model_name", ["crc", "recording"])
def test_stage_winners_feed_codegen_and_next_cycle(
    run_inputs, model_name, named_model, tmp_path
):
    campaign, campaign_file, settings, *rest = run_inputs
    config = tmp_path / "optimization.json"
    config.write_text(json.dumps({**asdict(settings), "cost_model": model_name}))
    agent = Agent()

    def steps_factory(candidate_id):
        report = valid_report(campaign.config)
        row = next(row for row in campaign.candidates() if row["id"] == candidate_id)
        if row["seq"] > 1:
            case = report["operators"][0]["cases"][0]
            case.update(elapsed_us=75, perf_score=2 / 3)
            performance = 25 * (2 / 3 + 0.5)
            score = 50 + performance
            report["operators"][0].update(performance_score=performance, score=score)
            report["summary"]["overall_score"] = report["overall_score"] = score
        return FakeSteps(report)

    optimization = StagedOptimization(
        campaign,
        campaign_file,
        OptimizationConfig.load(config),
        *rest,
        adapter=agent,
        steps_factory=steps_factory,
    )
    result = optimization.run()
    assert result["stop_reason"] == "convergence"
    assert result["official_score"] > 75
    assert result["evaluation_cycles"] == 2
    calibration = json.loads(Path(result["baseline_calibration"]["path"]).read_text())
    assert calibration["case_time_scales"] == agent.stages[0][1]["case_time_scales"]
    assert calibration["calibrated_score"] == calibration["official_score"]
    assert result["codex_tokens"] == 24
    assert result["selected_contract"]
    stages = [stage for stage, _ in agent.stages]
    assert stages == ["math", "dataflow", "tiling"] * 2
    assert (
        agent.stages[3][1]["reference"]
        == agent.contract["plan"]["variants"][0]["cases"]
    )
    assert agent.stages[3][1]["previous_cycles"][0]["prediction_feedback"]["cases"]
    budget = agent.stages[0][1]["resource_budget"]
    assert budget["usable_ub_bytes"] == optimization.model.profile.device.ub_bytes
    assert budget["profile_ub_bytes"] > budget["usable_ub_bytes"]
    assert result["target_achieved"] is False
    ranking = campaign.root / "optimization" / "cycle-1" / "tiling" / "ranking.json"
    ranked = json.loads(ranking.read_text())
    assert ranked["rejected"] == []
    assert ranked["contracts"]["source"]["cost_model"] == model_name
    assert bool(named_model) == (model_name == "recording")
    assert agent.stages[2][1]["math_changes_allowed"] is True
    assert "graph" in agent.stages[2][1]["allowed_changed_fields"]
    assert verify_result(campaign, optimization.result_path) == result
    _verify_saved_winner(run_inputs, campaign, result)
    assert optimization.run() == result
    assert len(agent.stages) == 6


def test_token_budget_can_publish_verified_baseline(run_inputs):
    campaign, campaign_file, settings, *rest = run_inputs
    agent = Agent()
    optimization = StagedOptimization(
        campaign,
        campaign_file,
        replace(settings, max_codex_tokens=1),
        *rest,
        adapter=agent,
        steps_factory=lambda _: FakeSteps(valid_report(campaign.config)),
    )
    result = optimization.run()
    assert result["stop_reason"] == "token_budget"
    assert result["evaluation_cycles"] == 1
    assert result["codex_tokens"] == 0
    assert not agent.stages


def test_target_is_confirmed_by_a_second_full_report(run_inputs):
    original, campaign_file, settings, *rest = run_inputs
    config = replace(original.config, target_score=75)
    campaign_file.write_text(json.dumps(asdict(config)))
    campaign = Campaign(original.root.with_name("confirmed-run"), config)
    agent = Agent()
    evaluations = []

    def steps_factory(candidate_id):
        evaluations.append(candidate_id)
        return FakeSteps(valid_report(config))

    optimization = StagedOptimization(
        campaign,
        campaign_file,
        settings,
        *rest,
        adapter=agent,
        steps_factory=steps_factory,
    )
    result = optimization.run()
    assert result["stop_reason"] == "target_score"
    assert evaluations == [result["candidate"]] * 3  # two evaluations and restoration
    assert not agent.stages
    assert verify_result(campaign, optimization.result_path) == result


def test_reference_rejects_changed_bound_baseline(run_inputs):
    campaign, campaign_file, settings, reference, profile, baseline = run_inputs
    kernel = next(baseline.rglob("*kernel.cpp"))
    document = json.loads(reference.read_text())
    document["source"] = {
        "files_sha256": {str(kernel.relative_to(baseline)): file_digest(kernel)}
    }
    reference.write_text(json.dumps(document))
    StagedOptimization(*run_inputs)
    kernel.write_text("changed after reference preparation")
    with pytest.raises(ValueError, match="reference baseline source mismatch"):
        StagedOptimization(*run_inputs)


def report_with_first_time(config, time):
    report = valid_report(config)
    case = report["operators"][0]["cases"][0]
    case.update(elapsed_us=time, perf_score=50 / time)
    performance = 25 * (50 / time + 0.5)
    report["operators"][0].update(performance_score=performance, score=50 + performance)
    report["summary"]["overall_score"] = report["overall_score"] = 50 + performance
    return report


@pytest.mark.parametrize(
    "candidate_times, accepted", [([99.7, 99.8], False), ([75, 75], True)]
)
def test_improvements_require_repeat_separation_and_a_minimum_gain(
    run_inputs, candidate_times, accepted
):
    campaign, campaign_file, settings, *rest = run_inputs
    calls = []
    per_id = {}

    def factory(candidate_id):
        row = next(r for r in campaign.candidates() if r["id"] == candidate_id)
        count = per_id.get(candidate_id, 0)
        per_id[candidate_id] = count + 1
        calls.append(row["seq"])
        time = 100 if row["seq"] == 1 else candidate_times[min(count, 1)]
        return FakeSteps(report_with_first_time(campaign.config, time))

    optimization = StagedOptimization(
        campaign,
        campaign_file,
        replace(settings, max_cycles=1, improvement_repeats=1),
        *rest,
        adapter=Agent(),
        steps_factory=factory,
    )
    result = optimization.run()
    trial = optimization.state["cycles"][0]
    assert calls == [1, 2, 1, 2, 2 if accepted else 1]
    assert trial["improved"] is accepted
    assert trial["acceptance"]["status"] == (
        "accepted" if accepted else "unconfirmed_improvement"
    )
    assert result["candidate"] == campaign.candidates()[int(accepted)]["id"]
    assert verify_result(campaign, optimization.result_path) == result
    assert optimization.run() == result
    assert calls == [1, 2, 1, 2, 2 if accepted else 1]


def test_no_acceptance_without_confirmation_capacity(run_inputs):
    original, campaign_file, settings, *rest = run_inputs
    config = replace(original.config, max_cycles=2)
    campaign_file.write_text(json.dumps(asdict(config)))
    campaign = Campaign(original.root.with_name("budget-run"), config)
    campaign.host_lock, campaign.host_marker = original.host_lock, original.host_marker

    def factory(candidate_id):
        row = next(r for r in campaign.candidates() if r["id"] == candidate_id)
        return FakeSteps(
            report_with_first_time(campaign.config, 100 if row["seq"] == 1 else 75)
        )

    optimization = StagedOptimization(
        campaign,
        campaign_file,
        replace(settings, max_cycles=1, improvement_repeats=1),
        *rest,
        adapter=Agent(),
        steps_factory=factory,
    )
    result = optimization.run()
    assert result["official_score"] == 75
    assert (
        optimization.state["cycles"][0]["acceptance"]["status"]
        == "insufficient_confirmation_budget"
    )
    assert verify_result(campaign, optimization.result_path) == result


def test_isolated_stages_are_measured_separately(run_inputs):
    original, campaign_file, settings, *rest = run_inputs
    config = replace(original.config, max_candidates=4, max_cycles=8)
    campaign_file.write_text(json.dumps(asdict(config)))
    campaign = Campaign(original.root.with_name("isolated-run"), config)
    campaign.host_lock, campaign.host_marker = original.host_lock, original.host_marker
    agent = Agent()

    def factory(candidate_id):
        row = next(r for r in campaign.candidates() if r["id"] == candidate_id)
        return FakeSteps(
            report_with_first_time(campaign.config, 100 - 10 * (row["seq"] - 1))
        )

    optimization = StagedOptimization(
        campaign,
        campaign_file,
        replace(settings, stage_mode="isolated"),
        *rest,
        adapter=agent,
        steps_factory=factory,
    )
    result = optimization.run()
    assert result["optimization_cycles"] == 3
    assert [stage for stage, _ in agent.stages] == ["math", "dataflow", "tiling"]
    assert all(len(trial["stages"]) == 1 for trial in optimization.state["cycles"])


def test_confirmation_resumes_after_parent_worker_interruption(run_inputs):
    campaign, campaign_file, settings, *rest = run_inputs
    counts = {}
    agent = Agent()

    class InterruptedSteps(FakeSteps):
        def evaluate(self, snapshot, report):
            raise KeyboardInterrupt("simulated worker death before report")

    def factory(candidate_id):
        row = next(r for r in campaign.candidates() if r["id"] == candidate_id)
        counts[candidate_id] = counts.get(candidate_id, 0) + 1
        report = report_with_first_time(campaign.config, 100 if row["seq"] == 1 else 75)
        if row["seq"] == 1 and counts[candidate_id] == 2:
            return InterruptedSteps(report)
        return FakeSteps(report)

    optimization = StagedOptimization(
        campaign,
        campaign_file,
        replace(settings, max_cycles=1, improvement_repeats=1),
        *rest,
        adapter=agent,
        steps_factory=factory,
    )
    with pytest.raises(KeyboardInterrupt):
        optimization.run()
    result = optimization.run()
    assert result["evaluation_cycles"] == 5
    assert optimization.state["cycles"][0]["improved"] is True
    assert len(agent.stages) == 3
    assert verify_result(campaign, optimization.result_path) == result


@pytest.mark.parametrize("restore_fails", [False, True])
def test_publication_restores_winner_and_reports_completion(run_inputs, restore_fails):
    campaign, campaign_file, settings, *rest = run_inputs
    installed = []

    class Steps(FakeSteps):
        def install(self, snapshot):
            installed.append(str(snapshot))
            # Baseline and trial have been evaluated before final restoration.
            if restore_fails and len(installed) == 3:
                raise RuntimeError("restore failed")

    optimization = StagedOptimization(
        campaign,
        campaign_file,
        replace(settings, max_cycles=1),
        *rest,
        adapter=Agent(),
        steps_factory=lambda _: Steps(valid_report(campaign.config)),
    )
    if restore_fails:
        with pytest.raises(RuntimeError, match="restore failed"):
            optimization.run()
        assert not optimization.result_path.exists()
        return
    result = optimization.run()
    assert installed[-2] != result["source"]  # rejected trial was installed last
    assert installed[-1] == result["source"]
    assert result["winner_restored"] is True
    status = json.loads((campaign.root / "status.json").read_text())
    assert status["complete"] is True
    assert status["optimization"]["target_achieved"] is False
    before = installed[:]
    assert optimization.run() == result
    assert installed == before


def test_cost_model_name_in_config(tmp_path):
    path = Path(__file__).resolve().parents[2] / "config" / "optimization.json"
    document = json.loads(path.read_text())
    assert document.pop("cost_model") == "crc"
    config = tmp_path / "optimization.json"
    config.write_text(json.dumps(document))
    assert OptimizationConfig.load(config).cost_model == "crc"
    for invalid in ("unknown", "", None, []):
        config.write_text(json.dumps({**document, "cost_model": invalid}))
        with pytest.raises(
            ValueError, match=r"unknown cost_model.*available: .*\bcrc\b"
        ):
            OptimizationConfig.load(config)


@pytest.fixture
def named_model(monkeypatch):
    calls = []

    class RecordingModel:
        def __init__(self, profile):
            self.profile = profile

        def evaluate_plans(self, plans, **kwargs):
            calls.append(self.profile.fingerprint)
            return cost_model.CostModel(self.profile).evaluate_plans(plans, **kwargs)

    monkeypatch.setitem(
        COST_MODELS,
        "recording",
        lambda profile, config: CostModelBackend(RecordingModel),
    )
    return calls


def test_selected_model_survives_supplemental_measurements(run_inputs, named_model):
    campaign, campaign_file, config, *rest = run_inputs
    run = StagedOptimization(
        campaign, campaign_file, replace(config, cost_model="recording"), *rest
    )
    assert named_model == [run.base_profile.fingerprint]
    assert run.inputs["config"]["cost_model"] == "recording"
    key = cost_model.Primitive.tile("Exp", "float32", "float32", 128, 32)
    supplement = cost_model.Profile(
        run.base_profile.device, [cost_model.Record(key, 10, "test calibration")], "new"
    )
    assert run.merge_measurements(supplement)
    assert run.model.profile.lookup(key).ns == 10
    assert run.model.profile.device.ub_bytes == run.ub_budget["usable_ub_bytes"]
    run.model.evaluate_plans((run.reference,))
    assert named_model[-1] == digest([run.base_profile.fingerprint, "new"])


@pytest.mark.parametrize(
    "recommendation",
    [{}, {"recommended_idea_id": "missing", "selection_reason": "stale"}],
)
def test_code_first_prefers_cases_with_more_measured_headroom(recommendation):
    from types import SimpleNamespace

    from campaign_foundation.staged_plans import code_first_select

    campaign = SimpleNamespace(
        case_ids=("fast", "slow"), rows=(([], [], {}), ([], [], {}))
    )
    proposal = {
        "ideas": [
            {"id": "first", "affected_case_ids": ["fast"]},
            {"id": "second", "affected_case_ids": ["slow"]},
        ],
        **recommendation,
    }
    evidence, contract = code_first_select(
        proposal,
        campaign,
        {"fast": 10, "slow": 100},
        {"fast": (100, 10), "slow": (100, 10)},
    )
    assert evidence["selected_idea_id"] == "second"
    assert contract["idea"] == proposal["ideas"][1]
    assert contract["selection"]["basis"] == "case_headroom"
