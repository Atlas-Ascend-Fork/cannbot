# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Regression checks for baseline recovery and campaign launch signals."""

import importlib.util
import json
import sqlite3
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from campaign_foundation import cli
from campaign_foundation.executables import executable_path
from campaign_foundation.execution import BaselineGenerator
from campaign_foundation.operator_identity import operator_symbol
from campaign_foundation.search import EvolutionSearch
from campaign_foundation.state import Campaign, _digest
from test_foundation import make_campaign, source_fixture, task_hashes, valid_report
from test_search import Agent, setup, source_tree


def _baseline_cli(tmp_path, monkeypatch, *, generated, repair_succeeds):
    campaign, source, config = make_campaign(tmp_path)
    if generated:
        source = campaign.root / "generation" / "baseline"
    source_tree(source)
    (source / "CONTRACT.md").write_text("EXP contract")
    plugin = source / "csrc/ops/exp/op_plugin/exp.cpp"
    plugin.write_text("bad plugin")
    first = campaign.submit(source)

    class Steps:
        def __init__(self, campaign, candidate_id, **_):
            self.campaign, self.candidate_id = campaign, candidate_id

        @staticmethod
        def evaluate(snapshot, report_path):
            report_path.write_text(json.dumps(valid_report(config)))

        def build(self, snapshot):
            if self.candidate_id == first or not repair_succeeds:
                raise RuntimeError("build exited 1")

        def install(self, snapshot):
            pass

        def diagnose(self, snapshot, reason):
            diagnosis = self.campaign.root / "diagnosis" / self.candidate_id
            diagnosis.mkdir(parents=True)
            (diagnosis / "DIAGNOSIS.md").write_text("Fix the plugin arguments")

    class Codex:
        def __init__(self, campaign, executable):
            pass

        @staticmethod
        def role(name, workspace, extra):
            assert name == "implement"
            assert "DIAGNOSIS.md" in extra
            (workspace / "csrc/ops/exp/op_plugin/exp.cpp").write_text("fixed plugin")

    monkeypatch.setattr(cli, "CannBenchSteps", Steps)
    monkeypatch.setattr(cli, "CodexAdapter", Codex)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "campaign_foundation.cli",
            "baseline",
            "--config",
            str(tmp_path / "config.json"),
            "--root",
            str(campaign.root),
        ],
    )
    (tmp_path / "config.json").write_text(json.dumps(config.__dict__))
    return campaign, first


def test_baseline_repairs_failed_generated_build_and_returns_success(
    tmp_path, monkeypatch
):
    campaign, first = _baseline_cli(
        tmp_path, monkeypatch, generated=True, repair_succeeds=True
    )
    cli.main()
    failed, repaired = campaign.candidates()
    assert failed["id"] == first and failed["state"] == "failed"
    assert repaired["state"] == "succeeded" and repaired["score"] == 75
    assert _digest(Path(failed["snapshot"])) == failed["sha256"]
    assert (
        Path(failed["snapshot"]) / "csrc/ops/exp/op_plugin/exp.cpp"
    ).read_text() == "bad plugin"
    assert (
        Path(repaired["snapshot"]) / "csrc/ops/exp/op_plugin/exp.cpp"
    ).read_text() == "fixed plugin"


@pytest.mark.parametrize(
    ("generated", "repair_succeeds", "count"),
    [
        (False, True, 1),
        (True, False, 2),
    ],
)
def test_baseline_returns_failure_without_passing_candidate(
    tmp_path, monkeypatch, generated, repair_succeeds, count
):
    campaign, _ = _baseline_cli(
        tmp_path, monkeypatch, generated=generated, repair_succeeds=repair_succeeds
    )
    assert cli.run() == 1
    assert len(campaign.candidates()) == count
    assert all(row["state"] == "failed" for row in campaign.candidates())


def _operator_campaign(tmp_path, operator):
    base = source_fixture(tmp_path)
    symbol = operator_symbol(operator)
    rel_path = f"level1/{symbol}"
    bench = Path(base.bench_checkout)
    task = bench / "tasks" / rel_path
    task.mkdir(parents=True)
    (task / "cases.csv").write_text(f"operator,case_id\n{operator},1\n{operator},2\n")
    (task / "cases.yaml").write_text(
        f"cases:\n- operator: {operator}\n  case_id: 1\n- operator: {operator}\n  case_id: 2\n"
    )
    for name in ("proto.yaml", "golden.py", "desc.md"):
        (task / name).write_text(f"{operator} {name}")
    subprocess.run([executable_path("git"), "-C", str(bench), "add", "."], check=True)
    subprocess.run(
        [
            executable_path("git"),
            "-C",
            str(bench),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=t@example.com",
            "commit",
            "-qm",
            "operator task",
        ],
        check=True,
    )
    config = replace(
        base,
        campaign_id=f"{symbol}-campaign",
        operator=operator,
        rel_path=rel_path,
        case_ids=(f"{rel_path}_1", f"{rel_path}_2"),
        bench_commit=subprocess.check_output(
            [executable_path("git"), "-C", str(bench), "rev-parse", "HEAD"], text=True
        ).strip(),
        task_hashes=task_hashes(task),
    )
    config.verify_sources()
    return Campaign(tmp_path / "campaign", config), config


def _submit_broken_package(campaign, prefix, operator):
    source = campaign.root / "generation" / "baseline"
    op = source / "csrc/ops" / f"{prefix}{operator_symbol(operator)}"
    for part in ("op_kernel", "op_host", "op_api", "op_plugin"):
        directory = op / part
        directory.mkdir(parents=True)
        (
            directory
            / (
                f"{operator_symbol(operator)}_kernel.cpp"
                if part == "op_kernel"
                else f"{operator_symbol(operator)}.cpp"
            )
        ).write_text("operator source")
    (source / "CONTRACT.md").write_text("operator contract")
    (source / "build.sh").write_text("broken packaging")
    first = campaign.submit(source)
    return first


@pytest.mark.parametrize(("operator", "prefix"), [("Add", ""), ("Conv2D", "bench_")])
def test_generated_operator_repairs_packaging_build_failure(
    tmp_path, monkeypatch, operator, prefix
):
    campaign, config = _operator_campaign(tmp_path, operator)
    first = _submit_broken_package(campaign, prefix, operator)

    class Steps:
        def __init__(self, campaign, candidate_id, **_):
            self.campaign, self.candidate_id = campaign, candidate_id

        @staticmethod
        def build(snapshot):
            if (snapshot / "build.sh").read_text() == "broken packaging":
                raise RuntimeError("build exited 1")

        @staticmethod
        def evaluate(snapshot, report_path):
            report_path.write_text(json.dumps(valid_report(config)))

        def install(self, snapshot):
            pass

        def diagnose(self, snapshot, reason):
            path = self.campaign.root / "diagnosis" / self.candidate_id
            path.mkdir(parents=True)
            (path / "DIAGNOSIS.md").write_text("Correct build.sh")

    class Codex:
        def __init__(self, campaign, executable):
            pass

        @staticmethod
        def role(name, workspace, extra):
            assert name == "implement" and "DIAGNOSIS.md" in extra
            (workspace / "build.sh").write_text("fixed packaging")

    monkeypatch.setattr(cli, "CannBenchSteps", Steps)
    monkeypatch.setattr(cli, "CodexAdapter", Codex)
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(config.__dict__))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "campaign_foundation.cli",
            "baseline",
            "--config",
            str(config_path),
            "--root",
            str(campaign.root),
        ],
    )
    cli.main()
    failed, repaired = campaign.candidates()
    assert failed["id"] == first and failed["state"] == "failed"
    assert repaired["state"] == "succeeded"
    assert (Path(repaired["snapshot"]) / "build.sh").read_text() == "fixed packaging"
    assert (Path(failed["snapshot"]) / "build.sh").read_text() == "broken packaging"


def test_generation_corrects_missing_operator_files_before_submission(tmp_path):
    campaign, config = _operator_campaign(tmp_path, "Add")
    calls = []

    class Codex:
        executable = "fake-codex"

        @staticmethod
        def role(name, workspace, extra=""):
            calls.append((name, extra))
            if name == "contract":
                (workspace / "CONTRACT.md").write_text("operator contract")
                return
            root = workspace / "csrc/ops/add"
            parts = (
                ("op_kernel",)
                if len(calls) == 2
                else ("op_host", "op_api", "op_plugin")
            )
            for part in parts:
                directory = root / part
                directory.mkdir(parents=True, exist_ok=True)
                (
                    directory / ("add_kernel.cpp" if part == "op_kernel" else "add.cpp")
                ).write_text("source")

    cid = BaselineGenerator(campaign, Codex()).generate()
    assert campaign.candidates()[0]["id"] == cid
    assert [name for name, _ in calls] == ["contract", "implement", "implement"]
    assert "source validation failed for Add" in calls[-1][1]


def test_generation_does_not_accept_unchanged_sample_operator(tmp_path):
    campaign, config = _operator_campaign(tmp_path, "Add")
    scaffold = Path(config.bench_checkout) / "examples/aclnn_launch_example"
    op = scaffold / "csrc/ops/add"
    for part in ("op_kernel", "op_host", "op_api", "op_plugin"):
        directory = op / part
        directory.mkdir(parents=True)
        (
            directory / ("add_kernel.cpp" if part == "op_kernel" else "add.cpp")
        ).write_text("sample")
    calls = []

    class Codex:
        executable = "fake-codex"

        @staticmethod
        def role(name, workspace, extra=""):
            calls.append((name, extra))
            if name == "contract":
                (workspace / "CONTRACT.md").write_text("operator contract")
            elif len(calls) == 2:
                (workspace / "csrc/ops/add/README.md").write_text(
                    "sample notes updated"
                )
            elif len(calls) == 3:
                (workspace / "csrc/ops/add/op_kernel/add_kernel.cpp").write_text(
                    "new implementation"
                )

    cid = BaselineGenerator(campaign, Codex()).generate()
    assert campaign.candidates()[0]["id"] == cid
    assert [name for name, _ in calls] == ["contract", "implement", "implement"]
    assert "unchanged from scaffold" in calls[-1][1]
    assert (
        Path(campaign.candidates()[0]["snapshot"])
        / "csrc/ops/add/op_kernel/add_kernel.cpp"
    ).read_text() == "new implementation"


def test_unrepeated_near_tie_is_provisional(tmp_path):
    campaign, settings = setup(tmp_path, target=90)
    settings = type(settings)(
        **{**settings.__dict__, "max_near_tie_repeats_per_candidate": 0}
    )
    parent_source = tmp_path / "parent"
    child_source = tmp_path / "child"
    source_tree(parent_source)
    source_tree(child_source)
    parent = campaign.submit(parent_source)
    child = campaign.submit(child_source)
    with sqlite3.connect(campaign.db) as conn:
        conn.execute(
            "UPDATE candidates SET state='succeeded',score=79.55 WHERE id=?", (parent,)
        )
        conn.execute(
            "UPDATE candidates SET state='succeeded',score=79.72 WHERE id=?", (child,)
        )
    search = EvolutionSearch(campaign, settings, Agent())
    search.data["branches"] = [{"candidate": child, "parent": parent}]
    assert search.is_provisional(child)
    search.retain_candidates()
    assert (
        search.data["branches"][0]["decision"]
        == "provisional near tie; not a confirmed gain"
    )
    assert search.best_candidate()["id"] == parent


def assert_launcher_rejected(launcher, diagnostic):
    command = [sys.executable, launcher.__file__, *sys.argv[1:]]
    with subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    ) as process:
        _, error = process.communicate(timeout=30)
    assert process.returncode == 2, error
    assert diagnostic in error


def _launch_config(tmp_path):
    config = tmp_path / "campaign.json"
    config.write_text(
        json.dumps(
            {
                "campaign_id": "exp",
                "max_cycles": 6,
                "target_score": 85,
                "case_ids": ["level1/exp_1"],
            }
        )
    )
    return config


def _launch_args(monkeypatch, config, root, template, option, settings):
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_full_campaign.py",
            "--config",
            str(config),
            "--root",
            str(root),
            "--search-template",
            str(template),
            option,
            str(settings),
        ],
    )


def _write_two_idea_template(template):
    template.write_text(
        json.dumps(
            {
                "max_near_tie_repeats_per_candidate": 2,
                "simulator_cases": ["level1/exp_1"],
                "proposals_per_round": 2,
                "parent_policy": "best",
            }
        )
    )


def _write_stage_candidates(root, *candidates):
    (root / "status.json").write_text(
        json.dumps({"complete": False, "candidates": candidates})
    )


def _launcher():
    path = (
        Path(__file__).parents[2]
        / "evo_optimization"
        / "scripts"
        / "run_full_campaign.py"
    )
    spec = importlib.util.spec_from_file_location("run_full_campaign", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_repaired_stage(command, **_):
    stage_root = Path(command[command.index("--root") + 1])
    if command[3] == "baseline":
        _write_stage_candidates(
            stage_root,
            {"id": "failed", "state": "failed"},
            {
                "id": "repaired",
                "state": "succeeded",
                "snapshot": "/saved/repaired",
                "sha256": "a" * 64,
            },
        )
    else:
        _write_stage_candidates(
            stage_root,
            {"id": "search-baseline", "state": "succeeded", "score": 79.55},
            {"id": "close-child", "state": "succeeded", "score": 79.7},
        )
        (stage_root / "search").mkdir()
        (stage_root / "search/state.json").write_text(
            json.dumps(
                {
                    "branches": [
                        {
                            "candidate": "close-child",
                            "decision": "provisional near tie; not a confirmed gain",
                        }
                    ]
                }
            )
        )
    return SimpleNamespace(returncode=0)


def test_launcher_uses_repaired_baseline_and_requires_repeat_budget(
    tmp_path, monkeypatch
):
    launcher = _launcher()
    config = _launch_config(tmp_path)
    template = tmp_path / "search-template.json"
    template.write_text(
        json.dumps(
            {
                "max_near_tie_repeats_per_candidate": 2,
                "simulator_cases": ["level1/exp_1"],
            }
        )
    )
    root = tmp_path / "run"
    _launch_args(
        monkeypatch,
        config,
        root,
        template,
        "--agent-settings",
        tmp_path / "settings.json",
    )

    monkeypatch.setattr(launcher.subprocess, "run", _run_repaired_stage)
    assert launcher.main() == 0
    search_root = root.with_name("run-search")
    search = json.loads((search_root / "search_config.json").read_text())
    assert search["baseline_source"] == "/saved/repaired"
    assert search["baseline_sha256"] == "a" * 64
    assert search["simulator_cases"] == ["level1/exp_1"]
    summary = json.loads((root / "launch_summary.json").read_text())
    assert summary["best_score"] == 79.7
    assert summary["best_nonprovisional_score"] == 79.55
    assert summary["provisional_candidates"] == ["close-child"]
    assert summary["requested_ideas_per_round"] == 1
    assert summary["minimum_cycles_for_requested_ideas"] == 6

    _write_two_idea_template(template)
    assert_launcher_rejected(launcher, "need at least")

    template.write_text(json.dumps({"max_near_tie_repeats_per_candidate": 2}))
    assert_launcher_rejected(launcher, "requires pinned simulator_cases")

    template.write_text(
        json.dumps(
            {
                "max_near_tie_repeats_per_candidate": 0,
                "simulator_cases": ["level1/exp_1"],
            }
        )
    )
    assert_launcher_rejected(launcher, "two paired repeats")


def _assert_launcher_budget(root):
    search_config = json.loads(
        (root.with_name("run-search") / "campaign.json").read_text()
    )
    assert search_config["max_cycles"] == 68
    assert search_config["max_candidates"] == 12
    assert search_config["target_score"] == 91
    settings = json.loads(
        (root.with_name("run-search") / "search_config.json").read_text()
    )
    assert settings["target_ideas"] == 11
    assert (
        settings["max_codex_tokens"]
        == settings["max_role_calls"]
        == settings["max_elapsed_s"]
        == 0
    )
    summary = json.loads((root / "launch_summary.json").read_text())
    assert summary["configured_cycles"] == 68
    assert summary["requested_distinct_ideas"] == 11
    assert summary["target_score"] == 91


def _write_launcher_runtime(tmp_path):
    runtime = tmp_path / "runtime.json"
    runtime.write_text(
        json.dumps(
            {
                "max_full_cycles": 11,
                "target_score": 91,
                "skills_directory": str(tmp_path / "skills"),
                "code_reference_directory": str(tmp_path / "references"),
            }
        )
    )
    return runtime


def test_launcher_passes_runtime_config_to_both_stages(tmp_path, monkeypatch):
    launcher = _launcher()
    config = _launch_config(tmp_path)
    template = tmp_path / "search.json"
    _write_two_idea_template(template)
    runtime = _write_launcher_runtime(tmp_path)
    root = tmp_path / "run"
    _launch_args(monkeypatch, config, root, template, "--runtime-config", runtime)
    commands = []

    def fake_run(command, **_):
        commands.append(command)
        stage_root = Path(command[command.index("--root") + 1])
        if command[3] == "baseline":
            _write_stage_candidates(
                stage_root,
                {
                    "id": "baseline",
                    "state": "succeeded",
                    "snapshot": "/saved/baseline",
                    "sha256": "a" * 64,
                },
            )
        else:
            _write_stage_candidates(
                stage_root, {"id": "baseline", "state": "succeeded", "score": 70}
            )
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(launcher.subprocess, "run", fake_run)
    assert launcher.main() == 0
    assert len(commands) == 2
    assert all(
        command[command.index("--runtime-config") + 1] == str(runtime)
        and "--agent-settings" not in command
        for command in commands
    )
    _assert_launcher_budget(root)

    runtime.write_text(
        json.dumps(
            {
                "max_full_cycles": 10,
                "target_score": 91,
                "skills_directory": str(tmp_path / "skills"),
                "code_reference_directory": str(tmp_path / "references"),
            }
        )
    )
    assert_launcher_rejected(launcher, "launch inputs differ")
    assert len(commands) == 2
