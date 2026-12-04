# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

import json
import subprocess
import sys
from dataclasses import asdict, replace

import pytest

import cost_model
from cost_model.cli import parse_handoff
from cost_model.profile import ResourceRate
from cost_model.selection import measurement_queue
from examples.cube_plan import cube_plans
from examples.fake_exp import FAKE_DEVICE

DEVICE = replace(
    FAKE_DEVICE,
    vector_cores=8,
    cube_cores=4,
    local_memory_bytes=dict.fromkeys(("L1", "L0A", "L0B", "L0C"), 64 * 1024),
)
LOAD = cost_model.Primitive.tile("GM->UB", "float16", "float16", 64, 32)
READ = cost_model.Step("read", LOAD, writes=(cost_model.Slice("x", 0, 64),))
GROUP = cost_model.WorkGroup((cost_model.Buffer("x", "float16", 64),), (READ,))


def plan(name, *phases):
    return cost_model.OperatorPlan(name, (cost_model.CasePlan("case", phases),))


def evaluate(plans, records=(), rates=()):
    model = cost_model.CostModel(
        cost_model.Profile(DEVICE, records, resource_rates=rates)
    )
    return model.evaluate_plans(plans)


def test_task_start_counts_launches_across_phases_and_preserves_missing_signature():
    phase = cost_model.Phase((GROUP,), launch_blocks=4)
    plans = (
        plan("fused", phase, cost_model.Phase((GROUP,))),
        plan("separate", phase, replace(phase, launch_blocks=1)),
        plan("missing", replace(phase, launch_blocks=2)),
    )
    records = [
        cost_model.Record(LOAD, 10, "test"),
        cost_model.Record(
            cost_model.Primitive("TaskStart", path="Vector", elements=4), 20, "test"
        ),
        cost_model.Record(
            cost_model.Primitive("TaskStart", path="Vector", elements=1), 7, "test"
        ),
    ]
    cases = {v.name: v.cases[0] for v in evaluate(plans, records).variants}
    assert (
        cases["fused"].execution_ns,
        cases["fused"].startup_ns,
        cases["fused"].time_ns,
    ) == (20, 20, 40)
    assert cases["separate"].time_ns == 47
    assert cases["missing"].execution_ns == 10 and cases["missing"].time_ns is None
    assert cases["missing"].coverage["missing"] == 1
    ambiguous = plan(
        "unspecified", cost_model.Phase((GROUP,)), cost_model.Phase((GROUP,))
    )
    assert evaluate([ambiguous], records).variants[0].cases[0].status == "incomplete"


def test_whole_task_measurements_already_include_launch_overhead():
    opaque = cost_model.Primitive(
        "Ascend:LibraryKernel", "uint8", "uint8", "Vector/kernel", 32, 1
    )
    group = cost_model.WorkGroup((), (cost_model.Step("call", opaque),))
    records = [
        cost_model.Record(opaque, 37, "msprof device kernel duration median"),
        cost_model.Record(
            cost_model.Primitive("TaskStart", path="Vector", elements=1), 11, "test"
        ),
    ]
    for phase in (
        cost_model.Phase((group,)),
        cost_model.Phase((group,), launch_blocks=1, includes_task_start=True),
    ):
        case = evaluate([plan("captured", phase, phase)], records).variants[0].cases[0]
        assert case.time_ns == 74 and case.startup_ns is None
    # Comparing whole msprof tasks with an analytical alternative requires the
    # same time boundary even when the supplied profile lacks any startup data.
    plans = (
        plan("measured", cost_model.Phase((group,))),
        plan("analytic", cost_model.Phase((GROUP,))),
    )
    result = evaluate(plans, [records[0], cost_model.Record(LOAD, 2, "test")])
    analytic = next(v.cases[0] for v in result.variants if v.name == "analytic")
    assert analytic.time_ns is None and analytic.timing_scope == "task_duration"


@pytest.mark.parametrize("operation", ["Abs", "Sqrt"])
def test_graph_search_reorders_core_counts_from_startup_calibration(operation):
    tensor = cost_model.TensorType((128,), "float16")
    graph = cost_model.MathGraph(
        {"x": tensor}, (cost_model.Node("y", operation, ("x",), tensor),), ("y",)
    )
    records = [
        cost_model.Record(
            cost_model.Primitive.tile(op, "float16", "float16", 64, 32), 4, "test"
        )
        for op in ("GM->UB", operation, "UB->GM")
    ]
    records.extend(
        cost_model.Record(cost_model.Primitive("Sync", path=path), 1, "test")
        for path in ("MTE2->Vector", "Vector->MTE3", "slot_reuse")
    )

    def winner():
        model = cost_model.CostModel(
            cost_model.Profile(DEVICE, records), (64,), core_limits=(1, 2)
        )
        result = model.evaluate(graph, (cost_model.Case("held-out"),))
        assert len(measurement_queue(result, 2)) == 2
        return result.variants[0].core_limit

    assert winner() == 2
    records.extend(
        cost_model.Record(
            cost_model.Primitive("TaskStart", path="Vector", elements=cores), ns, "test"
        )
        for cores, ns in ((1, 2), (2, 50))
    )
    assert winner() == 1


def test_independent_issues_overlap_but_dependent_consumers_wait_for_retirement():
    fast = replace(LOAD, elements=16)
    other = cost_model.Step("other", fast, writes=(cost_model.Slice("x", 64, 16),))
    store = cost_model.Primitive.tile("UB->GM", "float16", "float16", 80, 32)
    consume = cost_model.Step("consume", store, reads=(cost_model.Slice("x", 0, 80),))
    group = cost_model.WorkGroup(
        (cost_model.Buffer("x", "float16", 80),), (READ, other, consume)
    )
    records = [
        cost_model.Record(LOAD, 10, "test", issue_interval_ns=2.5),
        cost_model.Record(fast, 1, "test"),
        cost_model.Record(store, 2, "test"),
        cost_model.Record(cost_model.Primitive("Sync", path="MTE2->MTE3"), 1, "test"),
    ]
    independent = plan("overlap", cost_model.Phase((group,)))
    dependent = plan(
        "dependent",
        cost_model.Phase(
            (replace(group, steps=(READ, replace(other, after=("read",)), consume)),)
        ),
    )
    results = evaluate((independent, dependent), records).variants
    assert [(v.name, v.score_ns) for v in results] == [
        ("overlap", 13),
        ("dependent", 14),
    ]
    assert results[0].cases[0].pipe_busy_ns["MTE2"] == 3.5


def test_dma_descriptor_gap_layout_and_local_holes_are_part_of_the_contract():
    desc = replace(
        LOAD, dma_blocks=2, gm_gap_bytes=32, gm_offset_mod_bytes=2, local_gap_bytes=32
    )
    read = replace(
        READ,
        primitive=desc,
        gm_offset_bytes=2,
        writes=(cost_model.Slice("x", 0, 32), cost_model.Slice("x", 48, 32)),
    )
    group = cost_model.WorkGroup((cost_model.Buffer("x", "float16", 80),), (read,))
    records = [cost_model.Record(LOAD, 7, "test"), cost_model.Record(desc, 15, "test")]

    def run(step):
        return (
            evaluate(
                [plan("dma", cost_model.Phase((replace(group, steps=(step,)),)))],
                records,
            )
            .variants[0]
            .cases[0]
        )

    assert run(read).time_ns == 15
    assert run(read).gm_traffic_bytes["total"] == 128
    assert (
        run(replace(read, primitive=replace(desc, gm_gap_bytes=64))).status
        == "incomplete"
    )
    assert run(replace(read, gm_offset_bytes=0)).status == "rejected"
    assert (
        run(
            replace(
                read,
                writes=(cost_model.Slice("x", 0, 32), cost_model.Slice("x", 32, 32)),
            )
        ).status
        == "rejected"
    )
    hole = cost_model.Step(
        "store-hole",
        replace(LOAD, op="UB->GM", path="UB->GM", elements=16),
        reads=(cost_model.Slice("x", 32, 16),),
    )
    invalid = plan("unwritten", cost_model.Phase((replace(group, steps=(read, hole)),)))
    assert (
        "uninitialized" in evaluate([invalid], records).variants[0].cases[0].reasons[0]
    )


@pytest.mark.parametrize(("interval", "expected"), [(20, 39990), (2, 10002)])
def test_issue_interval_across_repeated_double_buffered_tiles(interval, expected):
    repeated = plan(
        "stream", cost_model.Phase((replace(GROUP, tiles_per_core=2000, slots=2),))
    )
    case = (
        evaluate(
            [repeated],
            [cost_model.Record(LOAD, 10, "test", issue_interval_ns=interval)],
        )
        .variants[0]
        .cases[0]
    )
    assert case.time_ns == expected
    assert case.pipe_busy_ns["MTE2"] <= case.time_ns


def test_tail_runs_and_shared_gm_use_all_groups_and_only_their_phase():
    tail = replace(
        READ,
        primitive=replace(LOAD, elements=16),
        writes=(cost_model.Slice("x", 0, 16),),
    )
    skew = cost_model.Phase(
        (replace(GROUP, tiles_per_core=3, tail_steps=(tail,)), GROUP)
    )
    balanced = cost_model.Phase(
        (
            replace(GROUP, tiles_per_core=2, tail_steps=(tail,)),
            replace(GROUP, tiles_per_core=2),
        )
    )
    records = [
        cost_model.Record(LOAD, 10, "test"),
        cost_model.Record(tail.primitive, 2, "test"),
    ]
    plans = (
        plan("skew", skew, cost_model.Phase((GROUP,))),
        plan("balanced", balanced, cost_model.Phase((GROUP,))),
    )
    doc = {
        "schema": "device-execution-plan-v1",
        "case_ids": ["case"],
        "variants": [asdict(p) for p in plans],
    }
    plans = parse_handoff(json.loads(json.dumps(doc)))
    candidates = evaluate(plans, records).variants
    assert [v.score_ns for v in candidates] == [32, 42]
    assert (
        candidates[0].cases[0].gm_traffic_bytes
        == candidates[1].cases[0].gm_traffic_bytes
    )
    rates = [
        ResourceRate("Vector", 2, "gm_read", 8, "test"),
        ResourceRate("Vector", 2, "gm_bytes_ceiling", 16, "test"),
    ]
    for v in evaluate(plans, records, rates).variants:
        first, second = v.cases[0].phase_resources
        assert first["gm_read_bytes"] == 544 and first["gm_bandwidth_ns"] == 68
        assert first["physical_lower_bound_ns"] == 34
        assert second["gm_bandwidth_ns"] is None
        assert v.score_ns == 78


def test_cube_compute_ceiling_reports_impossible_prediction_and_mixed_gm_uses_aggregate_rate():
    plans = cube_plans()
    uses = evaluate(plans).variants[0].cases[0].costs
    records = [cost_model.Record(u.primitive, 1, "test") for u in uses]
    rates = [
        ResourceRate("Cube", 1, "cube_macs_ceiling", 1, "test"),
        ResourceRate("Cube", 1, "gm_mixed", 128, "test"),
    ]
    case = evaluate(plans[:1], records, rates).variants[0].cases[0]
    assert case.physical_lower_bound_ns == 4 * 2 * 16 * 32 * 48
    assert (
        case.phase_resources[0]["gm_bandwidth_ns"]
        == case.gm_traffic_bytes["total"] / 128
    )
    assert case.time_ns < case.physical_lower_bound_ns
    assert any("below physical lower bound" in r for r in case.reasons)


def test_budget_selects_leader_and_an_unpriced_feasible_contender():
    slow = replace(GROUP, tiles_per_core=2)
    unpriced = replace(
        GROUP, steps=(replace(READ, primitive=replace(LOAD, dma_blocks=2)),)
    )
    plans = (
        plan("fast", cost_model.Phase((GROUP,))),
        plan("slow", cost_model.Phase((slow,))),
        plan("new-dma", cost_model.Phase((unpriced,))),
        plan("invalid", cost_model.Phase((replace(GROUP, cores=99),))),
    )
    result = evaluate(plans, [cost_model.Record(LOAD, 10, "test")])
    batch = measurement_queue(result, 2)
    assert [row["candidate"] for row in batch] == ["fast", "new-dma"]
    assert measurement_queue(result, 1, ["fast"]) == batch[1:]
    assert measurement_queue(result, 0) == []
    assert len(measurement_queue(result, 20)) == 3
    with pytest.raises(ValueError):
        measurement_queue(result, -1)


def _write_calibration_plan(tmp_path, soc):
    (tmp_path / f"{soc}.ini").write_text(
        "[version]\nSoC_version=AscendTest\n[AICoreSpec]\nubblock_size=32\nub_size=2048\n"
        "[SoCInfo]\nvector_core_cnt=8\ncube_core_cnt=4\n"
    )
    desc = replace(LOAD, dma_blocks=2, gm_gap_bytes=32)
    variant = plan(
        "copy",
        cost_model.Phase(
            (replace(GROUP, steps=(replace(READ, primitive=desc),)),), launch_blocks=1
        ),
    )
    handoff = tmp_path / "plan.json"
    handoff.write_text(
        json.dumps(
            {
                "schema": "device-execution-plan-v1",
                "case_ids": ["case"],
                "variants": [asdict(variant)],
            }
        )
    )
    return desc, handoff


def _write_transfer_calibration(tmp_path, soc, desc):
    calibration = tmp_path / "calibration.json"
    calibration.write_text(
        json.dumps(
            {
                "soc": soc,
                "unit": "ns",
                "records": [
                    {
                        **asdict(desc),
                        "ns": 10,
                        "issue_interval_ns": 3,
                        "source": "test",
                    },
                    {
                        "op": "TaskStart",
                        "path": "Vector",
                        "elements": 1,
                        "ns": 7,
                        "source": "test",
                    },
                ],
                "resource_rates": [
                    asdict(ResourceRate("Vector", 1, "gm_read", 8, "test"))
                ],
            }
        )
    )
    return calibration


def test_cli_calibration_round_trip_without_simulator(tmp_path):
    soc = "AscendTest"
    desc, handoff = _write_calibration_plan(tmp_path, soc)
    calibration = _write_transfer_calibration(tmp_path, soc, desc)

    def cli(module, *args):
        return json.loads(
            subprocess.check_output([sys.executable, "-m", module, *map(str, args)])
        )

    init = cli(
        "cost_model.initialize",
        "--soc",
        soc,
        "--platform-config",
        tmp_path,
        "--plan",
        handoff,
        "--cache",
        tmp_path / "cache",
        "--calibration",
        calibration,
    )
    report = cli(
        "cost_model.cli",
        "--plan",
        handoff,
        "--profile",
        init["profile"],
        "--measurement-budget",
        1,
    )
    assert init["covered"] == init["total"] == 2
    assert report["variants"][0]["score_ns"] == 23
    assert report["measurement_queue"][0]["candidate"] == "copy"
