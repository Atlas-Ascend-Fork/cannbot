# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

from dataclasses import asdict, replace
import json
from pathlib import Path
import subprocess
import sys

import pytest

from cost_model import CostModel, Primitive, Profile, Record
from cost_model.contracts import SCHEMA, read_campaign
from cost_model.profile import CSV_SCHEMA, SCHEMA as PROFILE_SCHEMA, digest, write_manifest
from cost_model.projection import SOURCE, TARGET, project_310p3, project_310p3_campaign
from examples.fake_exp import FAKE_DEVICE
from examples.projected_add_plan import add_plans


@pytest.fixture
def projection_inputs(tmp_path):
    for soc, read, write in ((SOURCE, 32, 64), (TARGET, 16, 16)):
        (tmp_path / f"{soc}.ini").write_text(
            f"[version]\nSoC_version={soc}\n[SoCInfo]\nvector_core_cnt=7\nai_core_cnt=8\n"
            f"[AICoreSpec]\nub_size=262144\nubblock_size=32\ncube_freq=1000\n"
            f"[AICoreMemoryRates]\nddr_rate={read}\nddr_read_rate={read}\nub_to_ddr_rate={write}\n"
        )
    records = []
    for op, rate in (("GM->UB", 32), ("UB->GM", 64), ("Add", 128)):
        for n in (1024, 4096):
            key = Primitive.tile(op, "float32", "float32", n, 32)
            cycles = 50 + 4 * n // rate
            records.append(Record(key, cycles / 1.85, "msKPP fixture", original_cycles=cycles, modeled_soc=SOURCE))
    for path in ("MTE2->Vector", "Vector->MTE3", "MTE3->MTE2"):
        records.append(Record(Primitive("Sync", path=path), 2 / 1.85, "msKPP fixture",
                              original_cycles=2, modeled_soc=SOURCE))
    return Profile(FAKE_DEVICE, records, "source-fingerprint", SOURCE), tmp_path


def test_retimes_payload_and_recomputes_slot_overlap(projection_inputs):
    donor, directory = projection_inputs
    plans = add_plans()
    profile, info = project_310p3(donor, directory, plans)
    assert info["source_soc"] == SOURCE and profile.device.soc == TARGET
    for op in ("GM->UB", "UB->GM"):
        key = Primitive.tile(op, "float32", "float32", 4096, 32)
        assert profile.lookup(key).ns == 50 + 16384 / 16
    result = CostModel(profile).evaluate_plans(plans)
    fast, slow = result.variants
    assert fast.name == "add-2-slot" and result.status == "ranking uncertain"
    for a, b in zip(fast.cases, slow.cases, strict=True):
        assert a.time_ns < b.time_ns
        assert a.peak_ub_bytes == 2 * b.peak_ub_bytes
        assert a.gm_traffic_bytes == b.gm_traffic_bytes
        assert a.time_ns >= a.phase_resources[0]["gm_bandwidth_ns"]


def test_single_tile_does_not_benefit_from_second_slot(projection_inputs):
    plans = []
    for variant in add_plans():
        case = variant.cases[0]
        phase, = case.phases
        group, = phase.groups
        phase = replace(phase, groups=(replace(group, tiles_per_core=1),))
        plans.append(replace(variant, cases=(replace(case, phases=(phase,)),)))
    profile, _ = project_310p3(*projection_inputs, plans)
    a, b = CostModel(profile).evaluate_plans(plans).variants
    assert a.score_ns is not None and a.score_ns == b.score_ns


def test_projection_scope_and_source_coverage(projection_inputs):
    donor, directory = projection_inputs
    plan = add_plans()[0]
    with pytest.raises(ValueError, match="effective msKPP"):
        project_310p3(Profile(FAKE_DEVICE, (), modeled_soc="Ascend910B4"), directory, (plan,))
    phase, = plan.cases[0].phases
    group, = phase.groups
    multi = replace(phase, groups=(replace(group, cores=2),))
    with pytest.raises(ValueError, match="single-core"):
        project_310p3(donor, directory, (replace(plan, cases=(replace(plan.cases[0], phases=(multi,)),)),))
    # A missing donor timing must not borrow a calibrated ns value or invent a cost.
    subset = [r for key, r in donor.records.items() if key.op != "Add"]
    key = Primitive.tile("Add", "float32", "float32", 4096, 32)
    subset.append(Record(key, 1, "imported hardware calibration"))
    partial = Profile(FAKE_DEVICE, subset, "partial", SOURCE)
    profile, _ = project_310p3(partial, directory, (plan,))
    assert profile.lookup(key).ns is None
    assert CostModel(profile).evaluate_plans((plan,)).variants[0].score_ns is None


@pytest.mark.parametrize("fraction", [0.0, 0.5, 1.0])
def test_l2_weights_service_time_and_reschedules(projection_inputs, fraction):
    donor, directory = projection_inputs
    with (directory / f"{TARGET}.ini").open("a") as out:
        out.write("l2_read_rate=80\nl2_write_rate=48\nub_to_l2_rate=64\nl2_rate=40\n")
    plans = add_plans()
    profile, info = project_310p3(donor, directory, plans, l2_hit_rate=fraction)
    for op, rate in (("GM->UB", 80), ("UB->GM", 48)):
        key = Primitive.tile(op, "float32", "float32", 4096, 32)
        # 50 startup cycles are paid once even for a complete L2 hit.
        expected = 50 + 16384 * ((1 - fraction) / 16 + fraction / rate)
        assert profile.lookup(key).ns == pytest.approx(expected)
    results = {v.name: v.cases for v in CostModel(profile).evaluate_plans(plans).variants}
    for a, b in zip(results["add-2-slot"], results["add-1-slot"], strict=True):
        bound = a.gm_traffic_bytes["total"] * ((1 - fraction) / 16 + fraction / 40)
        assert a.phase_resources[0]["gm_bandwidth_ns"] == pytest.approx(bound)
        assert a.time_ns == pytest.approx(bound)
        if fraction == 1:
            # Both schedules saturate this fixture's slower shared L2 bus.
            assert b.time_ns == pytest.approx(bound)
        else:
            assert a.time_ns < b.time_ns
    cold, cold_info = project_310p3(donor, directory, plans)
    if fraction == 0:
        assert (profile.fingerprint, info) == (cold.fingerprint, cold_info)
    else:
        assert profile.fingerprint != cold.fingerprint and info["l2_hit_rate"] == fraction


@pytest.mark.parametrize("fraction", [-0.01, 1.1, float("nan"), float("inf")])
def test_invalid_l2_fraction(projection_inputs, fraction):
    with pytest.raises(ValueError, match="L2 hit rate"):
        project_310p3(*projection_inputs, add_plans(), l2_hit_rate=fraction)


def test_assumed_l2_requires_target_rates(projection_inputs):
    with pytest.raises(ValueError, match="l2_read_rate"):
        project_310p3(*projection_inputs, add_plans(), l2_hit_rate=1.0)


def test_composition_uses_donor_vector_cost_and_pipelined_dma(projection_inputs):
    donor, directory = projection_inputs
    plans = add_plans(relu=True)
    key = Primitive.tile("Relu", "float32", "float32", 4096, 32)
    complete = Profile(donor.device, [
        *donor.records.values(),
        Record(key, 5, "msKPP fixture", original_cycles=10, modeled_soc=SOURCE),
        *(Record(Primitive("Sync", path=path), 2, "msKPP fixture",
                 original_cycles=2, modeled_soc=SOURCE)
          for path in ("Vector->MTE2", "MTE3->Vector")),
    ], "composed", SOURCE)
    profile, info = project_310p3(complete, directory, plans, dma_overlap=True)
    assert profile.lookup(key).ns == 10
    for path in ("GM->UB", "UB->GM"):
        move = profile.lookup(Primitive.tile(path, "float32", "float32", 4096, 32))
        assert move.issue_interval_ns == 1024
        assert move.ns == 1074
    assert info["method"] == "single-aicore-pipelined-dma-v1"
    results = {v.name: v.cases for v in CostModel(profile).evaluate_plans(plans).variants}
    for a, b in zip(results["add-relu-2-slot"], results["add-relu-1-slot"], strict=True):
        assert a.time_ns is not None and b.time_ns is not None
        assert a.gm_traffic_bytes == b.gm_traffic_bytes
        assert a.gm_traffic_bytes["total"] == 12 * int(a.name.split("-")[1])
        assert a.peak_ub_bytes == 2 * b.peak_ub_bytes
        assert a.phase_resources[0]["scheduled_ns"] < b.phase_resources[0]["scheduled_ns"]
    partial, _ = project_310p3(donor, directory, plans, dma_overlap=True)
    assert partial.lookup(key).ns is None


def test_independent_queue_waits_and_fast_forward():
    from cost_model.evaluate import schedule_device, schedule_runs
    from cost_model.lowering import Action, Tile
    from cost_model.profile import Cost

    read, vec, write = (Primitive.tile(op, "float32", "float32", 32, 32)
                        for op in ("GM->UB", "Relu", "UB->GM"))
    tile = Tile((Action(read, "MTE2", ()), Action(vec, "Vector", (0,)),
                 Action(write, "MTE3", (1,))), 256, independent_io_queues=True)
    times = {read: 4, vec: 5, write: 7, Primitive("Sync", path="Vector->MTE2"): 1,
             Primitive("Sync", path="MTE3->Vector"): 1}
    costs = {key: Cost(ns, "exact") for key, ns in times.items()}
    assert schedule_runs(((tile, 2),), 1, costs).time_ns == 29
    assert schedule_runs(((tile, 3),), 2, costs).time_ns == 30
    for slots in (1, 2):
        assert schedule_runs(((tile, 1000),), slots, costs) == schedule_device([tile] * 1000, slots, costs)


def test_independent_queue_rejects_input_output_alias():
    from cost_model.lowering import InvalidPlan
    from cost_model.plan import lower_group

    phase, = add_plans(relu=True)[0].cases[0].phases
    group, = phase.groups
    store = replace(group.steps[-1], reads=group.steps[2].reads[:1])
    with pytest.raises(InvalidPlan, match="disjoint"):
        lower_group(replace(group, steps=(*group.steps[:-1], store)), FAKE_DEVICE, "Vector")


def test_target_dma_service_prices_only_measured_transfers(projection_inputs):
    from collections import Counter
    from cost_model.evaluate import PhaseSchedule, calibrated_phase_resources

    donor, directory = projection_inputs
    with (directory / f"{TARGET}.ini").open("a") as out:
        out.write("l2_read_rate=80\nl2_write_rate=80\nub_to_l2_rate=80\nl2_rate=80\n")
    data = dict(schema="310p3-warm-dma-service-v1", soc=TARGET, transfer_bytes=16384,
                capture_sha256="0" * 64, mixed_2r1w_bytes_per_ns=60,
                paths={"GM->UB": dict(fenced_pipe_ns=400, stream_interval_ns=300),
                       "UB->GM": dict(fenced_pipe_ns=500, stream_interval_ns=450)})
    path = directory / "service.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="requires DMA overlap"):
        project_310p3(donor, directory, add_plans(), dma_service=path)
    options = dict(dma_service=path, dma_overlap=True, l2_hit_rate=1)
    profile, info = project_310p3(donor, directory, add_plans(), **options)
    read, write = (Primitive.tile(op, "float32", "float32", 4096, 32)
                   for op in ("GM->UB", "UB->GM"))
    assert profile.lookup(read).ns == 400
    assert profile.lookup(read).issue_interval_ns == 300
    assert profile.lookup(replace(read, elements=1024)).ns is None
    assert info["dma_service"] == data
    phase = PhaseSchedule("Vector", 1, ())
    for copies, rate in ((2, 60), (1, 80)):
        stats = calibrated_phase_resources(profile, phase, Counter({read: copies, write: 1}))
        expected = "gm_mixed_2r1w" if copies == 2 else "gm_mixed"
        assert set(stats["rates_used"]) == {expected}
        assert stats["rates_used"][expected]["units_per_ns"] == rate
        assert stats["gm_bandwidth_ns"] == pytest.approx((copies + 1) * 16384 / rate)
    path.write_text(json.dumps(dict(data, capture_sha256=10 ** 63)))
    with pytest.raises(ValueError, match="capture digest"):
        project_310p3(donor, directory, add_plans(), **options)
    data["paths"]["GM->UB"]["stream_interval_ns"] = -1
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="positive"):
        project_310p3(donor, directory, add_plans(), **options)


def test_offline_campaign_uses_the_same_warm_projection(projection_inputs):
    donor, directory = projection_inputs
    with (directory / f"{TARGET}.ini").open("a") as out:
        out.write("l2_read_rate=80\nl2_write_rate=80\nub_to_l2_rate=80\nl2_rate=80\n")
    records = list(donor.records.values())
    for path in ("Vector->MTE2", "MTE3->Vector"):
        records.append(Record(Primitive("Sync", path=path), 2, "msKPP fixture",
                              original_cycles=2, modeled_soc=SOURCE))
    manifest_identity = dict(schema=PROFILE_SCHEMA, csv_schema=CSV_SCHEMA,
                             device=asdict(donor.device), grid=[asdict(r.key) for r in records],
                             overheads=[])
    manifest = directory / digest(manifest_identity) / "profile.json"
    manifest.parent.mkdir()
    write_manifest(manifest, manifest_identity, records, modeled_soc=SOURCE)

    baseline, candidate = add_plans()
    campaign = directory / "campaign.json"
    campaign.write_text(json.dumps(dict(
        evaluation_backend="standalone", operator="Add", description="FP32 addition",
        adapter_sha256="0" * 64, soc=TARGET, cann_version="9.2.0",
        projection_310p3_platform=".",
        cases=[dict(case_id=case.name, input_shape=[[int(case.name.split("-")[1])]] * 2,
                    dtype=["float32"] * 2, baseline_us=100, target_us=35)
               for case in baseline.cases],
    )))
    proposal = dict(id="two-slots", title="Use two slots", cases=[asdict(c) for c in candidate.cases],
                    affected_case_ids=[c.name for c in candidate.cases])
    bundle = directory / "ideas.json"
    bundle.write_text(json.dumps(dict(schema=SCHEMA, identity=read_campaign(campaign).identity,
                                      reference=[asdict(c) for c in baseline.cases], ideas=[proposal])))
    result = json.loads(subprocess.check_output([
        sys.executable, "-m", "cost_model.contracts", "--campaign", str(campaign),
        "--contracts", str(bundle), "--profile", str(manifest), "--model-only",
    ], cwd=Path(__file__).resolve().parents[2]))
    _, provenance = project_310p3_campaign(Profile.load(manifest), directory, (baseline, candidate))
    assert result["projection"] == provenance
    assert result["selected_idea_id"] == "two-slots"

    from campaign_foundation.staged_plans import rank_stage

    profile, _ = project_310p3_campaign(Profile.load(manifest), directory, (baseline,))
    invalid = json.loads(json.dumps(proposal))
    invalid["id"] = "half-size-dma"
    invalid["cases"][0]["phases"][0]["groups"][0]["steps"][0]["primitive"]["elements"] = 2048
    evidence, chosen = rank_stage(
        "dataflow", [invalid, proposal], 2, baseline, read_campaign(campaign), CostModel(profile),
        model_only=True, scales=None, ub_capacity_fraction=1.0, projection=provenance,
    )
    assert chosen["idea"]["id"] == "two-slots"
    assert "contiguous FP32 GM/UB transfers of 4096 elements" in evidence["rejected"][0]["reason"]
