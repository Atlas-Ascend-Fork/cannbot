# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

from dataclasses import replace

import pytest

import cost_model
from cost_model.graph import DTYPE_BYTES, Case, MathGraph, Node, TensorType
from cost_model.pointwise import PointwiseModel
from cost_model.profile import ResourceRate
from examples.fake_exp import FAKE_DEVICE


def _pointwise_records(load, vector, store):
    items = []
    for k, ns in [
        (load, 10),
        (vector, 7),
        (store, 10),
        (cost_model.Primitive("TaskStart", path="Vector", elements=1), 20),
        (cost_model.Primitive("Sync", path="MTE2->Vector"), 1),
        (cost_model.Primitive("Sync", path="Vector->MTE3"), 1),
    ]:
        items.append(cost_model.Record(k, ns, "test"))
    return items


def _pointwise_device_and_curve():
    sha = "e" * 64
    device = replace(FAKE_DEVICE, provenance="test sha256:" + sha)
    document = dict(
        schema=PointwiseModel.schema,
        unit="ns",
        soc=device.soc,
        platform_sha256=sha,
        alignment_bytes=32,
        curves=[
            dict(dtype="float16", inputs=1, blocks=1, points=[[32, 140], [96, 220]])
        ],
    )
    model = PointwiseModel(document)
    return device, document, model


def _unary_plan_and_records(device):
    x, y = (cost_model.Slice(n, 0, 64) for n in ("x", "y"))
    load, vector, store = (
        cost_model.Primitive.tile(op, "float16", "float16", 64, 32)
        for op in ("GM->UB", "Relu", "UB->GM")
    )
    steps = (
        cost_model.Step("load", load, writes=(x,)),
        cost_model.Step("relu", vector, reads=(x,), writes=(y,)),
        cost_model.Step("store", store, reads=(y,)),
    )
    group = cost_model.WorkGroup(
        tuple(cost_model.Buffer(n, "float16", 64) for n in ("x", "y")), steps
    )
    phase = cost_model.Phase((group,), launch_blocks=1)
    plans = (
        cost_model.OperatorPlan(
            "plain", (cost_model.CasePlan("arbitrary-name", (phase,)),)
        ),
    )
    records = _pointwise_records(load, vector, store)
    profile = cost_model.Profile(device, records)
    return plans, records, profile


def _check_pointwise_fallbacks(baseline, model, profile, device, records):
    for case in (
        replace(baseline, status="incomplete"),
        replace(baseline, tail_start_element=32),
        replace(baseline, phase_resources=baseline.phase_resources * 2),
        replace(
            baseline,
            phase_resources=(
                {**baseline.phase_resources[0], "irregular_gm_access": True},
            ),
        ),
        replace(baseline, timing_scope="execution"),
    ):
        assert model.apply(profile, case) is case
    assert (
        model.apply(
            cost_model.Profile(replace(device, provenance="other"), records), baseline
        )
        is baseline
    )
    assert (
        model.apply(profile, replace(baseline, physical_lower_bound_ns=500)).time_ns
        == 520
    )


def test_pointwise_interpolation_scoring_and_fallback():
    device, document, model = _pointwise_device_and_curve()
    plans, records, profile = _unary_plan_and_records(device)
    baseline = (
        cost_model.CostModel(profile, pointwise_model=None)
        .evaluate_plans(plans)
        .variants[0]
        .cases[0]
    )
    result = (
        cost_model.CostModel(profile, pointwise_model=model)
        .evaluate_plans(plans)
        .variants[0]
        .cases[0]
    )
    assert (
        result.time_ns == result.device_time_ns == 187
        and result.analytic_time_ns == baseline.time_ns
    )
    assert result.timing_source == "pointwise_task" and result.overlap_range_ns is None
    _check_pointwise_fallbacks(baseline, model, profile, device, records)
    bounded = (
        cost_model.CostModel(
            cost_model.Profile(
                device,
                records,
                resource_rates=[ResourceRate("Vector", 1, "gm_mixed", 0.5, "test")],
            ),
            pointwise_model=model,
        )
        .evaluate_plans(plans)
        .variants[0]
        .cases[0]
    )
    assert bounded.time_ns == 20 + 256 / 0.5
    document["curves"][0]["points"] = [[96, 140], [128, 220]]
    assert PointwiseModel(document).apply(profile, baseline) is baseline
    document["curves"][0]["points"] = [[96, 140], [96, 220]]
    with pytest.raises(ValueError, match="sample"):
        PointwiseModel(document)


def _cases_by_spill(slots, graph, model, extent):
    entries = {}
    for v in model.evaluate(graph, (Case("test", dimensions={"N": extent}),)).variants:
        if v.buffers != slots:
            continue
        entries[v.spill] = v.cases[0]
    return entries


def _unary_estimator():
    device = replace(FAKE_DEVICE, provenance="test sha256:" + "e" * 64)
    doc = dict(
        schema=PointwiseModel.schema,
        unit="ns",
        soc=device.soc,
        platform_sha256="e" * 64,
        alignment_bytes=32,
        curves=[
            dict(dtype="float16", inputs=1, blocks=1, points=[[32, 140], [96, 220]])
        ],
    )
    ops = ("GM->UB", "Abs", "UB->GM")
    records = [
        cost_model.Record(
            cost_model.Primitive.tile(op, "float16", "float16", 64, 32), ns, "test"
        )
        for op, ns in zip(ops, (10, 7, 10))
    ]
    records += [
        cost_model.Record(
            cost_model.Primitive("TaskStart", path="Vector", elements=1), 20, "test"
        )
    ]
    records += [
        cost_model.Record(cost_model.Primitive("Sync", path=path), 1, "test")
        for path in ("MTE2->Vector", "Vector->MTE3", "slot_reuse")
    ]
    profile = cost_model.Profile(device, records)
    tensor = TensorType(("N",), "float16")

    def run(calibration, extent=64, slots=1, depth=2):
        names = ["x"] + [f"v{i}" for i in range(depth)]
        nodes = tuple(
            Node(out, "Abs", (src,), tensor) for src, out in zip(names, names[1:])
        )
        graph = MathGraph({"x": tensor}, nodes, (names[-1],))
        model = cost_model.CostModel(
            profile,
            (64,),
            core_limits=(1,),
            pointwise_model=PointwiseModel(calibration),
        )
        return _cases_by_spill(slots, graph, model, extent)

    return doc, run


def _check_fusion_depths(planes, surface, multi, run, doc):
    high_planes = [
        dict(
            tiles_per_core=p["tiles_per_core"],
            points=[[n, v + 600] for n, v in p["points"]],
        )
        for p in planes
    ]
    high = {**surface, "stages": 8, "planes": high_planes}
    long_model = {**multi, "unary_multitile": [high, surface]}
    for depth in (4, 5, 6, 7, 8):
        fused = run(long_model, 192, depth=depth)[False]
        assert fused.timing_source == "unary_fusion_multitile_task"
        assert fused.time_ns == 275 + (depth - 2) * 100 + 3 * depth * 7
    assert run(multi, 192, depth=5) == run(doc, 192, depth=5)
    assert run(long_model, 64, depth=5) == run(doc, 64, depth=5)
    assert run(long_model, 192, depth=9) == run(doc, 192, depth=9)
    outside = {
        **high,
        "planes": [
            dict(tiles_per_core=r, points=[[96, 700], [128, 800]]) for r in (2, 4)
        ],
    }
    assert run({**multi, "unary_multitile": [surface, outside]}, 192, depth=5) == run(
        doc, 192, depth=5
    )
    return long_model


def _assert_stride_specific_fusion(long_model, run):
    def stride_row(depth, value, waves):
        return dict(
            dtype="float16",
            blocks=1,
            stages=depth,
            remainder_bytes=waves[0] * 2 % 128,
            planes=[
                dict(tiles_per_core=count, points=[[w, value] for w in waves])
                for count in (2, 4)
            ],
        )

    rows = [
        stride_row(3, 300, (64, 128)),
        stride_row(8, 800, (64, 128)),
        stride_row(3, 900, (32, 96)),
        stride_row(8, 1900, (32, 96)),
    ]

    def stride_model(rows):
        return {
            **long_model,
            "unary_stride_grid": {"period_bytes": 128, "curves": rows},
        }

    result = run(stride_model(rows), 192, depth=5)[False]
    assert (
        result.time_ns == 500 + 3 * 5 * 7
        and result.timing_source == "unary_fusion_stride_task"
    )
    for partial in (rows[2:], rows[1:], [stride_row(3, 300, (128, 192)), *rows[1:]]):
        assert run(stride_model(partial), 192, depth=5) == run(long_model, 192, depth=5)
    assert run(stride_model(rows), 192, depth=3) == run(long_model, 192, depth=3)
    with pytest.raises(ValueError, match="stride remainder"):
        PointwiseModel(stride_model([{**rows[0], "remainder_bytes": 32}]))


def test_fused_unary_counts_repeated_stages_and_charges_one_task():
    doc, run = _unary_estimator()

    old = run(doc)
    new = run({**doc, "unary_fusion": True})
    assert new[False].time_ns == 180 + 2 * 7
    assert new[False].timing_source == "unary_fusion_task"
    assert old[False].time_ns == new[False].analytic_time_ns
    assert new[True] == old[True]
    planes = [
        dict(tiles_per_core=2, points=[[32, 100], [96, 200]]),
        dict(tiles_per_core=4, points=[[32, 300], [96, 500]]),
    ]
    surface = dict(dtype="float16", stages=2, blocks=1, planes=planes)
    multi = {**doc, "unary_fusion": True, "unary_multitile": [surface]}
    repeated = run(multi, 192)
    assert repeated[False].timing_source == "unary_fusion_multitile_task"
    assert repeated[False].time_ns == (150 + 400) / 2 + 3 * 2 * 7
    assert repeated[True] == run(doc, 192)[True]
    assert run(multi, 320) == run(doc, 320)
    assert run(multi, 192, slots=2) == run(doc, 192, slots=2)
    with pytest.raises(ValueError, match="multi-tile unary fusion surface"):
        PointwiseModel({**doc, "unary_multitile": [surface, surface]})
    long_model = _check_fusion_depths(planes, surface, multi, run, doc)

    _assert_stride_specific_fusion(long_model, run)


def _cast_records(load, cast, vector_ns, store):
    items = []
    for k, ns in (
        (load, 10),
        (cast, vector_ns),
        (store, 20),
        (cost_model.Primitive("TaskStart", path="Vector", elements=1), 15),
        (cost_model.Primitive("Sync", path="MTE2->Vector"), 1),
        (cost_model.Primitive("Sync", path="Vector->MTE3"), 1),
    ):
        items.append(cost_model.Record(k, ns, "test"))
    return items


def _cast_calibration_curves(device, sha):
    document = dict(
        schema=PointwiseModel.schema,
        unit="ns",
        soc=device.soc,
        platform_sha256=sha,
        alignment_bytes=32,
        curves=[
            dict(dtype="float16", inputs=1, blocks=1, points=[[32, 700], [96, 700]])
        ],
    )
    directional = dict(
        input_bytes=2, output_bytes=4, blocks=1, points=[[32, 120], [96, 200]]
    )
    old = PointwiseModel(document)
    widen_byte = dict(
        input_bytes=1,
        output_bytes=2,
        blocks=1,
        points=[[32, 50], [96, 70]],
        dtype_pairs=[["int8", "float16"], ["uint8", "float16"]],
    )
    narrow_byte = dict(
        input_bytes=2,
        output_bytes=1,
        blocks=1,
        points=[[32, 80], [96, 100]],
        dtype_pairs=[["float16", "int8"], ["float16", "uint8"]],
    )
    model = PointwiseModel(
        {**document, "cast_curves": [directional, widen_byte, narrow_byte]}
    )
    return document, directional, old, widen_byte, model


def _cast_plan_and_profile(src, dst, vector_ns, device):
    load = cost_model.Primitive.tile("GM->UB", src, src, 64, 32)
    cast = cost_model.Primitive.tile("Cast", src, dst, 64, 32)
    store = cost_model.Primitive.tile("UB->GM", dst, dst, 64, 32)
    records = _cast_records(load, cast, vector_ns, store)
    profile = cost_model.Profile(device, records)
    x, y = cost_model.Slice("x", 0, 64), cost_model.Slice("y", 0, 64)
    group = cost_model.WorkGroup(
        (cost_model.Buffer("x", src, 64), cost_model.Buffer("y", dst, 64)),
        (
            cost_model.Step("in", load, writes=(x,)),
            cost_model.Step("op", cast, reads=(x,), writes=(y,)),
            cost_model.Step("out", store, reads=(y,)),
        ),
    )
    plans = (
        cost_model.OperatorPlan(
            "one",
            (
                cost_model.CasePlan(
                    "shape", (cost_model.Phase((group,), launch_blocks=1),)
                ),
            ),
        ),
    )
    return plans, profile


def _assert_directional_casts(device, old, model):
    for src, dst, vector_ns, body_ns in (
        ("float16", "float32", 7, 160),
        ("int16", "float32", 12, 160),
        ("int8", "float16", 6, 60),
        ("uint8", "float16", 9, 60),
        ("float16", "int8", 12, 90),
        ("float16", "uint8", 15, 90),
        ("int8", "bfloat16", 8, None),
        ("bool", "float16", 8, None),
        ("int16", "uint8", 8, None),
        ("float32", "float16", 9, None),
        ("int32", "float32", 8, None),
    ):
        plans, profile = _cast_plan_and_profile(src, dst, vector_ns, device)
        baseline = (
            cost_model.CostModel(profile, pointwise_model=old)
            .evaluate_plans(plans)
            .variants[0]
            .cases[0]
        )
        actual = (
            cost_model.CostModel(profile, pointwise_model=model)
            .evaluate_plans(plans)
            .variants[0]
            .cases[0]
        )
        if body_ns is not None:
            assert actual.time_ns == body_ns + vector_ns
            assert (
                actual.timing_source == "cast_task"
                and actual.analytic_time_ns == baseline.time_ns
            )
            assert actual.gm_traffic_bytes["GM->UB"] == 64 * DTYPE_BYTES[src]
            assert actual.gm_traffic_bytes["UB->GM"] == 64 * DTYPE_BYTES[dst]
            irregular = replace(
                baseline,
                phase_resources=(
                    {**baseline.phase_resources[0], "irregular_gm_access": True},
                ),
            )
            assert model.apply(profile, irregular) is irregular
        else:
            assert actual == baseline


def test_cast_uses_directional_bytes_and_the_actual_conversion_cost():
    sha = "c" * 64
    device = replace(FAKE_DEVICE, provenance="test sha256:" + sha)
    document, directional, old, widen_byte, model = _cast_calibration_curves(
        device, sha
    )
    _assert_directional_casts(device, old, model)
    with pytest.raises(ValueError, match="Cast timing curve"):
        PointwiseModel({**document, "cast_curves": [directional, directional]})
    with pytest.raises(ValueError, match="dtype pair"):
        PointwiseModel(
            {
                **document,
                "cast_curves": [{**widen_byte, "dtype_pairs": [["uint8", "float32"]]}],
            }
        )


def _cast_chain_records(size, src, dst):
    items = []
    for op, a, b, ns in (
        ("GM->UB", src, src, 20),
        ("Cast", src, "float16", 7),
        ("Cast", "float16", dst, 13),
        ("UB->GM", dst, dst, 10),
        ("GM->UB", "float16", "float16", 20),
        ("UB->GM", "float16", "float16", 10),
    ):
        items.append(
            cost_model.Record(cost_model.Primitive.tile(op, a, b, size, 32), ns, "test")
        )
    return items


def _cast_chain_estimator(size, blocks, src, dst, device):
    def tensor(dtype):
        return TensorType((size * blocks,), dtype)

    graph = MathGraph(
        {"x": tensor(src)},
        (
            Node("h", "Cast", ("x",), tensor("float16")),
            Node("y", "Cast", ("h",), tensor(dst)),
        ),
        ("y",),
    )
    records = _cast_chain_records(size, src, dst)
    records.extend(
        cost_model.Record(cost_model.Primitive("Sync", path=route), 1, "test")
        for route in ("MTE2->Vector", "Vector->MTE3", "MTE3->MTE2")
    )
    records.append(
        cost_model.Record(
            cost_model.Primitive("TaskStart", path="Vector", elements=blocks),
            15,
            "test",
        )
    )
    profile = cost_model.Profile(device, records)

    def estimates(calibration):
        ranking = cost_model.CostModel(
            profile, (size,), core_limits=(blocks,), pointwise_model=calibration
        )
        return {
            v.spill: v.cases[0]
            for v in ranking.evaluate(graph, (Case("renamed"),)).variants
            if v.buffers == 1
        }

    return estimates


@pytest.mark.parametrize(
    "src,dst",
    [
        ("int8", "float32"),
        ("uint8", "float32"),
        ("float32", "uint8"),
        ("float32", "int8"),
    ],
)
def test_fused_cast_graph_uses_one_envelope_and_both_vector_costs(src, dst):
    size, blocks = 64, 2
    sha = "d" * 64
    device = replace(FAKE_DEVICE, vector_cores=blocks, provenance="test sha256:" + sha)
    path = [src, "float16", dst]
    document = dict(
        schema=PointwiseModel.schema,
        unit="ns",
        soc=device.soc,
        platform_sha256=sha,
        alignment_bytes=32,
        curves=[
            dict(dtype="float16", inputs=1, blocks=2, points=[[64, 900], [192, 900]])
        ],
    )
    row = dict(dtype_paths=[path], blocks=blocks, points=[[64, 100], [192, 180]])
    model = PointwiseModel({**document, "cast_chain_curves": [row]})

    estimates = _cast_chain_estimator(size, blocks, src, dst, device)

    plain = estimates(PointwiseModel(document))
    extended = estimates(model)
    assert extended[False].timing_source == "cast_chain_task"
    assert extended[False].time_ns == extended[False].device_time_ns == 140 + 7 + 13
    assert extended[False].analytic_time_ns == plain[False].time_ns
    assert (
        extended[False].gm_traffic_bytes["GM->UB"] == size * blocks * DTYPE_BYTES[src]
    )
    assert (
        extended[False].gm_traffic_bytes["UB->GM"] == size * blocks * DTYPE_BYTES[dst]
    )
    assert extended[False].gm_traffic_bytes["total"] == size * blocks * (
        DTYPE_BYTES[src] + DTYPE_BYTES[dst]
    )
    assert extended[True] == plain[True] and extended[True].status == "estimated"
    wrong_path = PointwiseModel(
        {
            **document,
            "cast_chain_curves": [{**row, "dtype_paths": [[src, "bfloat16", dst]]}],
        }
    )
    assert estimates(wrong_path) == plain
    with pytest.raises(ValueError, match="duplicate Cast chain"):
        PointwiseModel({**document, "cast_chain_curves": [row, row]})


def _mixed_dtype_records():
    items = []
    for op, src, dst, ns in (
        ("GM->UB", "uint8", "uint8", 10),
        ("Cast", "uint8", "float16", 7),
        ("Cast", "float16", "float32", 13),
        ("UB->GM", "float32", "float32", 20),
    ):
        items.append(
            cost_model.Record(
                cost_model.Primitive.tile(op, src, dst, 64, 32), ns, "test"
            )
        )
    return items


def _multitile_cast_estimator(document, reuse, device):
    model = PointwiseModel(document)
    records = _mixed_dtype_records()
    records.extend(
        cost_model.Record(cost_model.Primitive("Sync", path=p), 5, "test")
        for p in ("MTE2->Vector", "Vector->MTE3", reuse)
    )
    records.append(
        cost_model.Record(
            cost_model.Primitive("TaskStart", path="Vector", elements=2), 19, "test"
        )
    )
    profile = cost_model.Profile(device, records)
    dims = ("N",)
    graph = MathGraph(
        {"x": TensorType(dims, "uint8")},
        (
            Node("h", "Cast", ("x",), TensorType(dims, "float16")),
            Node("y", "Cast", ("h",), TensorType(dims, "float32")),
        ),
        ("y",),
    )

    def estimate(n, calibration, slots=1):
        result = cost_model.CostModel(
            profile, (64,), core_limits=(2,), pointwise_model=calibration
        ).evaluate(graph, (Case("multi", dimensions={"N": n}),))
        return next(
            v.cases[0] for v in result.variants if v.buffers == slots and not v.spill
        )

    return model, estimate


def _check_measured_cast_tasks(surface, document, estimate, actual):
    task_planes = [
        dict(tiles_per_core=2, points=[[128, 320], [384, 500]]),
        dict(tiles_per_core=4, points=[[128, 600], [384, 850]]),
    ]
    task_row = {**surface, "stride_gcd_bytes": 64, "planes": task_planes}

    def task_model(row, period=128):
        return PointwiseModel(
            {
                **document,
                "cast_chain_task_grid": dict(stride_period_bytes=period, curves=[row]),
            }
        )

    measured = estimate(384, task_model(task_row))
    assert measured.timing_source == "cast_chain_stride_task"
    assert measured.time_ns == measured.device_time_ns == (320 + 600) / 2
    assert measured.analytic_time_ns == actual.analytic_time_ns
    # A 64-byte tile should use its own subgroup when it has a bracket.
    return task_planes, task_row, task_model


def _check_stride_weighted_cost(estimate, refined, mixed, document):
    result = estimate(384, refined([64, 128]))
    assert result.timing_source == "cast_chain_refined_task" and result.time_ns == 100
    local_planes = [
        dict(tiles_per_core=r, points=[[64, 100], [112, 900], [144, 900], [192, 100]])
        for r in (2, 4)
    ]
    local_grid = dict(
        stride_period_bytes=8,
        curves=[{**mixed, "stride_gcd_bytes": 8, "planes": local_planes}],
        refined_stride_periods_bytes=[16],
        weight_stride_by_span=True,
    )
    weighted = estimate(
        384, PointwiseModel({**document, "cast_chain_task_grid": local_grid})
    )
    assert weighted.timing_source == "cast_chain_weighted_task"
    assert weighted.time_ns == 900 + (144 - 112) / (192 - 64) * (100 - 900)
    with pytest.raises(ValueError, match="requires a refined stride grid"):
        PointwiseModel(
            {
                **document,
                "cast_chain_task_grid": {
                    **local_grid,
                    "refined_stride_periods_bytes": [],
                },
            }
        )


def _assert_sparse_stride_fallback(
    refined, mixed, planes, document, estimate, task_model
):
    path = ("uint8", "float16", "float32")
    layers = refined([64, 128]).refined_cast_tasks
    assert layers[1][1][64][path, 2][1][0][0] == (128, 384)
    assert 128 not in layers[1][1]  # A single anchor cannot bracket a query.
    sparse = {**mixed, "planes": planes}
    fallback = PointwiseModel(
        {
            **document,
            "cast_chain_task_grid": dict(
                stride_period_bytes=32,
                curves=[sparse],
                refined_stride_periods_bytes=[64],
            ),
        }
    )
    assert estimate(384, fallback) == estimate(384, task_model(sparse, period=32))
    with pytest.raises(ValueError, match="double successively"):
        refined([128])


def _assert_uncovered_task_ranges(
    estimate, task_model, surface, actual, task_row, task_planes
):
    assert estimate(384, task_model({**surface, "stride_gcd_bytes": 32})) == actual
    assert (
        estimate(
            384,
            task_model(
                {
                    **task_row,
                    "planes": [
                        {**v, "tiles_per_core": v["tiles_per_core"] + 2}
                        for v in task_planes
                    ],
                }
            ),
        )
        == actual
    )


def _assert_multitile_limits(
    task_model, task_row, estimate, model, surface, document, planes
):
    with pytest.raises(ValueError, match="another stride class"):
        task_model({**task_row, "stride_gcd_bytes": 32})
    with pytest.raises(ValueError, match="power of two"):
        task_model(task_row, 96)
    assert estimate(256, model).time_ns == 150 + 2 * 20
    for n, slots in ((128, 1), (320, 1), (640, 1), (384, 2)):
        # One tile, uneven groups, out-of-grid repetitions or double buffering.
        assert estimate(n, model, slots) == estimate(n, None, slots)
    outside = {
        **surface,
        "planes": [
            dict(tiles_per_core=i, points=[[192, 100], [256, 130]]) for i in (2, 4)
        ],
    }
    assert estimate(
        384, PointwiseModel({**document, "cast_chain_multitile": [outside]})
    ) == estimate(384, None)
    for invalid in ([planes[0], planes[0]], [planes[0], outside["planes"][1]]):
        with pytest.raises(ValueError, match="multi-tile Cast"):
            PointwiseModel(
                {**document, "cast_chain_multitile": [{**surface, "planes": invalid}]}
            )


@pytest.mark.parametrize("reuse", ["slot_reuse", "MTE3->MTE2"])
def test_multitile_cast_interpolates_wave_and_repetitions(reuse):
    device = replace(FAKE_DEVICE, vector_cores=2, provenance="test sha256:" + "e" * 64)
    planes = [
        dict(tiles_per_core=2, points=[[64, 100], [192, 200]]),
        dict(tiles_per_core=4, points=[[64, 220], [192, 420]]),
    ]
    surface = dict(
        blocks=2, dtype_paths=[["uint8", "float16", "float32"]], planes=planes
    )
    document = dict(
        schema=PointwiseModel.schema,
        unit="ns",
        soc=device.soc,
        platform_sha256="e" * 64,
        alignment_bytes=32,
        curves=[
            dict(dtype="float32", inputs=1, blocks=2, points=[[64, 80], [192, 80]])
        ],
        cast_chain_multitile=[surface],
    )
    model, estimate = _multitile_cast_estimator(document, reuse, device)
    actual = estimate(384, model)
    assert actual.timing_source == "cast_chain_multitile_task"
    assert actual.time_ns == actual.device_time_ns == 235 + 3 * (7 + 13)
    assert actual.analytic_time_ns == estimate(384, None).time_ns
    assert actual.gm_traffic_bytes["total"] == 384 * 5
    # The measured full-task time already includes both Casts and all three tiles.
    task_planes, task_row, task_model = _check_measured_cast_tasks(
        surface, document, estimate, actual
    )
    planes_by_stride = [
        dict(tiles_per_core=r, points=[[64, 900], [128, 100], [256, 900], [384, 300]])
        for r in (2, 4)
    ]
    mixed = {**surface, "stride_gcd_bytes": 32, "planes": planes_by_stride}

    def refined(periods):
        return PointwiseModel(
            {
                **document,
                "cast_chain_task_grid": dict(
                    stride_period_bytes=32,
                    curves=[mixed],
                    refined_stride_periods_bytes=periods,
                ),
            }
        )

    _check_stride_weighted_cost(estimate, refined, mixed, document)
    _assert_sparse_stride_fallback(
        refined, mixed, planes, document, estimate, task_model
    )
    _assert_uncovered_task_ranges(
        estimate, task_model, surface, actual, task_row, task_planes
    )
    _assert_multitile_limits(
        task_model, task_row, estimate, model, surface, document, planes
    )
