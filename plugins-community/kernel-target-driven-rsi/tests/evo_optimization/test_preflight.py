# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

import math
import hashlib
import json
import os
import shutil
from pathlib import Path
from types import SimpleNamespace
import zipfile

import pytest

from campaign_foundation.execution import CannBenchSteps
from campaign_foundation.preflight import make_plan, _to_cpu
from campaign_foundation.operator_identity import (
    operator_symbol,
    pinned_operator_symbol,
)
from campaign_foundation.search import EvolutionSearch
from test_foundation import valid_report
from test_search import setup, source_tree, Agent


def bench_checkout():
    config = Path(__file__).with_name("task_context.json")
    bench = Path(
        os.environ.get(
            "CRC_TEST_BENCH_CHECKOUT", json.loads(config.read_text())["bench_checkout"]
        )
    )
    if not (bench / "tasks/level1/exp/cases.yaml").is_file():
        pytest.skip(
            "set CRC_TEST_BENCH_CHECKOUT to a CANN Bench checkout with the 53-task test catalog"
        )
    return bench


def exp_config():
    bench = bench_checkout()
    catalog = bench / "tasks/level1/exp/cases.yaml"
    golden = catalog.with_name("golden.py")
    return SimpleNamespace(
        operator="Exp",
        rel_path="level1/exp",
        bench_checkout=str(bench),
        task_hashes={
            "cases.yaml": hashlib.sha256(catalog.read_bytes()).hexdigest(),
            "golden.py": hashlib.sha256(golden.read_bytes()).hexdigest(),
        },
        case_ids=tuple(f"level1/exp_{i}" for i in range(1, 21)),
        device="0",
    )


def test_representative_plan_covers_case_classes_with_six_small_unique_shapes():
    plan = make_plan(exp_config(), "a" * 64, 4096, 6)
    selected = plan["cases"]
    assert len(selected) == 6
    assert len({tuple(case["shape"]) for case in selected}) == 6
    assert all(math.prod(case["shape"]) <= 4096 for case in selected)
    assert {case["dtype"] for case in selected} == {"float16", "float32", "bfloat16"}
    assert {"value:inf", "value:nan", "value:zero"} <= set(plan["covered_features"])
    assert len(plan["omitted_case_ids"]) == 14
    assert len(make_plan(exp_config(), "a" * 64, 4096, 5)["cases"]) == 5


def test_preflight_selects_a_different_operator_at_runtime():
    import yaml

    bench = bench_checkout()
    task = bench / "tasks/level1/gelu"
    cases = yaml.safe_load((task / "cases.yaml").read_text())["cases"]
    cfg = SimpleNamespace(
        operator="Gelu",
        rel_path="level1/gelu",
        bench_checkout=str(bench),
        task_hashes={
            name: hashlib.sha256((task / name).read_bytes()).hexdigest()
            for name in ("cases.yaml", "golden.py")
        },
        case_ids=tuple(f"level1/gelu_{case['case_id']}" for case in cases),
    )
    plan = make_plan(cfg, "b" * 64, 4096)
    assert plan["operator"] == "Gelu" and plan["symbol"] == "gelu"
    assert len(plan["cases"]) == 6


def test_all_pinned_catalog_tasks_have_a_safe_plan():
    import yaml

    bench = bench_checkout()
    counts = {"ready": 0, "skipped": 0}
    for proto in (bench / "tasks").rglob("proto.yaml"):
        task = proto.parent
        definition = yaml.safe_load(proto.read_bytes())["operator"]
        operator = definition["name"]
        rel = task.relative_to(bench / "tasks").as_posix()
        items = yaml.safe_load((task / "cases.yaml").read_bytes())["cases"]
        cfg = SimpleNamespace(
            operator=operator,
            rel_path=rel,
            bench_checkout=str(bench),
            task_hashes={
                name: hashlib.sha256((task / name).read_bytes()).hexdigest()
                for name in ("proto.yaml", "cases.yaml", "golden.py")
            },
            case_ids=tuple(
                f"{rel}_{item['case_id']}"
                for item in items
                if item["operator"] == operator
            ),
        )
        plan = make_plan(cfg, "a" * 64, 4096)
        assert plan["symbol"] == pinned_operator_symbol(cfg)
        assert operator_symbol(operator) == plan["symbol"]
        assert plan["status"] in counts
        if plan["status"] == "skipped":
            assert plan["reason"] and plan["unsupported_case_ids"]
        counts[plan["status"]] += 1
    assert sum(counts.values()) == 53


def test_preflight_rejects_catalog_change(tmp_path):
    cfg = exp_config()
    cfg.task_hashes = {**cfg.task_hashes, "cases.yaml": "0" * 64}
    with pytest.raises(ValueError, match="campaign pin"):
        make_plan(cfg, "a" * 64, 4096)


def test_step_accepts_only_complete_passing_direct_call_result(tmp_path):
    cfg = exp_config()
    campaign = SimpleNamespace(config=cfg, root=tmp_path)
    source = tmp_path / "source"
    source.mkdir()
    (source / "kernel.cpp").write_text("candidate")
    steps = CannBenchSteps(campaign, "candidate")
    steps.preflight_max_elements = 4096
    dist = steps.work / "dist"
    dist.mkdir(parents=True)
    with zipfile.ZipFile(dist / "candidate.whl", "w") as archive:
        archive.writestr("cann_bench/_C.so", b"candidate-extension")

    class Runner:
        def __init__(self):
            self.complete = True

        def run(self, stage, command, cwd, timeout):
            assert stage == "aclnn_preflight"
            plan = json.loads((tmp_path / "preflight/candidate/plan.json").read_text())
            cases = plan["cases"] if self.complete else plan["cases"][:-1]
            result = {
                "source_sha256": plan["source_sha256"],
                "extension_sha256": plan["extension_sha256"],
                "passed": True,
                "cases": [{"case_id": c["case_id"], "passed": True} for c in cases],
            }
            (tmp_path / "preflight/candidate/result.json").write_text(
                json.dumps(result)
            )

    steps.runner = Runner()
    steps.verify_acl_nn_accuracy(source)
    steps.runner.complete = False
    with pytest.raises(RuntimeError, match="incomplete case set"):
        steps.verify_acl_nn_accuracy(source)


def test_tensor_list_preflight_skips_to_full_evaluator(tmp_path):
    import yaml

    bench = bench_checkout()
    task = bench / "tasks/level1/foreach_norm"
    items = yaml.safe_load((task / "cases.yaml").read_bytes())["cases"]
    cfg = SimpleNamespace(
        operator="ForeachNorm",
        rel_path="level1/foreach_norm",
        bench_checkout=str(bench),
        task_hashes={
            name: hashlib.sha256((task / name).read_bytes()).hexdigest()
            for name in ("proto.yaml", "cases.yaml", "golden.py")
        },
        case_ids=tuple(f"level1/foreach_norm_{item['case_id']}" for item in items),
    )
    steps = CannBenchSteps(SimpleNamespace(config=cfg, root=tmp_path), "candidate")
    steps.preflight_max_elements = 4096
    source = tmp_path / "source"
    source.mkdir()
    (source / "kernel.cpp").write_text("x")
    steps.verify_acl_nn_accuracy(source)
    result = json.loads((tmp_path / "preflight/candidate/result.json").read_text())
    assert result["status"] == "skipped" and result["unsupported_case_ids"]


def test_multi_output_transfer_preserves_tuple_and_list():
    class Tensor:
        @staticmethod
        def cpu():
            return "cpu"

    assert _to_cpu((Tensor(), [Tensor()])) == ("cpu", ["cpu"])


def test_proposal_mode_wires_preflight_into_real_evaluation_step(tmp_path):
    from dataclasses import replace

    camp, settings = setup(tmp_path)
    settings = replace(
        settings,
        proposals_per_round=2,
        parent_policy="best",
        preflight_max_cases=5,
        preflight_max_elements=2048,
    )
    steps = EvolutionSearch(camp, settings, Agent()).evaluation_steps("candidate")
    assert (steps.preflight_max_cases, steps.preflight_max_elements) == (5, 2048)


def test_verified_precheck_packages_are_reused_for_identical_source(tmp_path):
    camp, settings = setup(tmp_path)
    camp.host_lock = tmp_path / "host.lock"
    camp.host_marker = tmp_path / "host.json"
    source = Path(settings.baseline_source)
    checked = []
    first = CannBenchSteps(camp, "precheck-test", runtime_preflight=False)
    first.preflight_max_elements = 16

    def build_package(stage, command, cwd, timeout):
        assert stage == "build"
        dist = Path(cwd) / "dist"
        dist.mkdir()
        (dist / "op.run").write_bytes(b"run package")
        (dist / "op.whl").write_bytes(b"wheel package")

    def install_package(snapshot):
        checked.append("installed")

    def verify_accuracy(snapshot):
        checked.append("accuracy")

    def unexpected_rebuild(*args):
        pytest.fail("verified package rebuilt")

    first.runner.run = build_package
    first.install = install_package
    first.verify_acl_nn_accuracy = verify_accuracy
    first.precheck(source)
    assert checked == ["installed", "accuracy"]
    second = CannBenchSteps(camp, "official-candidate", runtime_preflight=False)
    second.runner.run = unexpected_rebuild
    second.build(source)
    assert (second.work / "dist/op.run").read_bytes() == b"run package"
    assert (second.work / "dist/op.whl").read_bytes() == b"wheel package"


def test_direct_launch_builds_and_restores_its_wheel_without_run_package(tmp_path):
    cfg = SimpleNamespace(
        operator="Exp",
        bench_checkout=str(tmp_path),
        soc="ascend910b",
        cann_version="test",
    )
    campaign = SimpleNamespace(config=cfg, root=tmp_path / "campaign")
    source = tmp_path / "source"
    source_tree(source)
    for name in ("op_host", "op_api"):
        shutil.rmtree(source / "csrc/ops/exp" / name)
    (source / "cann_bench").mkdir()
    for name in ("build.sh", "setup.py", "cann_bench/__init__.py"):
        (source / name).touch()
    steps = CannBenchSteps(campaign, "direct", runtime_preflight=False)
    stages = []

    def run(stage, command, cwd, timeout):
        stages.append(stage)
        if stage == "build":
            (cwd / "dist").mkdir()
            (cwd / "dist/op.whl").write_bytes(b"wheel package")
        else:
            assert Path(command[-1]).read_bytes() == b"wheel package"

    steps.runner.run = run
    for _ in range(2):
        steps.build(source)
        steps.install(source)
    assert stages == ["build", "install_wheel", "install_wheel"]


def test_remeasure_and_restore_use_cached_packages(tmp_path):
    camp, settings = setup(tmp_path)
    camp.host_lock = tmp_path / "host.lock"
    camp.host_marker = tmp_path / "host.json"
    source = Path(settings.baseline_source)
    parent = camp.submit(source)
    (source / "build.sh").write_text("different build input")
    candidate = camp.submit(source)
    pins = {row["id"]: row["sha256"].encode() for row in camp.candidates()}
    calls = []

    def steps_for(candidate_id):
        steps = CannBenchSteps(camp, candidate_id, runtime_preflight=False)
        pinned = pins[candidate_id]

        def run(stage, command, cwd, timeout):
            calls.append((candidate_id, stage))
            if stage == "build":
                dist = cwd / "dist"
                dist.mkdir()
                (dist / "op.run").write_bytes(b"run:" + pinned)
                (dist / "op.whl").write_bytes(b"wheel:" + pinned)
            elif stage == "install_run":
                assert Path(command[0]).read_bytes() == b"run:" + pinned
            elif stage == "install_wheel":
                assert Path(command[-1]).read_bytes() == b"wheel:" + pinned
            elif stage == "evaluation":
                reports = Path(command[command.index("--reports-dir") + 1])
                (reports / "final.json").write_text(
                    json.dumps(valid_report(camp.config))
                )

        steps.runner.run = run
        return steps

    for candidate_id in (parent, candidate):
        assert camp.run_next(steps_for(candidate_id)) == candidate_id
    for candidate_id in (parent, candidate):
        assert (
            camp.run_next(steps_for(candidate_id), remeasure_for=candidate_id)
            == candidate_id
        )

    before = camp.candidates()
    assert camp.restore_install(parent, steps_for(parent))
    assert camp.candidates() == before
    assert [item for item in calls if item[1] == "build"] == [
        (parent, "build"),
        (candidate, "build"),
    ]
    assert [item for item in calls if item[1] == "evaluation"] == [
        (candidate_id, "evaluation")
        for candidate_id in (parent, candidate, parent, candidate)
    ]
    assert calls[-2:] == [(parent, "install_run"), (parent, "install_wheel")]
    assert all(row["cycles"] == 2 for row in before)


@pytest.mark.parametrize(
    "change", ["source", "environment", "package", "missing", "manifest"]
)
def test_build_cache_rebuilds_after_input_change_or_bad_entry(
    tmp_path, monkeypatch, change
):
    cfg = SimpleNamespace(
        operator="Exp",
        bench_checkout=str(tmp_path),
        soc="ascend910b",
        cann_version="test",
    )
    campaign = SimpleNamespace(config=cfg, root=tmp_path / "campaign")
    source = tmp_path / "source"
    source_tree(source)
    steps = CannBenchSteps(campaign, "candidate", runtime_preflight=False)
    builds = []

    def run(stage, command, cwd, timeout):
        assert stage == "build"
        builds.append(stage)
        dist = cwd / "dist"
        dist.mkdir()
        (dist / "op.run").write_bytes(b"run package")
        (dist / "op.whl").write_bytes(b"wheel package")

    steps.runner.run = run
    steps.build(source)
    (entry,) = (campaign.root / "build_cache").iterdir()
    if change == "source":
        (source / "build.sh").write_text("different build inputs")
    elif change == "environment":
        monkeypatch.setenv("CXXFLAGS", "-DCRC_BUILD_TEST=1")
    elif change == "package":
        (entry / "op.whl").write_bytes(b"corrupt wheel")
    elif change == "missing":
        (entry / "op.run").unlink()
    else:
        (entry / "packages.json").write_text("{broken json")

    steps.build(source)
    steps.build(source)
    assert len(builds) == 2
    assert (steps.work / "dist/op.run").read_bytes() == b"run package"
    assert (steps.work / "dist/op.whl").read_bytes() == b"wheel package"
