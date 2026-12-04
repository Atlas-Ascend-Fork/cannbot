# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

import json
from dataclasses import asdict, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

import cost_model
from cost_model.bench import evaluate_cases, exp_workload, transpose_plans
from cost_model.cli import read_handoff
from cost_model.evaluate import schedule_device, schedule_runs
from cost_model.plan import lower_group
from examples.fake_exp import FAKE_DEVICE, fake_overheads


def point(op, elements, dtype="float16", out=None):
    return cost_model.Primitive.tile(op, dtype, out or dtype, elements, 32)


def operator_step(pipe="Vector", signature="k=4;merge=v1"):
    key = cost_model.Primitive(
        "Custom:TopKMerge", "float16", "int32", f"{pipe}/{signature}", 32, 64
    )
    return cost_model.Step(
        "merge",
        key,
        (cost_model.Slice("input", 0, 64),),
        (cost_model.Slice("out", 0, 16),),
        pipe=pipe,
    )


def group(steps, **options):
    return cost_model.WorkGroup(
        (
            cost_model.Buffer("input", "float16", 64),
            cost_model.Buffer("out", "int32", 16),
        ),
        tuple(steps),
        **options,
    )


READ = cost_model.Step(
    "read", point("GM->UB", 64), writes=(cost_model.Slice("input", 0, 64),)
)
WRITE = cost_model.Step(
    "write", point("UB->GM", 16, "int32"), reads=(cost_model.Slice("out", 0, 16),)
)
MERGE = operator_step()


def plan_case(name, work, **kwargs):
    return cost_model.CasePlan(name, (cost_model.Phase((work,), **kwargs),))


class PlanTests(TestCase):
    def setUp(self):
        records = (
            *fake_overheads(),
            cost_model.Record(READ.primitive, 5, "test"),
            cost_model.Record(WRITE.primitive, 7, "test"),
            cost_model.Record(MERGE.primitive, 10, "test"),
        )
        self.device = replace(FAKE_DEVICE, vector_cores=2, cube_cores=1)
        self.model = cost_model.CostModel(cost_model.Profile(self.device, records))

    def test_parallel_groups_and_sequential_phases(self):
        work = group((READ, MERGE, WRITE), tiles_per_core=3, slots=2)
        phase = cost_model.Phase((work, replace(work, tiles_per_core=2)))
        case = cost_model.CasePlan(
            "a", (phase, cost_model.Phase((replace(work, tiles_per_core=1),)))
        )
        result = self.model.evaluate_plans((cost_model.OperatorPlan("merge", (case,)),))
        estimate = result.variants[0].cases[0]
        self.assertEqual(estimate.status, "estimated")
        self.assertEqual(estimate.time_ns, 87)
        self.assertEqual(estimate.used_cores, 2)
        self.assertEqual(estimate.peak_ub_bytes, 384)
        self.assertEqual(estimate.breakdown_ns["compute"], 60)
        self.assertEqual(estimate.coverage["missing"], 0)

    def test_large_repeated_tile_uses_same_schedule_as_explicit_tiles(self):
        tile = lower_group(group((READ, MERGE, WRITE)), self.device, "Vector")
        keys = {a.key for a in tile.actions} | {
            cost_model.Primitive("Sync", path="slot_reuse")
        }
        costs = {key: self.model.profile.lookup(key) for key in keys}
        for slots in (1, 2):
            self.assertEqual(
                schedule_runs(((tile, 100),), slots, costs),
                schedule_device([tile] * 100, slots, costs),
            )
        millions = schedule_runs(((tile, 2_000_000),), 2, costs)
        self.assertEqual(millions.busy_ns["Vector"], 26_000_000)

    def test_uncalibrated_signature_and_unsupported_plan(self):
        case = plan_case(
            "one", group((READ, operator_step(signature="k=8;merge=v1"), WRITE))
        )
        other = cost_model.CasePlan("two", (), unsupported_reason="missing algorithm")
        result = self.model.evaluate_plans(
            (cost_model.OperatorPlan("a", (case, other)),)
        )
        self.assertEqual(result.status, "ranking uncertain")
        self.assertIsNone(result.variants[0].score_ns)
        estimates = result.variants[0].cases
        self.assertEqual([e.status for e in estimates], ["incomplete", "unsupported"])
        self.assertIn("no exact calibration", " ".join(estimates[0].reasons))

    def test_rejects_ub_hazards_alignment_and_limits(self):
        misaligned = replace(READ, gm_offset_bytes=2)
        cases = (
            plan_case("uninitialized", group((MERGE, WRITE))),
            plan_case("misaligned", group((misaligned, MERGE, WRITE))),
            plan_case("cores", group((READ, MERGE, WRITE), cores=3)),
            plan_case(
                "UB",
                replace(
                    group((READ, MERGE, WRITE), slots=2),
                    allocations=(
                        cost_model.Buffer("input", "float16", 1200),
                        cost_model.Buffer("out", "int32", 16),
                    ),
                ),
            ),
        )
        estimates = (
            self.model.evaluate_plans((cost_model.OperatorPlan("invalid", cases),))
            .variants[0]
            .cases
        )
        for estimate, message in zip(
            estimates, ("uninitialized", "DMA", "core count", "UB peak"), strict=True
        ):
            self.assertEqual(estimate.status, "rejected")
            self.assertIn(message, estimate.reasons[0])

    def test_cli_plan_validates_cases_and_stays_offline(self):
        case = plan_case("1", group((READ, MERGE, WRITE)))
        plan = cost_model.OperatorPlan("json", (case,))
        with TemporaryDirectory() as d:
            path = Path(d) / "plan.json"
            path.write_text(
                json.dumps(
                    {
                        "schema": "device-execution-plan-v1",
                        "case_ids": ["1"],
                        "variants": [asdict(plan)],
                    }
                )
            )
            with (
                mock.patch(
                    "subprocess.Popen",
                    side_effect=AssertionError("called a subprocess"),
                ),
                mock.patch.dict("sys.modules", {"mskpp": None}),
            ):
                result = self.model.evaluate_plans(read_handoff(path, ["1"]))
            self.assertEqual(result.variants[0].score_ns, 28)
            with self.assertRaisesRegex(ValueError, "benchmark manifest"):
                read_handoff(path, ["1", "2"])

    def test_exp_golden_graph_preserves_math_order(self):
        graph, _ = exp_workload(
            "exp-7", [1024], "float16", {"base": 2, "scale": 1.5, "shift": 2}
        )
        self.assertEqual(
            [n.op for n in graph.nodes], ["Cast", "Muls", "Adds", "Muls", "Exp", "Cast"]
        )
        self.assertEqual(graph.nodes[-1].result.dtype, "float16")

    def test_transpose_branches_and_all_case_ids(self):
        records = [
            cost_model.Record(point(op, n), 4, "test")
            for op in ("GM->UB", "UB->GM")
            for n in (16, 32)
        ]
        records.append(cost_model.Record(point("Transpose16", 256), 10, "test"))
        model = cost_model.CostModel(
            cost_model.Profile(self.device, (*records, *fake_overheads()))
        )
        cases = [
            ("swap", [32, 32], "float16", {"perm": [1, 0]}),
            ("batch", [2, 4, 32], "float16", {"perm": [1, 0, 2]}),
            ("tail", [31, 31], "float16", {"perm": [1, 0]}),
        ]
        result = model.evaluate_plans(transpose_plans(cases, self.device))
        estimates = result.variants[0].cases
        self.assertEqual([e.name for e in estimates], ["swap", "batch", "tail"])
        self.assertEqual(
            [e.status for e in estimates], ["estimated", "estimated", "unsupported"]
        )
        self.assertEqual(estimates[0].breakdown_ns["compute"], 40)
        self.assertEqual(estimates[1].breakdown_ns["compute"], 0)
        gap = evaluate_cases(
            model, [("RmsNorm", "r1", [[1, 64], [64]], ["float16"] * 2, {})]
        )
        self.assertEqual(gap.variants[0].cases[0].status, "unsupported")
