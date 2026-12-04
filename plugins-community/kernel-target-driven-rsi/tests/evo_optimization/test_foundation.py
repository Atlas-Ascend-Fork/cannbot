# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

import hashlib
import json
import multiprocessing as mp
import os
import signal
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest
from campaign_foundation import Campaign, CampaignConfig, validate_success_report
from campaign_foundation.agent_settings import DEFAULT_SETTINGS
from campaign_foundation.codex_runner import _retryable_transport_failure
from campaign_foundation.executables import executable_path
from campaign_foundation.execution import (
    BaselineGenerator,
    CodexAdapter,
    _require_own_kernel,
    _role_prompt,
)
from campaign_foundation.process import DirtyEnvironment, ProcessRunner
from campaign_foundation.runtime_config import RuntimeConfig
from campaign_foundation.search import CodexSearchAgent


def test_runtime_requests_six_ideas_for_any_operator(tmp_path):
    base = source_fixture(tmp_path)
    runtime = RuntimeConfig(
        max_full_cycles=6,
        target_score=85,
        skills_directory=base.skills_checkout,
        code_reference_directory=str(tmp_path),
    )
    other = replace(base, operator="OtherOperator")
    for config in (base, other):
        planned = runtime.apply(config)
        assert planned.max_candidates >= 7
        assert planned.max_cycles >= 38
    from campaign_foundation.search import SearchConfig

    search = runtime.apply_search(
        SearchConfig("source", "a" * 64, "source-campaign", simulator_required=False)
    )
    assert search.target_ideas == 6
    assert (search.max_codex_tokens, search.max_role_calls, search.max_elapsed_s) == (
        0,
        0,
        0,
    )


def task_hashes(task):
    entries = {}
    for name in ("proto.yaml", "cases.yaml", "cases.csv", "golden.py", "desc.md"):
        entries[name] = hashlib.sha256((task / name).read_bytes()).hexdigest()
    return entries


def _write_bench_sources(tmp_path):
    bench = tmp_path / "bench"
    task = bench / "tasks/level1/exp"
    task.mkdir(parents=True)
    (bench / "VERSION").write_text("1.0.0")
    (bench / "examples/aclnn_launch_example").mkdir(parents=True)
    (task / "cases.csv").write_text("operator,case_id\nExp,1\nExp,2\n")
    (task / "cases.yaml").write_text(
        "cases:\n- operator: Exp\n  case_id: 1\n- operator: Exp\n  case_id: 2\n"
    )
    for name in ("proto.yaml", "golden.py", "desc.md"):
        (task / name).write_text(name)
    return bench, task


def _write_skill_sources(tmp_path):
    skills = tmp_path / "skills"
    for skill in (
        "ops/ascendc-tiling-design/SKILL.md",
        "ops/ascendc-registry-invoke-template/SKILL.md",
        "ops/ascendc-precision-debug/SKILL.md",
    ):
        path = skills / skill
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(skill)
    return skills


def source_fixture(tmp_path, target=90):
    bench, task = _write_bench_sources(tmp_path)
    skills = _write_skill_sources(tmp_path)
    for root in (bench, skills):
        git = [executable_path("git"), "-C", str(root)]
        identity = ["-c", "user.name=Test", "-c", "user.email=t@example.com"]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, *identity, "add", "."], check=True)
        subprocess.run([*git, *identity, "commit", "-qm", "fixture"], check=True)
    cfg = CampaignConfig(
        "demo",
        "Exp",
        "level1/exp",
        ("level1/exp_1", "level1/exp_2"),
        3,
        2,
        target,
        str(bench),
        subprocess.check_output(
            [executable_path("git"), "-C", str(bench), "rev-parse", "HEAD"], text=True
        ).strip(),
        "1.0.0",
        task_hashes(task),
        "ascend910b",
        "9.1.0",
        "0",
        "fake-model",
        str(skills),
        subprocess.check_output(
            [executable_path("git"), "-C", str(skills), "rev-parse", "HEAD"], text=True
        ).strip(),
        (
            "ops/ascendc-tiling-design/SKILL.md",
            "ops/ascendc-registry-invoke-template/SKILL.md",
            "ops/ascendc-precision-debug/SKILL.md",
        ),
    )
    return cfg


def valid_report(cfg):
    cases = [
        {
            "case_id": cid,
            "operator": cfg.operator,
            "rel_path": cfg.rel_path,
            "status": "success",
            "accuracy": {"passed": True},
            "error_msg": None,
            "performance_error_msg": None,
            "perf_collection_failed": False,
            "elapsed_us": 100,
            "baseline_perf_us": 100,
            "t_hw_us": 50,
            "perf_score": 0.5,
        }
        for cid in cfg.case_ids
    ]
    n = len(cases)
    return {
        "eval_code": "fake",
        "total_operators": 1,
        "total_cases": n,
        "passed_cases": n,
        "failed_cases": 0,
        "overall_score": 75,
        "summary": {
            "total_operators": 1,
            "total_cases": n,
            "passed_cases": n,
            "failed_cases": 0,
            "overall_score": 75,
        },
        "operators": [
            {
                "operator": cfg.operator,
                "rel_path": cfg.rel_path,
                "total_cases": n,
                "passed_cases": n,
                "failed_cases": 0,
                "score": 75,
                "compilation_score": 20,
                "function_score": 30,
                "performance_score": 25,
                "score_error_code": None,
                "score_error": None,
                "cases": cases,
            }
        ],
    }


class FakeSteps:
    def __init__(self, report):
        self.report = report
        self.calls = []

    def build(self, snapshot):
        self.calls.append("build")

    def install(self, snapshot):
        self.calls.append("install")

    def evaluate(self, snapshot, path):
        self.calls.append("evaluate")
        path.write_text(json.dumps(self.report))


def make_campaign(tmp_path, target=90):
    cfg = source_fixture(tmp_path, target)
    source = tmp_path / "source"
    source.mkdir()
    (source / "kernel.cpp").write_text("original")
    return Campaign(tmp_path / "campaign", cfg), source, cfg


def test_relative_campaign_root_resolves_before_worker_paths(tmp_path, monkeypatch):
    cfg = source_fixture(tmp_path)
    monkeypatch.chdir(tmp_path)
    camp = Campaign(Path("relative-run"), cfg)
    assert camp.root == (tmp_path / "relative-run").resolve()
    source = tmp_path / "source"
    source.mkdir()
    (source / "kernel.cpp").write_text("candidate")
    cid = camp.submit(source)
    row = camp.candidates()[0]
    assert row["id"] == cid
    assert Path(row["snapshot"]).is_absolute()


def test_agent_settings_and_status_are_pinned_to_working_directory(tmp_path):
    cfg = source_fixture(tmp_path, target=82)
    settings = json.loads(DEFAULT_SETTINGS.read_text())
    settings["roles"]["contract"] = {
        "skills": [],
        "code_references": ["task:golden.py"],
    }
    settings_path = tmp_path / "agent-settings.json"
    settings_path.write_text(json.dumps(settings))
    camp = Campaign(tmp_path / "campaign", cfg, settings_path)
    prompt = _role_prompt(camp, "contract", tmp_path / "work")
    assert '"minimum": 82' in prompt
    assert str(Path(cfg.bench_checkout) / "tasks/level1/exp/golden.py") in prompt
    assert "ascendc-tiling-design/SKILL.md" not in prompt
    from campaign_foundation.search import EvolutionSearch, SearchConfig

    search = EvolutionSearch(
        camp,
        SearchConfig(str(tmp_path), "a" * 64, "prior", simulator_required=False),
        object(),
    )
    payload = search.prepare_role_payload("contract", {"request": "inspect task"})
    assert payload["agent_resources"]["skills"] == []
    assert payload["target_result"]["minimum"] == 82
    assert json.loads((camp.root / "agent_settings.json").read_text()) == settings
    assert (
        json.loads((camp.root / "status.json").read_text())["target_result"]["minimum"]
        == 82
    )
    source = tmp_path / "candidate-source"
    source.mkdir()
    (source / "kernel.cpp").write_text("candidate")
    candidate_id = camp.submit(source)
    assert (
        json.loads((camp.root / "status.json").read_text())["candidates"][0]["id"]
        == candidate_id
    )
    settings["roles"]["contract"]["skills"] = ["ops/ascendc-tiling-design/SKILL.md"]
    settings_path.write_text(json.dumps(settings))
    with pytest.raises(ValueError, match="agent settings differ"):
        Campaign(camp.root, cfg, settings_path)


def _assert_runtime_resources(camp, generator, cfg, reference, runtime):
    settings = camp.ensure_agent_settings(generator=generator)
    assert settings.data["ideas_directory"].endswith("ideas")
    assert settings.scaffold(cfg) == reference / "examples/aclnn_launch_example"
    contract_resources = settings.resources("contract", cfg)
    assert str(reference / "VERSION") in contract_resources["code_references"]
    assert (
        contract_resources["reference_evidence"][-1]["sha256"]
        == hashlib.sha256(b"1.0.0").hexdigest()
    )
    assert contract_resources["skills"][0].startswith(
        str(Path(runtime.skills_directory))
    )
    assert (
        json.loads((camp.root / "status.json").read_text())["agent_settings"] == "ready"
    )
    assert (camp.root / "runtime_config.json").is_file()


def _exercise_resumed_campaign(camp, tmp_path, cfg):
    camp.host_lock = tmp_path / "host.lock"
    camp.host_marker = tmp_path / "host-marker.json"
    for name in ("first-source", "second-source"):
        source = tmp_path / name
        source.mkdir()
        (source / "kernel.cpp").write_text(name)
        camp.submit(source)
    assert camp.run_next(FakeSteps(valid_report(cfg))) == camp.candidates()[0]["id"]
    assert camp.run_next(FakeSteps(valid_report(cfg))) == camp.candidates()[1]["id"]
    assert camp.run_next(FakeSteps(valid_report(cfg))) is None
    assert camp.candidates()[1]["state"] == "succeeded"


def test_runtime_agent_generates_settings_in_working_directory(tmp_path):
    base = source_fixture(tmp_path)
    reference = Path(base.bench_checkout)
    runtime = RuntimeConfig(
        1,
        82.0,
        base.skills_checkout,
        str(reference),
        "bench:examples/aclnn_launch_example",
    )
    cfg = runtime.apply(base)
    camp = Campaign(tmp_path / "runtime-campaign", cfg, runtime_config=runtime)
    assert not (camp.root / "agent_settings.json").exists()
    assert (
        json.loads((camp.root / "status.json").read_text())["agent_settings"]
        == "pending"
    )

    def generator(prompt, output):
        assert str(reference) in prompt and "82.0" in prompt
        data = json.loads(DEFAULT_SETTINGS.read_text())
        data["baseline_scaffold"] = "bench:examples/aclnn_launch_example"
        data["ideas_directory"] = str(Path(__file__).parents[2] / "ideas")
        for role in data["roles"].values():
            role["code_references"].append(f"absolute:{reference / 'VERSION'}")
        output.write_text(json.dumps(data))

    _assert_runtime_resources(camp, generator, cfg, reference, runtime)
    resumed = Campaign(camp.root, cfg, runtime_config=runtime)
    assert resumed.ensure_agent_settings(
        generator=lambda *_: pytest.fail("regenerated settings")
    )
    _exercise_resumed_campaign(camp, tmp_path, cfg)
    published = camp.root / "agent_settings.json"
    tampered = json.loads(published.read_text())
    tampered["target_result"]["description"] = "changed after publication"
    published.write_text(json.dumps(tampered))
    with pytest.raises(ValueError, match="changed after publication"):
        Campaign(camp.root, cfg, runtime_config=runtime)


def test_hypothesis_input_contains_parsed_idea_records(tmp_path):
    cfg = source_fixture(tmp_path)
    ideas = tmp_path / "ideas"
    ideas.mkdir()
    (ideas / "tiles.md").write_text("**Mechanism.** Larger tiles reduce setup.\n")
    settings = json.loads(DEFAULT_SETTINGS.read_text())
    settings["ideas_directory"] = str(ideas)
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(json.dumps(settings))
    camp = Campaign(tmp_path / "campaign", cfg, settings_path)
    from campaign_foundation.actions import catalog_revision
    from campaign_foundation.search import EvolutionSearch, SearchConfig

    search = EvolutionSearch(
        camp,
        SearchConfig(str(tmp_path), "a" * 64, "prior", simulator_required=False),
        object(),
    )
    search.data["catalog_revision"] = catalog_revision(ideas)[0]
    payload = search.prepare_role_payload("hypothesis", {"request": "propose"})
    assert payload["idea_records"][0]["mechanism"] == "Larger tiles reduce setup."
    (ideas / "tiles.md").write_text("**Mechanism.** Changed.\n")
    with pytest.raises(ValueError, match="catalog changed"):
        search.prepare_role_payload("hypothesis", {"request": "propose"})


def test_snapshot_pin_and_stage1_rejection(tmp_path):
    camp, source, cfg = make_campaign(tmp_path)
    path = tmp_path / "config.json"
    path.write_text(json.dumps(cfg.__dict__))
    assert CampaignConfig.load(path) == cfg
    cid = camp.submit(source)
    (source / "kernel.cpp").write_text("changed")
    assert (
        Path(camp.candidates()[0]["snapshot"]) / "kernel.cpp"
    ).read_text() == "original"
    assert Campaign(camp.root, cfg).candidates()[0]["id"] == cid
    with pytest.raises(ValueError, match="stage 1 databases"):
        Campaign(camp.root, replace(cfg, campaign_id="changed"))
    camp.submit(source)
    camp.submit(source)
    with pytest.raises(RuntimeError, match="budget"):
        camp.submit(source)


def test_complete_case_set_and_report_gate(tmp_path):
    camp, source, cfg = make_campaign(tmp_path)
    cfg.verify_sources()
    with pytest.raises(ValueError, match="complete open"):
        replace(cfg, case_ids=cfg.case_ids[:1]).verify_sources()
    cid = camp.submit(source)
    report = valid_report(cfg)
    report["operators"][0]["cases"].pop()
    camp.run_next(FakeSteps(report))
    assert camp.candidates()[0]["state"] == "failed"
    assert camp.candidates()[0]["score"] is None
    assert cid == camp.candidates()[0]["id"]


def test_complete_scored_intermediate_report_is_rejected(tmp_path):
    _, _, config = make_campaign(tmp_path)
    report = valid_report(config)
    report.update(result_stage="performance", contains_performance=True)
    path = tmp_path / "performance.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    with pytest.raises(ValueError, match="expected the final CANN Bench report"):
        validate_success_report(path, config)


def test_baseline_finishes_on_target(tmp_path):
    camp, source, cfg = make_campaign(tmp_path, target=75)
    first = camp.submit(source)
    second = camp.submit(source)
    assert camp.run_next(FakeSteps(valid_report(cfg))) == first
    assert not camp.is_complete()
    assert camp.candidates()[0]["state"] == "pending_confirmation"
    assert camp.run_next(FakeSteps(valid_report(cfg)), confirmation_for=first) == first
    assert camp.is_complete()
    assert camp.candidates()[0]["score"] == 75
    assert camp.run_next(FakeSteps(valid_report(cfg))) is None
    assert camp.candidates()[1]["state"] == "queued"
    assert first != second


def test_failure_retry_budget(tmp_path):
    camp, source, cfg = make_campaign(tmp_path)
    cid = camp.submit(source)
    bad = valid_report(cfg)
    bad["passed_cases"] = 1
    for _ in range(2):
        camp.run_next(FakeSteps(bad))
        camp.retry(cid)
    camp.run_next(FakeSteps(valid_report(cfg)))
    assert camp.candidates()[0]["stage"] == "budget"
    assert camp.candidates()[0]["cycles"] == 2


def test_restore_installs_only_verified_passing_snapshot(tmp_path):
    camp, source, cfg = make_campaign(tmp_path)
    cid = camp.submit(source)
    camp.run_next(FakeSteps(valid_report(cfg)))
    before = camp.candidates()[0].copy()
    restore = FakeSteps(valid_report(cfg))
    assert camp.restore_install(cid, restore)
    assert restore.calls == ["build", "install"]
    assert camp.candidates()[0] == before
    assert any(
        e["kind"] == "restore" and cid == e["candidate_id"] for e in camp.events()
    )
    report = Path(before["report"])
    report.write_text("{}")
    with pytest.raises(ValueError):
        camp.restore_install(cid, FakeSteps(valid_report(cfg)))


def _worker(root, cfg, active, overlap, ready):
    class Steps:
        @staticmethod
        def install(snapshot):
            with active.get_lock():
                active.value += 1
                if active.value > 1:
                    overlap.value = 1
            ready.set()
            time.sleep(0.2)

        @staticmethod
        def evaluate(snapshot, path):
            time.sleep(0.2)
            path.write_text(json.dumps(valid_report(cfg)))
            with active.get_lock():
                active.value -= 1

        def build(self, snapshot):
            pass

    Campaign(root, cfg).run_next(Steps())


@pytest.mark.skipif(
    sys.platform != "linux", reason="requires Linux process groups and file locks"
)
def test_exclusive_install_evaluate(tmp_path):
    camp, source, cfg = make_campaign(tmp_path)
    camp.submit(source)
    camp.submit(source)
    ctx = mp.get_context("fork")
    active, overlap, ready = ctx.Value("i", 0), ctx.Value("i", 0), ctx.Event()
    a = ctx.Process(target=_worker, args=(camp.root, cfg, active, overlap, ready))
    b = ctx.Process(target=_worker, args=(camp.root, cfg, active, overlap, ready))
    a.start()
    assert ready.wait(5)
    b.start()
    b.join(5)
    a.join(5)
    assert (a.exitcode, b.exitcode, overlap.value) == (0, 0, 0)
    assert [c["state"] for c in camp.candidates()] == ["succeeded", "queued"]


def start_slow_install_worker(root, cfg, tmp_path):
    installer = tmp_path / "installer.py"
    installer.write_text(
        (
            "#!/usr/bin/env python3\nimport pathlib,sys,time\n"
            'pathlib.Path(sys.argv[1]).write_text("active")\n'
            "time.sleep(30)\n"
        )
    )
    installer.chmod(0o755)
    ready = tmp_path / "ready"
    return start_install_worker(root, cfg, installer, ready)


def start_install_worker(root, cfg, installer, ready):
    ctx = mp.get_context("fork")
    worker = ctx.Process(target=_killed_worker, args=(root, cfg, str(installer), ready))
    worker.start()
    deadline = time.monotonic() + 5
    while not ready.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert ready.exists()
    return worker


def _killed_worker(root, cfg, installer, ready):
    class Steps:
        @staticmethod
        def install(snapshot):
            ProcessRunner(Campaign(root, cfg)).run(
                "install", [installer, str(ready)], root, 30
            )

        @staticmethod
        def evaluate(snapshot, path):
            path.write_text(json.dumps(valid_report(cfg)))

        def build(self, snapshot):
            pass

    Campaign(root, cfg).run_next(Steps())


@pytest.mark.skipif(
    sys.platform != "linux", reason="requires Linux process groups and file locks"
)
def test_killed_worker_installer_requires_explicit_recovery(tmp_path):
    camp, source, cfg = make_campaign(tmp_path)
    camp.submit(source)
    camp.submit(source)
    worker = start_slow_install_worker(camp.root, cfg, tmp_path)
    active = camp.active_process()
    assert active and active["stage"] == "install"
    os.kill(worker.pid, signal.SIGKILL)
    worker.join(5)
    assert worker.exitcode == -signal.SIGKILL
    with pytest.raises(DirtyEnvironment, match="explicit recover"):
        camp.run_next(FakeSteps(valid_report(cfg)))
    assert camp.candidates()[1]["state"] == "queued"
    with pytest.raises(DirtyEnvironment, match="confirm escaped"):
        camp.recover_process()
    assert camp.recover_process(confirm_external_children_stopped=True)
    assert camp.active_process() is None
    assert camp.candidates()[0]["state"] == "interrupted"
    camp.run_next(FakeSteps(valid_report(cfg)))
    assert camp.candidates()[1]["state"] == "succeeded"


def test_reboot_recovery_for_diagnostic_processes(monkeypatch):
    import campaign_foundation.process as process

    monkeypatch.setattr(process, "_boot_id", lambda: "new-boot")

    class Marker:
        def __init__(self, stage):
            self.stage = stage
            self.cleared = False

        def active_process(self):
            return {
                "boot_id": "old-boot",
                "stage": self.stage,
                "run_id": "run",
                "pid": 123,
                "pgid": 123,
            }

        def clear_process(self, run_id):
            assert run_id == "run"
            self.cleared = True

    early = Marker("device_identity")
    assert process.recover_process(early)
    assert early.cleared
    simulator = Marker("simulator_level1_exp_5")
    assert process.recover_process(simulator)
    assert simulator.cleared
    installer = Marker("install_wheel")
    with pytest.raises(DirtyEnvironment, match="inspect installation state"):
        process.recover_process(installer)
    assert not installer.cleared


@pytest.mark.skipif(sys.platform != "linux", reason="requires the Linux process runner")
def test_fake_codex_roles_capture_and_submit(tmp_path):
    cfg = source_fixture(tmp_path)
    example = Path(cfg.bench_checkout) / "examples/aclnn_launch_example"
    example.mkdir(parents=True, exist_ok=True)
    (example / "build.sh").write_text("#!/bin/sh\nexit 0\n")
    fake = tmp_path / "codex.py"
    fake.write_text("""#!/usr/bin/env python3
import pathlib,sys,json
p=sys.stdin.read(); w=pathlib.Path(sys.argv[sys.argv.index('-C')+1])
print(json.dumps({'type':'fake_event','prompt_bytes':len(p)}))
if 'Write only' in p and 'CONTRACT.md' in p: (w/'CONTRACT.md').write_text('contract')
else:
 for part in ('op_kernel','op_host','op_api','op_plugin'):
  d=w/'csrc/ops/exp'/part; d.mkdir(parents=True,exist_ok=True); (d/('exp_kernel.cpp' if part=='op_kernel' else 'exp.cpp')).write_text('custom')
""")
    fake.chmod(0o755)
    camp = Campaign(tmp_path / "campaign", cfg)
    cid = BaselineGenerator(camp, CodexAdapter(camp, str(fake))).generate()
    assert camp.candidates()[0]["id"] == cid
    assert len(list((camp.root / "commands").glob("*/codex_events.jsonl"))) == 2
    role_commands = [
        json.loads(path.read_text())
        for path in (camp.root / "commands").glob("*/command.json")
    ]
    assert {command["stage"] for command in role_commands} == {
        "codex_contract",
        "codex_implement",
    }
    assert all(
        command["argv"][4:6] == ["--sandbox", "danger-full-access"]
        for command in role_commands
    )
    assert all(
        "tool_output_token_limit=32768" in command["argv"] for command in role_commands
    )
    assert len(list((camp.root / "commands").glob("*/prompt.txt"))) == 2


@pytest.mark.skipif(sys.platform != "linux", reason="requires the Linux process runner")
def test_codex_agent_role_retries_prework_transport_failure(tmp_path, monkeypatch):
    monkeypatch.setattr("campaign_foundation.codex_runner.time.sleep", lambda _: None)
    camp, _, _ = make_campaign(tmp_path)
    fake = tmp_path / "codex.py"
    fake.write_text("""#!/usr/bin/env python3
import json, pathlib, sys
workspace = pathlib.Path(sys.argv[sys.argv.index('-C') + 1])
counter = workspace / 'calls.txt'
attempt = int(counter.read_text()) + 1 if counter.exists() else 1
counter.write_text(str(attempt))
assert sys.stdin.read()
print(json.dumps({'type': 'thread.started', 'thread_id': 'fake'}))
print(json.dumps({'type': 'turn.started'}))
if attempt <= 3:
    print(json.dumps({'type': 'turn.failed', 'error': {'message': 'workspace routing discovery timed out'}}))
    sys.exit(1)
(workspace / 'handoff.json').write_text(json.dumps({'summary': 'ready'}))
print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 2, 'output_tokens': 3}}))
""")
    fake.chmod(0o755)
    workspace = tmp_path / "role"
    output, logdir = CodexSearchAgent(camp, str(fake)).role(
        "performance", workspace, {}
    )
    assert output == {
        "summary": "ready",
        "usage": {"input_tokens": 2, "output_tokens": 3},
    }
    assert (workspace / "calls.txt").read_text() == "4"
    assert json.loads((logdir / "command.json").read_text())["argv"][0] == str(fake)
    assert len(list((camp.root / "commands").glob("*/codex_events.jsonl"))) == 4
    retries = [
        json.loads(p.read_text()) for p in (camp.root / "commands").glob("*/retry.json")
    ]
    assert sorted(record["attempt"] for record in retries) == [1, 2, 3]
    assert camp.active_process() is None


@pytest.mark.skipif(sys.platform != "linux", reason="requires the Linux process runner")
def test_codex_transport_retries_stop_after_four_attempts(tmp_path, monkeypatch):
    monkeypatch.setattr("campaign_foundation.codex_runner.time.sleep", lambda _: None)
    camp, _, _ = make_campaign(tmp_path)
    fake = tmp_path / "codex.py"
    fake.write_text("""#!/usr/bin/env python3
import json, sys
sys.stdin.read()
print(json.dumps({'type': 'turn.started'}))
print(json.dumps({'type': 'turn.failed', 'error': {'message': 'workspace routing discovery timed out'}}))
sys.exit(1)
""")
    fake.chmod(0o755)
    with pytest.raises(RuntimeError, match="codex_performance exited 1"):
        CodexSearchAgent(camp, str(fake)).role("performance", tmp_path / "role", {})
    assert len(list((camp.root / "commands").glob("*/command.json"))) == 4
    assert len(list((camp.root / "commands").glob("*/retry.json"))) == 3
    assert camp.active_process() is None


@pytest.mark.skipif(sys.platform != "linux", reason="requires the Linux process runner")
def test_codex_silent_startup_timeout_retries_before_work(tmp_path, monkeypatch):
    monkeypatch.setattr("campaign_foundation.codex_runner.STARTUP_TIMEOUT_S", 0.2)
    monkeypatch.setattr("campaign_foundation.codex_runner.time.sleep", lambda _: None)
    camp, _, _ = make_campaign(tmp_path)
    fake = tmp_path / "codex.py"
    fake.write_text("""#!/usr/bin/env python3
import json, pathlib, sys, time
workspace = pathlib.Path(sys.argv[sys.argv.index('-C') + 1])
counter = workspace / 'calls.txt'
attempt = int(counter.read_text()) + 1 if counter.exists() else 1
counter.write_text(str(attempt))
sys.stdin.read()
if attempt <= 3:
    time.sleep(3)
else:
    (workspace / 'handoff.json').write_text(json.dumps({'summary': 'ready'}))
    print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 2, 'output_tokens': 3}}))
""")
    fake.chmod(0o755)
    workspace = tmp_path / "role"
    output, _ = CodexSearchAgent(camp, str(fake)).role(
        "performance", workspace, {}, timeout_s=10
    )
    assert output["summary"] == "ready"
    assert (workspace / "calls.txt").read_text() == "4"
    results = [
        json.loads(p.read_text())
        for p in (camp.root / "commands").glob("*/result.json")
    ]
    assert sum(result["timed_out"] for result in results) == 3
    assert len(list((camp.root / "commands").glob("*/retry.json"))) == 3
    assert camp.active_process() is None


@pytest.mark.skipif(sys.platform != "linux", reason="requires the Linux process runner")
def test_codex_work_started_before_startup_deadline_keeps_role_timeout(
    tmp_path, monkeypatch
):
    monkeypatch.setattr("campaign_foundation.codex_runner.STARTUP_TIMEOUT_S", 0.1)
    camp, _, _ = make_campaign(tmp_path)
    fake = tmp_path / "codex.py"
    fake.write_text("""#!/usr/bin/env python3
import json, pathlib, sys, time
workspace = pathlib.Path(sys.argv[sys.argv.index('-C') + 1])
sys.stdin.read()
print(json.dumps({'type': 'item.started', 'item': {'type': 'command_execution'}}), flush=True)
time.sleep(0.35)
(workspace / 'handoff.json').write_text(json.dumps({'summary': 'ready'}))
print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 2, 'output_tokens': 3}}))
""")
    fake.chmod(0o755)
    output, _ = CodexSearchAgent(camp, str(fake)).role(
        "performance", tmp_path / "role", {}, timeout_s=5
    )
    assert output["summary"] == "ready"
    assert len(list((camp.root / "commands").glob("*/command.json"))) == 1
    assert camp.active_process() is None


def test_codex_transport_failure_after_agent_work_is_not_retried(tmp_path):
    logdir = tmp_path / "log"
    logdir.mkdir()
    events = [
        {"type": "turn.started"},
        {"type": "item.started", "item": {"type": "command_execution"}},
        {"type": "turn.failed", "error": {"message": "connection timed out"}},
    ]
    (logdir / "stdout.log").write_text(
        "".join(json.dumps(event) + "\n" for event in events)
    )
    assert not _retryable_transport_failure(logdir)


def test_prefixed_custom_operator_directory_has_complete_source(tmp_path):
    op = tmp_path / "csrc/ops/bench_exp"
    for part in ("op_kernel", "op_host", "op_api", "op_plugin"):
        directory = op / part
        directory.mkdir(parents=True)
        (
            directory
            / ("bench_exp_kernel.cpp" if part == "op_kernel" else "bench_exp.cpp")
        ).write_text("custom")
    _require_own_kernel(tmp_path, "Exp")
    (op / "op_plugin/bench_exp.cpp").unlink()
    with pytest.raises(ValueError, match="plugin"):
        _require_own_kernel(tmp_path, "Exp")


def test_codex_cleanup_preserves_another_campaigns_device_marker(tmp_path):
    camp, _, _ = make_campaign(tmp_path)
    camp.host_marker = tmp_path / "host-marker.json"
    marker = {"run_id": "benchmark", "campaign_root": str(tmp_path / "other")}
    camp.host_marker.write_text(json.dumps(marker), encoding="utf-8")
    camp.register_process(
        {
            "stage": "codex_explore",
            "run_id": "agent",
            "candidate_id": None,
            "pid": 11,
            "pgid": 11,
        }
    )
    camp.clear_process("agent")
    assert camp.active_process() is None
    assert json.loads(camp.host_marker.read_text(encoding="utf-8")) == marker


def _write_fake_bench(tmp_path, cfg):
    bench = tmp_path / "fake-bench.py"
    final_report = valid_report(cfg)
    final_report.update(result_stage="final", contains_performance=True)
    intermediate = dict(final_report, result_stage="performance")
    correctness = dict(
        final_report, result_stage="correctness", contains_performance=False
    )
    bench.write_text(
        (
            "#!/usr/bin/env python3\nimport sys,pathlib,json\n"
            'a=sys.argv\np=pathlib.Path(a[a.index("--reports-dir")+1]); '
            "p.mkdir(exist_ok=True)\n"
        )
        + '(p/"correctness.json").write_text('
        + repr(json.dumps(correctness))
        + ")\n"
        + '(p/"performance.json").write_text('
        + repr(json.dumps(intermediate))
        + ")\n"
        + '(p/"final.json").write_text('
        + repr(json.dumps(final_report))
        + ")\n"
    )
    bench.chmod(0o755)
    return bench


@pytest.mark.skipif(sys.platform != "linux", reason="requires the Linux process runner")
def test_fake_cann_bench_executable_and_report_gate(tmp_path):
    from campaign_foundation.execution import CannBenchSteps

    camp, source, cfg = make_campaign(tmp_path, target=75)
    op = source / "csrc/ops/exp"
    for part in ("op_kernel", "op_host", "op_api", "op_plugin"):
        path = op / part
        path.mkdir(parents=True)
        (path / ("exp_kernel.cpp" if part == "op_kernel" else "exp.cpp")).write_text(
            "custom"
        )
    build = source / "build.sh"
    build.write_text(
        (
            '#!/bin/sh\nmkdir -p dist\nprintf "#!/bin/sh\\n'
            'exit 0\\n" > dist/fake.run\nchmod +x dist/fake.run\n'
            "touch dist/fake.whl\n"
        )
    )
    build.chmod(0o755)
    bench = _write_fake_bench(tmp_path, cfg)
    cid = camp.submit(source)

    class Adapter(CannBenchSteps):
        def install(self, snapshot):
            self.runner.run("install", [str(self.work / "dist/fake.run")], self.work, 5)

    steps = Adapter(camp, cid, bench_executable=str(bench), runtime_preflight=False)
    assert camp.run_next(steps) == cid
    assert camp.run_next(steps, confirmation_for=cid) == cid
    assert camp.is_complete()
    assert Path(camp.candidates()[0]["report"]).is_file()
    assert (
        json.loads(Path(camp.candidates()[0]["report"]).read_text())["result_stage"]
        == "final"
    )
    commands = [
        json.loads(p.read_text())
        for p in (camp.root / "commands").glob("*/command.json")
    ]
    assert {c["stage"] for c in commands} == {"build", "install", "evaluation"}
    assert all(c["source_sha256"] == camp.candidates()[0]["sha256"] for c in commands)
    assert not (Path(camp.candidates()[0]["snapshot"]) / "dist").exists()


def test_runtime_can_pin_individual_official_profiler_sessions(tmp_path):
    from campaign_foundation.execution import CannBenchSteps

    camp, source, _ = make_campaign(tmp_path)
    camp.runtime_config = type("Runtime", (), {"perf_batch_cases": False})()
    steps = CannBenchSteps(camp, "candidate", runtime_preflight=False)
    captured = []

    def run(stage, command, cwd, timeout):
        captured.append((stage, command))
        reports = camp.root / "bench_reports" / "candidate"
        (reports / "final.json").write_text(
            json.dumps({"result_stage": "final", "contains_performance": True})
        )

    steps.runner.run = run
    output = tmp_path / "selected.json"
    steps.evaluate(source, output)
    assert captured[0][0] == "evaluation"
    assert "--no-perf-batch-cases" in captured[0][1]
    assert json.loads(output.read_text())["contains_performance"] is True


@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux process groups")
def test_timeout_kills_process_group(tmp_path):
    camp, source, cfg = make_campaign(tmp_path)
    child = tmp_path / "child.py"
    child.write_text(
        '#!/usr/bin/env python3\nimport subprocess,time\nsubprocess.Popen(["sleep","30"])\ntime.sleep(30)\n'
    )
    child.chmod(0o755)
    with pytest.raises(TimeoutError):
        ProcessRunner(camp).run("fake_eval", [str(child)], tmp_path, 0.2)
    assert camp.active_process() is None
    result = next((camp.root / "commands").glob("*/result.json"))
    assert json.loads(result.read_text())["timed_out"] is True


@pytest.mark.skipif(sys.platform != "linux", reason="requires the Linux process runner")
def test_fake_bench_incomplete_report_cannot_accept_baseline(tmp_path):
    from campaign_foundation.execution import CannBenchSteps

    camp, source, cfg = make_campaign(tmp_path, target=75)
    for part in ("op_kernel", "op_host", "op_api", "op_plugin"):
        path = source / "csrc/ops/exp" / part
        path.mkdir(parents=True)
        (path / ("exp_kernel.cpp" if part == "op_kernel" else "exp.cpp")).write_text(
            "custom"
        )
    (source / "build.sh").write_text(
        (
            '#!/bin/sh\nmkdir -p dist\nprintf "#!/bin/sh\\n'
            'exit 0\\n" > dist/fake.run\nchmod +x dist/fake.run\n'
            "touch dist/fake.whl\n"
        )
    )
    report = valid_report(cfg)
    report["operators"][0]["cases"].pop()
    bench = tmp_path / "bench-eval.py"
    bench.write_text(
        (
            "#!/usr/bin/env python3\nimport sys,pathlib\n"
            'a=sys.argv; p=pathlib.Path(a[a.index("--reports-dir")+1]); '
            'p.mkdir(exist_ok=True)\n(p/"official.json").write_text('
        )
        + repr(json.dumps(report))
        + ")\n"
    )
    bench.chmod(0o755)
    cid = camp.submit(source)

    class Adapter(CannBenchSteps):
        def install(self, snapshot):
            self.runner.run("install", [str(self.work / "dist/fake.run")], self.work, 5)

    camp.run_next(
        Adapter(camp, cid, bench_executable=str(bench), runtime_preflight=False)
    )
    assert camp.candidates()[0]["state"] == "failed"
    assert camp.candidates()[0]["score"] is None
    assert not camp.is_complete()


@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux process groups")
def test_ordinary_failure_kills_descendants(tmp_path):
    camp, source, cfg = make_campaign(tmp_path)
    child = tmp_path / "failed.py"
    child.write_text(
        '#!/usr/bin/env python3\nimport subprocess,sys\nsubprocess.Popen(["sleep","30"])\nsys.exit(9)\n'
    )
    child.chmod(0o755)
    with pytest.raises(RuntimeError, match="exited 9"):
        ProcessRunner(camp).run("fake_build", [str(child)], tmp_path, 5)
    assert camp.active_process() is None
    result = next((camp.root / "commands").glob("*/result.json"))
    assert json.loads(result.read_text())["exit_code"] == 9
