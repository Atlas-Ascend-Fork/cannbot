# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

import csv
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from campaign_foundation.profiled_alternative import ProfiledAlternative
from campaign_foundation.realization import source_hashes
from campaign_foundation.state import _digest
from cost_model.profile import file_digest
from test_search import source_tree


@pytest.fixture
def script_path(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))


def test_profiled_alternative_handoff_and_source_pin(tmp_path):
    source = tmp_path / "profiled-source"
    source_tree(source)
    case = {
        "name": "level1/exp_1",
        "phases": [
            {"core_type": "Vector", "groups": [{"allocations": [], "slots": 1}]},
        ],
    }
    proposal = tmp_path / "proposal.json"
    proposal.write_text(json.dumps({"id": "prepared", "cases": [case]}))
    manifest = tmp_path / "prepared.json"
    manifest.write_text(
        json.dumps(
            {
                "source": source.name,
                "source_sha256": _digest(source),
                "proposal": proposal.name,
                "proposal_sha256": file_digest(proposal),
                "source_checks": [],
            }
        )
    )
    alternative = ProfiledAlternative(manifest, "Exp")
    work = tmp_path / "trial"
    workspace = work / "source"
    workspace.mkdir(parents=True)
    (workspace / "obsolete-build-input.h").write_text("only in the parent")
    (workspace / "CONTRACT.md").write_text("keep the task contract")
    alternative.role("explore", workspace, '{"stage": "dataflow"}')
    assert (
        json.loads((workspace / "handoff.json").read_text())["ideas"][0]["id"]
        == "prepared"
    )
    selected = work / "crc-selected-contract.json"
    selected.write_text(
        json.dumps({"plan": {"variants": [{"name": "prepared", "cases": [case]}]}})
    )
    alternative.role("implement", workspace, "")
    realized = json.loads((workspace / "implementation.json").read_text())
    assert realized["selected_contract_sha256"] == file_digest(selected)
    assert realized["cases"][0]["buffers"] == []
    assert not (workspace / "obsolete-build-input.h").exists()
    assert (workspace / "CONTRACT.md").read_text() == "keep the task contract"
    (source / "csrc/ops/exp/op_kernel/exp_kernel.cpp").write_text(
        "changed after profiling"
    )
    with pytest.raises(ValueError, match="source changed"):
        alternative.role("implement", workspace, "")


def _write_sweep_manifest(tmp_path):
    entries = []
    case = {
        "name": "level1/exp_1",
        "phases": [
            {"core_type": "Cube", "groups": [{"allocations": [], "slots": 1}]},
        ],
    }
    kernel = "csrc/ops/exp/op_kernel/exp_kernel.cpp"
    for name in ("cube-32x128", "cube-64x64", "pack-input"):
        source = tmp_path / name
        source_tree(source)
        (source / kernel).write_text(name)
        proposal = tmp_path / f"{name}.json"
        proposal.write_text(json.dumps({"id": name, "cases": [case]}))
        entries.append(
            {
                "source": source.name,
                "source_sha256": _digest(source),
                "proposal": proposal.name,
                "proposal_sha256": file_digest(proposal),
                "source_checks": [],
            }
        )
    entries[-1]["stage"] = "dataflow"
    manifest = tmp_path / "sweep.json"
    baseline = tmp_path / "baseline"
    source_tree(baseline)
    manifest.write_text(
        json.dumps(
            {
                "stage": "tiling",
                "operator": "Exp",
                "case_ids": [case["name"]],
                "baseline_source_sha256": _digest(baseline),
                "alternatives": entries,
            }
        )
    )
    return manifest, baseline, kernel, case, entries


def test_profiled_sweep_only_offers_proposals_in_its_stage_and_replays_the_winner(
    tmp_path,
):
    manifest, baseline, kernel, case, entries = _write_sweep_manifest(tmp_path)
    sweep = ProfiledAlternative(
        manifest, "Exp", case_ids=[case["name"]], baseline_source=baseline
    )
    with pytest.raises(ValueError, match="different operator"):
        ProfiledAlternative(manifest, "GroupedMatmul", baseline_source=baseline)
    with pytest.raises(ValueError, match="case IDs differ"):
        ProfiledAlternative(
            manifest, "Exp", case_ids=["other"], baseline_source=baseline
        )
    with pytest.raises(ValueError, match="baseline differs"):
        ProfiledAlternative(
            manifest, "Exp", baseline_source=tmp_path / entries[0]["source"]
        )
    workspace = tmp_path / "trial/source"
    workspace.mkdir(parents=True)
    handoff = workspace / "handoff.json"
    sweep.role("explore", workspace, '{"stage": "dataflow"}')
    assert [row["id"] for row in json.loads(handoff.read_text())["ideas"]] == [
        "pack-input"
    ]
    sweep.role("explore", workspace, '{"stage": "tiling"}')
    assert [row["id"] for row in json.loads(handoff.read_text())["ideas"]] == [
        "cube-32x128",
        "cube-64x64",
    ]
    selected = workspace.parent / "crc-selected-contract.json"
    selected.write_text(
        json.dumps({"plan": {"variants": [{"name": "cube-64x64", "cases": [case]}]}})
    )
    sweep.role("implement", workspace, "")
    assert (workspace / kernel).read_text() == "cube-64x64"


def _write_vector_capture(tmp_path, identity, campaign, case_id, source):
    capture = tmp_path / "capture"
    reports = capture / "PROF_smoke/mindstudio_profiler_output"
    reports.mkdir(parents=True)
    extension = tmp_path / "runtime.so"
    extension.write_bytes(b"binary")
    manifest = capture / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "identity": identity,
                "task_hashes": campaign.task_hashes,
                "case_ids": [case_id],
                "source_hashes": source_hashes(source, "Concat"),
                "source_sha256": _digest(source),
                "device": "Ascend910B4",
                "samples": 2,
                "marker": "marker",
                "marker_mode": "paired",
                "marker_auxiliary": [],
                "extension": str(extension),
                "extension_sha256": file_digest(extension),
            }
        )
    )
    return reports, capture


def _write_vector_samples(reports):
    raw = reports / "op_summary.csv"
    with raw.open("w", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(
            [
                "Task Start Time(us)",
                "Task Duration(us)",
                "Op Name",
                "Task Type",
                "Block Num",
            ]
        )
        symbols = [
            "warmup",
            "marker",
            "concat",
            "marker",
            "materialize",
            "marker",
            "concat",
            "marker",
        ]
        for index, symbol in enumerate(symbols):
            writer.writerow([index * 10, index, symbol, "AI_VECTOR_CORE", 2])


def _write_vector_topology(tmp_path):
    topology = tmp_path / "topology.json"
    topology.write_text(
        json.dumps(
            {
                "case_runs": [
                    {
                        "case_id": "1",
                        "target_kernel_sequence": ["concat"],
                        "ub_buffers": [{"input_queue": 128}],
                    }
                ]
            }
        )
    )
    return topology


def test_vector_only_capture_uses_campaign_operator_and_paired_markers(
    tmp_path, script_path
):
    from operator_plan import build_plan

    source = tmp_path / "source"
    source_tree(source)
    (source / "csrc/ops/exp").rename(source / "csrc/ops/concat")
    case_id = "level1/concat_1"
    identity = {"operator": "Concat", "rel_path": "level1/concat"}
    campaign = SimpleNamespace(
        identity=identity,
        case_ids=(case_id,),
        rows=[([], "float16", {})],
        task_hashes={"cases.csv": "case-pin"},
    )
    reports, capture = _write_vector_capture(
        tmp_path, identity, campaign, case_id, source
    )
    _write_vector_samples(reports)
    topology = _write_vector_topology(tmp_path)
    plan, costs, receipt = build_plan(
        "baseline",
        campaign,
        source,
        capture,
        topology,
        tmp_path,
        SimpleNamespace(soc="Ascend910B4"),
    )
    assert plan.cases[0].phases[0].core_type == "Vector"
    (reserve,) = plan.cases[0].phases[0].groups[0].allocations
    assert (reserve.name, reserve.dtype, reserve.elements, reserve.space) == (
        "input_queue",
        "uint8",
        128,
        "UB",
    )
    assert costs[0].key.op == "Ascend:ConcatKernel"
    assert costs[0].key.dtype == "float16"
    assert costs[0].ns == 4000
    assert receipt["cases"][case_id][0]["sample_ns"] == [2000, 6000]
    (source / "CMakeLists.txt").write_text("changed build inputs")
    with pytest.raises(ValueError, match="different source snapshot"):
        build_plan(
            "baseline",
            campaign,
            source,
            capture,
            topology,
            tmp_path,
            SimpleNamespace(soc="Ascend910B4"),
        )


def test_operator_recipe_is_anchored_to_its_own_sources(tmp_path, script_path):
    from propose_operator_variants import plan_edits

    source = tmp_path / "source"
    source_tree(source)
    kernel = "csrc/ops/exp/op_kernel/exp_kernel.cpp"
    (source / kernel).write_text("constexpr int tile = 32;")
    topology = tmp_path / "topology.json"
    topology.write_text("{}")
    recipes = tmp_path / "recipes.json"
    edit = {"path": kernel, "from": "tile = 32", "to": "tile = 64"}
    row = {
        "id": "wide-tile",
        "edits": [edit],
        "topology": topology.name,
        "expected_mechanism": "wider tiles",
    }
    recipes.write_text(json.dumps({"operator": "Exp", "variants": [row]}))
    _, _, changes = plan_edits(source, "Exp", recipes)[0]
    assert list(changes.values()) == ["constexpr int tile = 64;"]
    edit["path"] = "CMakeLists.txt"
    (source / edit["path"]).write_text(edit["from"])
    recipes.write_text(json.dumps({"operator": "Exp", "variants": [row]}))
    with pytest.raises(ValueError, match="outside the Exp operator"):
        plan_edits(source, "Exp", recipes)
