# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

import json
from dataclasses import asdict, replace
from unittest import TestCase

import cost_model
from cost_model.bench import exp_workload
from cost_model.cli import read_plan_case
from cost_model.graph import specialize
from cost_model.lowering import lower
from cost_model.plan import GraphPlan, OperatorPlan
from examples.fake_exp import FAKE_DEVICE


def exp_plan(n, *, tile=64, slots=1, core_limit=1, dtype="float16", **options):
    tensor = cost_model.TensorType((n,), dtype)
    graph = cost_model.MathGraph(
        {"x": tensor}, (cost_model.Node("y", "Exp", ("x",), tensor),), ("y",)
    )
    return GraphPlan(
        "n", graph, cost_model.Case("n"), tile, slots, core_limit, **options
    )


def _calibration_records():
    items = []
    for n in (8, 16, 32, 64):
        for dtype in ("float16", "float32"):
            for op, ns in (
                ("GM->UB", 5),
                ("Exp", 10),
                ("UB->GM", 7),
                ("Adds", 1),
                ("Muls", 2),
            ):
                items.append(
                    cost_model.Record(
                        cost_model.Primitive.tile(op, dtype, dtype, n, 32),
                        ns,
                        "calibrated fixture",
                    )
                )
    return items


class ExpPlanTests(TestCase):
    def setUp(self):
        self.device = replace(FAKE_DEVICE, vector_cores=8)
        costs = _calibration_records()
        costs.extend(
            cost_model.Record(
                cost_model.Primitive("Sync", path=path), 1, "calibrated fixture"
            )
            for path in ("MTE2->Vector", "Vector->MTE3", "MTE3->MTE2")
        )
        self.model = cost_model.CostModel(cost_model.Profile(self.device, costs))

    def estimate(self, case):
        restored = read_plan_case(json.loads(json.dumps(asdict(case))))
        result = self.model.evaluate_plans((OperatorPlan("fixture", (restored,)),))
        return result.variants[0].cases[0]

    def test_rollback_stays_in_bounds_and_prices_overlap(self):
        plan = exp_plan(99, tail_policy="rollback")
        result = self.estimate(plan)
        self.assertEqual(result.status, "estimated")
        self.assertEqual(
            (
                result.tail_start_element,
                result.tail_rollback_elements,
                result.tail_recomputed_elements,
            ),
            (83, 16, 13),
        )
        for op in ("GM->UB", "Exp", "UB->GM"):
            self.assertEqual(
                {
                    u.primitive.elements: u.count
                    for u in result.costs
                    if u.primitive.op == op
                },
                {64: 1, 32: 1, 16: 1},
            )
        self.assertEqual(
            result.gm_traffic_bytes, {"GM->UB": 224, "UB->GM": 224, "total": 448}
        )
        self.assertEqual(
            self.estimate(replace(plan, tail_policy="aligned")).status, "rejected"
        )

    def test_rollback_block_owned_by_last_core(self):
        plan = exp_plan(129, core_limit=8, slots=2, tail_policy="rollback")
        result = self.estimate(plan)
        self.assertEqual(result.used_cores, 2)
        self.assertEqual(result.tail_start_element, 113)
        self.assertEqual(result.tail_recomputed_elements, 15)
        self.assertEqual(result.sync_work_ns, 6)
        self.assertEqual(
            self.estimate(exp_plan(15, tail_policy="rollback")).status, "rejected"
        )

    def test_minimum_partition_keeps_tail_and_changes_core_count(self):
        plan = exp_plan(321, core_limit=8, tail_policy="rollback")
        base = self.estimate(plan)
        tuned = self.estimate(replace(plan, min_elements_per_core=128))
        self.assertEqual((base.used_cores, tuned.used_cores), (5, 2))
        self.assertEqual(tuned.tail_start_element, 305)
        self.assertEqual(base.breakdown_ns["compute"], tuned.breakdown_ns["compute"])
        self.assertGreater(tuned.time_ns, base.time_ns)

    def test_overlap_range_tracks_isolated_pipe_costs(self):
        single = self.estimate(exp_plan(128))
        double = self.estimate(exp_plan(128, slots=2))
        self.assertEqual(single.overlap_range_ns, (22, 49))
        self.assertEqual(single.time_ns, 49)
        self.assertEqual(double.overlap_range_ns, (22, 48))
        self.assertLess(double.time_ns, double.overlap_range_ns[1])
        self.assertEqual(double.dominant_pipes, ("Vector",))

    def test_scratch_uses_one_buffer_and_preserves_fp32_operations(self):
        graph, case = exp_workload(
            "n", [64], "float32", {"base": 2, "scale": 2, "shift": 3}
        )
        ref = GraphPlan("n", graph, case, 64, fp32_scratch_buffers=2)
        tuned = replace(ref, fp32_scratch_buffers=1)
        original = self.estimate(ref)
        reuse = self.estimate(tuned)
        self.assertEqual((original.peak_ub_bytes, reuse.peak_ub_bytes), (1024, 768))
        self.assertEqual(original.breakdown_ns, reuse.breakdown_ns)
        self.assertEqual(original.time_ns, reuse.time_ns)
        lowered = lower(graph, specialize(graph, case), self.device, 64, False, 1)
        self.assertEqual(
            [
                action.ub_destination
                for action in lowered.actions
                if action.key.op in {"Adds", "Muls", "Exp"}
            ],
            ["scratch0", "scratch0", "scratch0", "output"],
        )

    def test_fixed_half_and_bf16_allocations_match_reserved_kernel_inventory(self):
        for dtype in ("float16", "bfloat16"):
            graph, case = exp_workload(
                "n", [64], dtype, {"base": 2, "scale": 2, "shift": 3}
            )
            specialized = specialize(graph, case)
            live = lower(graph, specialized, self.device, 64, False)
            fixed = lower(graph, specialized, self.device, 64, False, 2, "exp_fixed")
            self.assertEqual(live.ub_bytes, 10 * 64)
            self.assertEqual(fixed.ub_bytes, 12 * 64)
            self.assertEqual(
                [a.key for a in live.actions], [a.key for a in fixed.actions]
            )
            model = cost_model.CostModel(
                cost_model.Profile(
                    replace(self.device, ub_bytes=1400),
                    self.model.profile.records.values(),
                )
            )
            plan = GraphPlan(
                "n",
                graph,
                case,
                64,
                slots=2,
                fp32_scratch_buffers=2,
                buffer_policy="exp_fixed",
            )
            result = (
                model.evaluate_plans((OperatorPlan("fixed", (plan,)),))
                .variants[0]
                .cases[0]
            )
            self.assertEqual(result.status, "rejected")
            self.assertEqual(result.peak_ub_bytes, 1536)

    def test_fixed_buffers_reserve_full_tile_for_short_tensor(self):
        graph, case = exp_workload("n", [16], "float16", {})
        plan = GraphPlan(
            "n",
            graph,
            case,
            64,
            slots=2,
            fp32_scratch_buffers=2,
            buffer_policy="exp_fixed",
        )
        result = self.estimate(plan)
        self.assertEqual(result.peak_ub_bytes, 24 * 64)

    def test_fixed_storage_does_not_forbid_native_half_math_proposals(self):
        plan = exp_plan(
            128, tile=64, slots=2, fp32_scratch_buffers=2, buffer_policy="exp_fixed"
        )
        result = self.estimate(plan)
        self.assertEqual(result.status, "estimated")
        self.assertEqual(result.peak_ub_bytes, 24 * 64)

    def test_legacy_fixed_fp32_scratch_reserves_full_tile(self):
        graph, case = exp_workload("n", [16], "float32", {})
        result = self.estimate(GraphPlan("n", graph, case, 64, fp32_scratch_buffers=1))
        self.assertEqual(result.peak_ub_bytes, 12 * 64)
