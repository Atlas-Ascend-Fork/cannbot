# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

from dataclasses import asdict, replace

import pytest

from cost_model import (
    CostModel,
    DenseMatmul,
    DenseMatmulModel,
    Device,
    OperatorPlan,
    Profile,
    Record,
)
from cost_model.cli import read_plan_case


def _dense_matmul_calibration():
    sha = "d" * 64
    device = Device(
        "Ascend910B4",
        196608,
        32,
        32,
        40,
        "fixture sha256:" + sha,
        "Ascend910B",
        20,
        {"L1": 524288, "L0A": 65536, "L0B": 65536, "L0C": 131072},
    )
    doc = dict(
        schema="crc-dense-fp16-gemm-scale-v1",
        unit="ns",
        soc=device.soc,
        platform_sha256=sha,
        blocks=[1, 2, 4],
        modeled_soc="Ascend910B1",
        factor=0.5,
    )
    model = DenseMatmulModel(doc)
    return device, doc, model


def test_dense_matmul_public_plan_and_hardware_correction():
    device, doc, model = _dense_matmul_calibration()
    spec = DenseMatmul(m=128, k=64, n=48, panel_k=32, blocks=2)
    case = read_plan_case({"name": "gemm", "dense_matmul": asdict(spec)})
    assert read_plan_case(asdict(case)) == case == spec.plan("gemm")

    def run(plan=case, records=(), device=device, correction=model):
        return (
            CostModel(Profile(device, records), matmul_model=correction)
            .evaluate_plans([OperatorPlan("two", (plan,))])
            .variants[0]
            .cases[0]
        )

    missing = run()
    assert missing.status == "incomplete" and missing.time_ns is None
    assert missing.gm_traffic_bytes["GM->L1"] == 2 * (128 * 64 + 2 * 64 * 48)
    assert missing.gm_traffic_bytes["L0C->GM"] == 4 * 128 * 48
    keys = {u.primitive.path for u in missing.costs}
    assert "L0C->GM/NZ->ND/64x48" in keys
    assert {
        f"L0A+L0B->L0C/NZ/64x32x48/{mode}" for mode in ("init", "accumulate")
    } <= keys

    records = tuple(
        Record(
            u.primitive, 100, "fixture", original_cycles=20, modeled_soc="Ascend910B1"
        )
        for u in missing.costs
    )
    analytic = run(records=records, correction=None)
    cost = run(records=records)
    assert cost.time_ns == analytic.time_ns * model.factor
    assert (
        cost.analytic_time_ns == analytic.time_ns
        and cost.timing_source == "dense_matmul_analytic_task"
    )
    assert run(replace(case, dense_matmul=None), records).time_ns == analytic.time_ns
    assert (
        run(records=records, device=replace(device, provenance="other")).time_ns
        == analytic.time_ns
    )
    measured = [replace(r, original_cycles=None) for r in records]
    assert run(records=measured).time_ns == analytic.time_ns
    assert run(replace(case, dense_matmul=replace(spec, blocks=1))).status == "rejected"
    assert run(device=replace(device, cube_cores=1)).status in (
        "rejected",
        "unsupported",
    )
    with pytest.raises(ValueError):
        replace(spec, k=65)
    with pytest.raises(ValueError):
        DenseMatmulModel({**doc, "factor": 0})


def test_ping_pong_overlap_reuse_capacity_and_one_panel():
    device = Device(
        "test",
        196608,
        32,
        32,
        40,
        "fixture",
        "test",
        20,
        {"L1": 524288, "L0A": 65536, "L0B": 65536, "L0C": 131072},
    )
    single = DenseMatmul(128, 128, 64, 32, 2)
    double = replace(single, buffers=2)

    def estimate(spec, records=()):
        plan = read_plan_case({"name": "m", "dense_matmul": asdict(spec)})
        return (
            CostModel(Profile(device, records))
            .evaluate_plans([OperatorPlan("v", (plan,))])
            .variants[0]
            .cases[0]
        )

    steps = {s.id: s for s in double.plan("m").phases[0].groups[0].steps}
    assert steps["load-a-1"].after == ()
    assert steps["load-a-2"].after == ("move-b-0",)
    assert steps["mmad-0"].reads[:2] == steps["mmad-2"].reads[:2]
    assert steps["mmad-1"].reads[:2] != steps["mmad-0"].reads
    assert steps["mmad-1"].reads[-1] == steps["mmad-0"].writes[0]
    a, b = estimate(single), estimate(double)
    assert a.gm_traffic_bytes == b.gm_traffic_bytes
    for space in ("L1", "L0A", "L0B"):
        assert b.peak_local_memory_bytes[space] == 2 * a.peak_local_memory_bytes[space]
    assert a.peak_local_memory_bytes["L0C"] == b.peak_local_memory_bytes["L0C"]
    keys = {u.primitive for c in (a, b) for u in c.costs}
    records = [Record(key, 1 if key.op == "Sync" else 100, "fixture") for key in keys]
    assert estimate(double, records).time_ns < estimate(single, records).time_ns
    one_panel = replace(single, k=single.panel_k)
    assert one_panel.plan("m").phases == replace(one_panel, buffers=2).plan("m").phases
    wide = DenseMatmul(256, 192, 64, 96, 1)
    assert estimate(wide).status == "incomplete"
    assert estimate(replace(wide, buffers=2)).status == "rejected"
    with pytest.raises(ValueError):
        replace(single, buffers=True)


def _scaled_panel_model(grid):
    sha = "1" * 64
    device = Device(
        "Ascend910B4",
        196608,
        32,
        32,
        40,
        "test sha256:" + sha,
        "Ascend910B",
        20,
        {"L1": 524288, "L0A": 65536, "L0B": 65536, "L0C": 131072},
    )
    doc = dict(
        schema="crc-dense-fp16-gemm-scale-v1",
        unit="ns",
        soc=device.soc,
        platform_sha256=sha,
        blocks=[1],
        modeled_soc="Ascend910B1",
        factor=0.5,
        panel_transfers=grid,
    )
    model = DenseMatmulModel(doc)
    return device, model


def test_panel_service_interpolates_total_time_and_reschedules_shared_load_keys():
    from itertools import product
    from cost_model.matmul import PanelTransfers

    axes = dict(blocks=[1], m=[64, 128], panel_k=[64], n=[64], panels=[1, 4])
    grid = dict(
        axes=axes, ns_per_pair=[m / p + 20 for _, m, _, _, p in product(*axes.values())]
    )
    transfers = PanelTransfers(grid)
    spec = DenseMatmul(96, 128, 64, 64, 1, 2)
    assert transfers.total_ns(spec) == pytest.approx(96 + 2 * 20)
    assert transfers.total_ns(replace(spec, blocks=2)) is None
    assert transfers.total_ns(replace(spec, k=320)) is None
    with pytest.raises(ValueError):
        PanelTransfers({**grid, "ns_per_pair": [0]})

    device, model = _scaled_panel_model(grid)
    spec = replace(spec, m=64)  # Both operands use the very same 64x64 primitive key.

    def run(plan, records):
        return (
            CostModel(Profile(device, records), matmul_model=model)
            .evaluate_plans([OperatorPlan("v", (plan.plan("g"),))])
            .variants[0]
            .cases[0]
        )

    missing = run(spec, ())
    outside = replace(spec, k=320)
    keys = {
        u.primitive for estimate in (missing, run(outside, ())) for u in estimate.costs
    }
    records = [
        Record(
            key,
            100 if key.op == "TaskStart" else 1,
            "fixture",
            original_cycles=1,
            modeled_soc="Ascend910B1",
        )
        for key in keys
    ]
    result = run(spec, records)
    assert result.timing_source == "dense_matmul_panel_service"
    assert result.phase_resources[0]["panel_transfer_ns"] == pytest.approx(104)
    assert result.time_ns == pytest.approx(
        result.phase_resources[0]["calibrated_scheduled_ns"] + 100
    )
    assert result.time_ns >= 204
    assert run(outside, records).timing_source == "dense_matmul_analytic_task"


def _separate_phase_estimator(device, digest):
    cal = DenseMatmulModel(
        dict(
            schema="crc-dense-fp16-gemm-scale-v1",
            unit="ns",
            soc=device.soc,
            platform_sha256=digest,
            blocks=[1],
            modeled_soc="Ascend910B1",
            factor=0.5,
        )
    )

    def estimate(plan, records=(), correction=cal):
        return (
            CostModel(
                Profile(device, records), matmul_model=correction, pointwise_model=None
            )
            .evaluate_plans([OperatorPlan("v", (plan,))])
            .variants[0]
            .cases[0]
        )

    return estimate


def _mixed_launch_device():
    digest = "a" * 64
    device = Device(
        "Ascend910B4",
        196608,
        32,
        32,
        40,
        "fixture sha256:" + digest,
        "Ascend910B",
        20,
        {"L1": 524288, "L0A": 65536, "L0B": 65536, "L0C": 131072},
    )
    return digest, device


def _assert_invalid_launch_boundaries(case, spec, estimate, vec, records):
    stale = replace(case.phases[0], dense_matmul=replace(spec, blocks=2))
    assert estimate(replace(case, phases=(stale, vec)), records).status == "rejected"
    mixed_launch = replace(
        case, phases=(case.phases[0], replace(vec, launch_blocks=None))
    )
    assert estimate(mixed_launch, records).time_ns is None


def test_separate_cube_and_vector_launches_preserve_calibration_and_boundaries():
    from cost_model import Buffer, CasePlan, Phase, Primitive, Slice, Step, WorkGroup

    digest, device = _mixed_launch_device()
    spec = DenseMatmul(64, 128, 32, 32, 1, 2)
    src, out = Slice("x", 0, 256), Slice("y", 0, 256)

    def key(op):
        return Primitive.tile(op, "float32", "float32", 256, 32)

    group = WorkGroup(
        (Buffer("x", "float32", 256), Buffer("y", "float32", 256)),
        (
            Step("load", key("GM->UB"), writes=(src,)),
            Step("relu", key("Relu"), (src,), (out,)),
            Step("store", key("UB->GM"), (out,)),
        ),
        tiles_per_core=8,
    )
    vec = Phase((group,), "Vector", 1)
    case = read_plan_case(
        {"name": "mixed", "phases": [{"dense_matmul": asdict(spec)}, asdict(vec)]}
    )
    assert case.phases == (spec.phase(), vec)
    assert read_plan_case(asdict(case)) == case
    estimate = _separate_phase_estimator(device, digest)
    incomplete = estimate(case)
    assert incomplete.status == "incomplete"
    records = [
        Record(
            u.primitive, 50, "fixture", original_cycles=20, modeled_soc="Ascend910B1"
        )
        for u in incomplete.costs
    ]
    whole = estimate(case, records)
    assert (
        whole.time_ns
        == estimate(spec.plan("c"), records).time_ns
        + estimate(CasePlan("v", (vec,)), records).time_ns
    )
    assert whole.timing_source == "per_launch"
    assert whole.analytic_time_ns == estimate(case, records, None).time_ns
    assert whole.startup_ns == 100
    assert whole.phase_resources[0]["timing_source"] == "dense_matmul_analytic_task"
    assert (
        estimate(case, [r for r in records if r.key.op != "Relu"]).status
        == "incomplete"
    )
    _assert_invalid_launch_boundaries(case, spec, estimate, vec, records)
