# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Standalone CLI integration with a project layout and a deterministic test evaluator."""

import json
import subprocess
import sys
from dataclasses import asdict, replace
from pathlib import Path

import pytest
from campaign_foundation.config import StandaloneConfig, load_optimization_campaign
from campaign_foundation.report import ReportError, validate_success_report
from campaign_foundation.state import Campaign, _digest

from cost_model import CostModel, Profile, Record
from cost_model.cli import parse_handoff, read_handoff
from cost_model.profile import CSV_SCHEMA, SCHEMA, digest, file_digest, write_manifest
from examples.fake_exp import FAKE_DEVICE

PLUGIN = Path(__file__).resolve().parents[2]


def write(path, data):
    path.write_text(json.dumps(data))
    return path


@pytest.fixture
def standalone(tmp_path):
    adapter = tmp_path / "adapter.py"
    adapter.write_text("""import json, shutil, sys
from pathlib import Path
stage = sys.argv[1]
cfg = json.loads(Path(sys.argv[3]).read_text())
if stage == "build":
    shutil.copyfile("kernel.asc", "built")
elif stage == "install":
    shutil.copyfile("built", Path(__file__).with_name("installed"))
else:
    source = Path(__file__).with_name("installed").read_text()
    results = [{"case_id": c["case_id"], "passed": "compute();" in source,
                "elapsed_us": 10 if "cores = 2" in source else 40} for c in cfg["cases"]]
    Path(sys.argv[5]).write_text(json.dumps({"operator": cfg["operator"], "cases": results}))
""")
    return write(
        tmp_path / "standalone.json",
        dict(
            evaluation_backend="standalone",
            campaign_id="test",
            operator="CustomExp",
            description="Compute elementwise exp.",
            soc="Ascend910B1",
            cann_version="test",
            device="0",
            max_cycles=5,
            max_candidates=2,
            target_score=99,
            adapter=adapter.name,
            adapter_sha256=file_digest(adapter),
            cases=[
                dict(
                    case_id=name,
                    input_shape=[[512]],
                    dtype=["float16"],
                    baseline_us=100,
                    target_us=2,
                )
                for name in ("tiny", "tail")
            ],
        ),
    )


def _kernel_checks():
    items = []
    for kind, token in (
        ("tiling", "cores = 2"),
        ("graph", "compute();"),
        ("allocation", "allocate();"),
        ("synchronization", "synchronize();"),
    ):
        items.append(dict(kind=kind, path="kernel.asc", contains=token))
    return items


def _build_standalone_profile(config, plan, tmp_path):
    device = replace(FAKE_DEVICE, soc=config.soc, vector_cores=2)
    estimate = CostModel(Profile(device, ())).evaluate_plans((plan,)).variants[0]
    records = [
        Record(key, 2, "test calibration")
        for key in sorted({use.primitive for use in estimate.cases[0].costs})
    ]
    identity = dict(
        schema=SCHEMA,
        csv_schema=CSV_SCHEMA,
        device=asdict(device),
        grid=[asdict(r.key) for r in records],
        overheads=[],
    )
    profile = tmp_path / digest(identity) / "profile.json"
    profile.parent.mkdir()
    write_manifest(profile, identity, records)
    return profile


def _prepare_two_core_contract(tmp_path, baseline, group, config, handoff, reference):
    alt = tmp_path / "alternative"
    alt.mkdir()
    (alt / "kernel.asc").write_text(baseline.replace("cores = 1", "cores = 2"))
    group.update(tiles_per_core=1, cores=2)
    proposal = write(
        tmp_path / "proposal.json",
        dict(
            id="two-cores",
            title="Split tiles across two cores",
            affected_case_ids=config.case_ids,
            cases=[asdict(case) for case in parse_handoff(handoff)[0].cases],
        ),
    )
    contracts = json.loads(reference.read_text())
    contracts["ideas"] = [json.loads(proposal.read_text())]
    batch = write(tmp_path / "ideas.json", contracts)
    return alt, batch, proposal


def _check_offline_selection(standalone, profile, batch):
    offline = json.loads(
        subprocess.check_output(
            [
                sys.executable,
                "-m",
                "cost_model.contracts",
                "--campaign",
                str(standalone),
                "--profile",
                str(profile),
                "--contracts",
                str(batch),
                "--model-only",
            ],
            cwd=PLUGIN,
            text=True,
        )
    )
    assert offline["evaluation"]["ranking_metric"] == "official_score"
    assert offline["selected_idea_id"] == "two-cores"
    winner = next(
        variant
        for variant in offline["evaluation"]["variants"]
        if variant["name"] == "two-cores"
    )
    contributions = [
        (70_000 - 2_000) / (case["time_ns"] + 70_000 - 2 * 2_000)
        for case in winner["cases"]
    ]
    assert winner["predicted_official_score"] == pytest.approx(
        50 + 50 * sum(contributions) / len(contributions)
    )


def _standalone_alternative_settings(tmp_path, proposal, alt):
    manifest = write(
        tmp_path / "alternatives.json",
        dict(
            stage="tiling",
            proposal=proposal.name,
            proposal_sha256=file_digest(proposal),
            source=alt.name,
            source_sha256=_digest(alt),
            source_checks=_kernel_checks(),
        ),
    )
    settings = json.loads((PLUGIN / "config/optimization.json").read_text())
    settings.update(
        profiled_alternative=manifest.name, max_cycles=1, stage_mode="combined"
    )
    options = write(tmp_path / "options.json", settings)
    return options


def _assert_standalone_winner(result, alt, tmp_path, cli, root):
    assert result["evaluation_backend"] == "standalone"
    assert result["official_score"] == pytest.approx(
        50 + 50 * (70 - 2) / (10 + 70 - 2 * 2)
    )
    assert result["accepted_candidates"] == [1, 2]
    assert result["winner_restored"] and result["realization"]["source_files"] == {
        "kernel.asc": file_digest(alt / "kernel.asc")
    }
    assert (tmp_path / "installed").read_text() == (alt / "kernel.asc").read_text()
    assert not (Path(result["source"]) / "built").exists()
    assert json.loads(cli("run_optimization.py", "--root", root, "--verify")) == result
    report_path = Path(result["report"])
    altered = json.loads(report_path.read_text())
    altered["cases"][0]["elapsed_us"] += 1
    write(report_path, altered)
    with pytest.raises(subprocess.CalledProcessError):
        cli("run_optimization.py", "--root", root, "--verify")


def _standalone_template_plan(config, tmp_path):
    handoff = json.loads((PLUGIN / "examples/device_plan.json").read_text())
    handoff["case_ids"] = list(config.case_ids)
    variant = handoff["variants"][0]
    (template,) = variant["cases"]
    (group,) = template["phases"][0]["groups"]
    group.update(tiles_per_core=2, cores=1)
    variant["cases"] = [dict(template, name=name) for name in config.case_ids]
    plan_file = write(tmp_path / "plan.json", handoff)
    (plan,) = read_handoff(plan_file)
    return handoff, group, plan_file, plan


def test_standalone_promotion_and_verification(tmp_path, standalone):
    config = load_optimization_campaign(standalone)
    source = tmp_path / "source"
    source.mkdir()
    baseline = "int cores = 1;\ncompute();\nallocate();\nsynchronize();\n"
    (source / "kernel.asc").write_text(baseline)
    handoff, group, plan_file, plan = _standalone_template_plan(config, tmp_path)
    profile = _build_standalone_profile(config, plan, tmp_path)

    def cli(script, *args):
        return subprocess.check_output(
            [
                sys.executable,
                str(PLUGIN / "scripts" / script),
                "--campaign",
                str(standalone),
                *map(str, args),
            ],
            text=True,
        )

    reference = tmp_path / "reference.json"
    cli(
        "prepare_reference.py",
        "--baseline-source",
        source,
        "--plan",
        plan_file,
        "--output",
        reference,
    )
    assert json.loads(reference.read_text())["source"]["files_sha256"] == {
        "kernel.asc": file_digest(source / "kernel.asc")
    }

    alt, batch, proposal = _prepare_two_core_contract(
        tmp_path, baseline, group, config, handoff, reference
    )
    _check_offline_selection(standalone, profile, batch)
    options = _standalone_alternative_settings(tmp_path, proposal, alt)
    root = tmp_path / "run"
    result = json.loads(
        cli(
            "run_optimization.py",
            "--root",
            root,
            "--baseline-source",
            source,
            "--profile",
            profile,
            "--reference",
            reference,
            "--config",
            options,
        )
    )
    _assert_standalone_winner(result, alt, tmp_path, cli, root)


@pytest.mark.parametrize(
    "change", ["missing", "duplicate", "wrong_operator", "failed", "nan", "zero"]
)
def test_standalone_report_gate(tmp_path, standalone, change):
    cfg = load_optimization_campaign(standalone)
    cases = [dict(case_id=name, passed=True, elapsed_us=5) for name in cfg.case_ids]
    report = dict(operator=cfg.operator, cases=cases)
    if change == "missing":
        cases.pop()
    elif change == "duplicate":
        cases[1] = cases[0]
    elif change == "wrong_operator":
        report["operator"] = "different"
    elif change == "failed":
        cases[0]["passed"] = False
    else:
        cases[0]["elapsed_us"] = float(change) if change == "nan" else 0
    with pytest.raises(ReportError):
        validate_success_report(write(tmp_path / "report.json", report), cfg)


def test_pinned_adapter_and_cases(tmp_path, standalone):
    cfg = load_optimization_campaign(standalone)
    Path(cfg.adapter).write_text("changed")
    with pytest.raises(ValueError, match="SHA256 mismatch"):
        cfg.verify_sources()
    with pytest.raises(ValueError, match="unique"):
        StandaloneConfig(**{**asdict(cfg), "cases": [cfg.cases[0]] * 2})


def test_standalone_target_must_be_faster_than_scoring_baseline(standalone):
    data = json.loads(standalone.read_text())
    data["cases"][0]["target_us"] = 70
    with pytest.raises(ValueError, match=r"0\.7 \* baseline_us > target_us"):
        load_optimization_campaign(write(standalone, data))


def test_agent_uses_project_layout(tmp_path, standalone):
    from campaign_foundation.execution import _role_prompt

    cfg = load_optimization_campaign(standalone)
    campaign = Campaign(tmp_path / "run", cfg)
    for role in ("explore", "contract", "implement"):
        prompt = _role_prompt(campaign, role, tmp_path)
        assert cfg.adapter in prompt and cfg.description in prompt
        assert "csrc/ops" not in prompt


def test_310p3_projection_uses_plan_roles_only_when_requested(tmp_path, standalone):
    from campaign_foundation.execution import _role_prompt
    from campaign_foundation.staged import OptimizationConfig, _supported_stage_config

    raw = json.loads(standalone.read_text())
    raw.update(soc="Ascend310P3", dsl="ascend-c", projection_310p3_platform="platform")
    cfg = load_optimization_campaign(write(standalone, raw))
    assert Path(cfg.projection_310p3_platform) == standalone.parent / "platform"
    campaign = Campaign(tmp_path / "model-run", cfg)
    assert "complete execution plan objects" in _role_prompt(campaign, "explore", tmp_path)
    plugin = Path(__file__).resolve().parents[2]
    opt = OptimizationConfig.load(plugin / "config/optimization.json")
    assert not _supported_stage_config(opt, cfg.soc, cfg.dsl, cfg.projection_310p3_platform).code_first
    assert _supported_stage_config(opt, cfg.soc, cfg.dsl).code_first
    raw["dsl"] = "triton"
    with pytest.raises(ValueError, match="Ascend C"):
        load_optimization_campaign(write(standalone, raw))


def _seal_python_reference(tmp_path, standalone, baseline):
    reference = tmp_path / "reference.json"
    subprocess.run(
        [
            sys.executable,
            str(PLUGIN / "scripts/prepare_reference.py"),
            "--campaign",
            str(standalone),
            "--baseline-source",
            str(baseline),
            "--output",
            str(reference),
        ],
        check=True,
    )
    sealed = json.loads(reference.read_text())
    assert sealed["reference"] == []
    assert sealed["source"]["files_sha256"] == {
        "kernel.py": file_digest(baseline / "kernel.py")
    }
    return reference


def _write_empty_profile(cfg, tmp_path):
    identity = dict(
        schema=SCHEMA,
        csv_schema=CSV_SCHEMA,
        device=asdict(replace(FAKE_DEVICE, soc=cfg.soc)),
        grid=[],
        overheads=[],
    )
    profile = tmp_path / digest(identity) / "profile.json"
    profile.parent.mkdir()
    write_manifest(profile, identity, [])
    return profile


def _python_kernel_agent(base_agent, settings):
    class PythonAgent(base_agent):
        def role(self, name, workspace, extra):
            if name == "explore":
                inputs = json.loads(extra)
                assert inputs["max_ideas"] == settings.ideas_per_stage[inputs["stage"]]
                handoff = {}
                if inputs["stage"] == "math":
                    ideas = [
                        {"id": "double-buffer", "title": "Add a transfer buffer"},
                        {"id": "larger-block", "title": "Increase the block size"},
                    ]
                    handoff.update(
                        recommended_idea_id="larger-block",
                        selection_reason="Small blocks dominate the measured scheduling overhead.",
                    )
                else:
                    assert inputs["stage"] == "dataflow"
                    parent = Path(inputs["parent_snapshot"])
                    assert (parent / "kernel.py").read_text() == "block = 2\n"
                    ideas = []
                write(workspace / "handoff.json", dict(handoff, ideas=ideas))
            else:
                assert name == "implement"
                chosen = json.loads(
                    (workspace.parent / "crc-selected-contract.json").read_text()
                )
                assert chosen["idea"]["id"] == "larger-block"
                assert chosen["selection"]["basis"] == "agent_recommendation"
                assert "scheduling overhead" in chosen["selection"]["reason"]
                (workspace / "kernel.py").write_text("block = 2\n")
            return self._complete(workspace)

    return PythonAgent


def test_code_first_python_winner_survives_restart(tmp_path, standalone):
    from campaign_foundation.execution import _role_prompt
    from campaign_foundation.staged import (
        OptimizationConfig,
        StagedOptimization,
        verify_result,
    )
    from test_foundation import FakeSteps
    from test_staged import Agent

    data = json.loads(standalone.read_text())
    data.update(soc="Ascend310P3", dsl="triton", max_candidates=3)
    write(standalone, data)
    cfg = load_optimization_campaign(standalone)
    campaign = Campaign(tmp_path / "run", cfg)
    prompt = _role_prompt(campaign, "implement", tmp_path)
    assert "its own triton device kernel" in prompt
    campaign.host_lock = tmp_path / "host.lock"
    campaign.host_marker = tmp_path / "host.json"
    baseline = tmp_path / "source"
    baseline.mkdir()
    (baseline / "kernel.py").write_text("block = 1\n")
    reference = _seal_python_reference(tmp_path, standalone, baseline)

    profile = _write_empty_profile(cfg, tmp_path)
    settings = replace(
        OptimizationConfig.load(PLUGIN / "config/optimization.json"),
        selection_policy="measurement",
        stage_mode="combined",
        device_profile_cases=0,
        improvement_repeats=0,
        max_cycles=2,
        max_codex_tokens=0,
    )

    PythonAgent = _python_kernel_agent(Agent, settings)

    def steps(candidate_id):
        row = next(r for r in campaign.candidates() if r["id"] == candidate_id)
        code = (Path(row["snapshot"]) / "kernel.py").read_text()
        elapsed = 10 if code == "block = 2\n" else 40
        cases = [
            dict(case_id=name, passed=True, elapsed_us=elapsed) for name in cfg.case_ids
        ]
        return FakeSteps(dict(operator=cfg.operator, cases=cases))

    def runner():
        return StagedOptimization(
            campaign,
            standalone,
            settings,
            reference,
            profile,
            baseline,
            adapter=PythonAgent(),
            steps_factory=steps,
        )

    interrupted = runner()

    def interrupt_before_publication(winner, reason):
        raise KeyboardInterrupt

    interrupted.publish_result = interrupt_before_publication
    with pytest.raises(KeyboardInterrupt):
        interrupted.run()
    resumed = runner()
    result = resumed.run()
    assert result["accepted_candidates"] == [1, 2]
    assert result["evaluation_cycles"] == 2
    assert result["winner_restored"]
    assert resumed.state["cycles"][1]["stage_status"] == {"dataflow": "no_ideas"}
    assert verify_result(campaign, resumed.result_path) == result
