# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

from dataclasses import asdict, replace
from unittest import TestCase, mock

from cost_model import (
    Buffer,
    CasePlan,
    CostModel,
    Device,
    OperatorPlan,
    Phase,
    Primitive,
    Profile,
    Record,
    Slice,
    Step,
    WorkGroup,
)
from cost_model.cli import parse_handoff
from examples.bench_reduction_sort import workload_plans
from examples.cube_plan import cube_plans


DEVICE = Device(
    "Ascend910B4",
    192 * 1024,
    32,
    32,
    40,
    "test fixture",
    "Ascend910B",
    20,
    {"L1": 512 * 1024, "L0A": 64 * 1024, "L0B": 64 * 1024, "L0C": 128 * 1024},
)


def _calibrated_steps(load, reduce, convert, store, sync_keys):
    items = []
    for key, ns in zip(
        (load, reduce, convert, store, *sync_keys), (5, 10, 3, 9, 1, 1), strict=True
    ):
        items.append(Record(key, ns, "test calibration"))
    return items


class ExtensiblePlanTests(TestCase):
    def test_verified_vector_adapters_validate_operand_extents_and_types(self):
        b = Primitive("VBRCB", "uint32", "uint32", "UB->UB/8x8", 32, 64)
        s = Primitive("VBITSORT", "float16", "uint32", "UB->UB/pair32-v1", 32, 32)
        d = Primitive("VCONVDEQ", "int32", "float16", "UB->UB/scalar-deq", 32, 256)
        self.assertEqual(b.vector_operands, ((("uint32", 8),), ("uint32", 64)))
        self.assertEqual(
            s.vector_operands, ((("float16", 32), ("uint32", 32)), ("uint32", 64))
        )
        self.assertEqual(d.vector_operands, ((("int32", 256),), ("float16", 256)))
        source = Primitive(
            "GM->L1", "float16", "float16", "GM->L1/ND->NZ/16x32", 32, 512
        )
        nz = replace(source, path="GM->L1/NZ/16x32")
        self.assertTrue(source.nd_to_nz)
        model = Profile(DEVICE, (Record(nz, 10, "test"),))
        self.assertEqual(model.lookup(source).kind, "missing")
        with self.assertRaisesRegex(ValueError, "unsupported primitive"):
            replace(s, elements=64)
        gather = Primitive(
            "VGATHER", "uint16", "uint16", "UB->UB/offset-table/256x32", 32, 256
        )
        self.assertEqual(
            gather.vector_operands, ((("uint16", 256), ("uint32", 32)), ("uint16", 32))
        )
        scheduler_key = Primitive("Rendezvous", path="aiv/mte3-to-mte2-v1", elements=20)
        hardware = Primitive("SyncAll", path="aiv/sync-all-mode0", elements=20)
        model = Profile(DEVICE, (Record(scheduler_key, 21.6, "test scheduler"),))
        self.assertEqual(model.lookup(hardware).kind, "missing")
        payload = Primitive("TensorLoadOut", "float16", "float16", "UB->GM", 32, 7)
        self.assertEqual(model.lookup(payload).kind, "missing")
        self.assertEqual(
            model.lookup(replace(scheduler_key, elements=18)).kind, "missing"
        )

    def test_normalization_plans_use_block_broadcast_and_preserve_cases(self):
        rows = (
            ("Softmax", "aligned", [[16, 128]], ["float16"], {"dim": -1}),
            ("Softmax", "strided", [[8, 73, 11]], ["float32"], {"dim": 1}),
        )
        plans = workload_plans("softmax", rows, DEVICE)
        estimates = CostModel(Profile(DEVICE, ())).evaluate_plans(plans).variants
        for estimate in estimates:
            self.assertEqual(
                [case.name for case in estimate.cases], ["aligned", "strided"]
            )
            self.assertEqual(
                [case.status for case in estimate.cases], ["incomplete", "incomplete"]
            )
            self.assertIn(
                "VBRCB", {use.primitive.op for use in estimate.cases[0].costs}
            )
            self.assertIn(
                "VGATHER", {use.primitive.op for use in estimate.cases[1].costs}
            )
        aligned = next(v.cases[0] for v in estimates if "8-row/1-slot" in v.name)
        self.assertNotIn(
            "Ascend:ExpandBroadcastBlocks", {use.primitive.op for use in aligned.costs}
        )
        strided = estimates[0].cases[1]
        self.assertIn(
            "Ascend:GatherAxisRows", {use.primitive.op for use in strided.costs}
        )
        one_row = next(v.cases[1] for v in estimates if "1-row/1-slot" in v.name)
        operations = {use.primitive.op for use in one_row.costs}
        self.assertTrue({"VECTORDUP", "VCOPY"} <= operations)

    def test_block_dma_tail_is_single_core_and_axis_uses_ub_permutation(self):
        rows = (
            ("Softmax", "tail", [[19, 67]], ["float32"], {"dim": -1}),
            ("Softmax", "axis", [[13, 23]], ["float32"], {"dim": 0}),
        )
        plan = workload_plans("softmax", rows, DEVICE)[-1]
        self.assertTrue(plan.name.endswith("/block-dma"))
        model = CostModel(Profile(DEVICE, ()))
        for case in plan.cases:
            self.assertEqual(len(case.phases), 3)
            self.assertTrue(
                all(group.cores == 1 for phase in case.phases for group in phase.groups)
            )
        tail = plan.cases[0].phases[-1].groups[0]
        store = next(step for step in tail.steps if step.id == "store-output")
        self.assertEqual(
            store.gm_offset_bytes + store.primitive.elements * 4, 19 * 67 * 4
        )
        axis = plan.cases[1].phases[-1].groups[0]
        store = next(step for step in axis.steps if step.id == "store-12")
        self.assertEqual(
            store.gm_offset_bytes + store.primitive.elements * 4, 13 * 23 * 4
        )
        self.assertIn("VGATHER", {step.primitive.op for step in axis.steps})
        for estimate in model.evaluate_plans((plan,)).variants[0].cases:
            self.assertEqual(estimate.status, "incomplete")
            self.assertTrue(any("same core" in reason for reason in estimate.reasons))
            self.assertTrue(
                all(
                    use.primitive.op in {"GM->UB", "UB->GM"}
                    or not use.primitive.external
                    for use in estimate.costs
                )
            )

    def test_topk_counts_sort_merge_and_both_outputs(self):
        rows = (
            (
                "TopK",
                "tail",
                [[3, 129]],
                ["float16"],
                {"dim": -1, "k": 17, "largest": True},
            ),
        )
        plans = workload_plans("top_k", rows, DEVICE)
        result = CostModel(Profile(DEVICE, ())).evaluate_plans(plans)
        for variant in result.variants:
            case = variant.cases[0]
            self.assertEqual(case.status, "incomplete")
            self.assertEqual(
                next(use.count for use in case.costs if use.primitive.op == "VBITSORT"),
                15,
            )
            ops = {use.primitive.op for use in case.costs}
            self.assertEqual("SyncAll" in ops, variant.name.endswith("/hardware"))
            self.assertEqual(
                "Rendezvous" in ops, variant.name.endswith("/sim-rendezvous")
            )
            self._assert_topk_index_casts(ops, case)
            if "1-core/" in variant.name:
                self.assertTrue(
                    any(use.primitive.path == "MTE3->MTE2" for use in case.costs)
                )
            self.assertIn("VREDUCE", ops)
            self.assertIn("VMRGSORT", ops)
            self._assert_topk_output_stores(case)

    def test_unlisted_primitives_use_exact_calibration_and_dependencies(self):
        load = Primitive.tile("GM->UB", "float32", "float32", 128, 32)
        reduce = Primitive("ReduceSum", "float32", "float32", "UB->UB/8x16", 32, 128)
        convert = Primitive(
            "Ascend:PackMask", "float32", "int32", "Vector/layout=packed-v1", 32, 8
        )
        store = Primitive.tile("UB->GM", "int32", "int32", 8, 32)
        pack = Step("pack", convert, (Slice("sum", 0, 8),), (Slice("out", 0, 8),))
        work = WorkGroup(
            (
                Buffer("in", "float32", 128),
                Buffer("sum", "float32", 8),
                Buffer("out", "int32", 8),
            ),
            (
                Step("load", load, writes=(Slice("in", 0, 128),)),
                Step("reduce", reduce, (Slice("in", 0, 128),), (Slice("sum", 0, 8),)),
                pack,
                Step("store", store, (Slice("out", 0, 8),)),
            ),
        )
        plan = OperatorPlan("unlisted", (CasePlan("a", (Phase((work,)),)),))
        sync_keys = [
            Primitive("Sync", path=path) for path in ("MTE2->Vector", "Vector->MTE3")
        ]
        records = _calibrated_steps(load, reduce, convert, store, sync_keys)
        document = {
            "schema": "device-execution-plan-v1",
            "case_ids": ["a"],
            "variants": [asdict(plan)],
        }
        with mock.patch(
            "subprocess.Popen",
            side_effect=AssertionError("evaluation started a subprocess"),
        ):
            result = CostModel(Profile(DEVICE, records)).evaluate_plans(
                parse_handoff(document)
            )
        self.assertEqual(result.variants[0].score_ns, 29)
        alternate = replace(convert, path="Vector/layout=packed-v2")
        missing = Profile(DEVICE, records).lookup(alternate)
        self.assertEqual(missing.kind, "missing")
        omitted = [record for record in records if record.key != convert]
        incomplete = CostModel(Profile(DEVICE, omitted)).evaluate_plans((plan,))
        self.assertEqual(incomplete.status, "ranking uncertain")
        self.assertIsNone(incomplete.variants[0].score_ns)
        with self.assertRaisesRegex(ValueError, "unsupported primitive"):
            replace(convert, op="PackMask")

    def test_cube_handoff_accounts_for_transfers_slots_and_accumulator(self):
        plans = cube_plans()
        raw = CostModel(Profile(DEVICE, ())).evaluate_plans(plans)
        keys = {
            use.primitive for variant in raw.variants for use in variant.cases[0].costs
        }
        model = CostModel(
            Profile(DEVICE, [Record(key, 2.0, "test calibration") for key in keys])
        )
        result = model.evaluate_plans(plans)
        one, two = (
            next(
                item.cases[0]
                for item in result.variants
                if item.name == f"cube/{slots}-slot"
            )
            for slots in (1, 2)
        )
        self.assertEqual(one.used_cores, 1)
        self.assertEqual(one.peak_ub_bytes, 0)
        self.assertEqual(
            one.peak_local_memory_bytes,
            {"L1": 4096, "L0A": 1024, "L0B": 3072, "L0C": 3072},
        )
        self.assertEqual(two.peak_local_memory_bytes["L0C"], 6144)
        self.assertLess(two.time_ns, one.time_ns)
        self.assertEqual(one.gm_traffic_bytes["total"], 4 * (2 * 4096 + 3072))
        self.assertEqual(one.breakdown_ns["L1->L0A"], 16)
        self.assertEqual(one.breakdown_ns["compute"], 16)
        self.assertIn("Fixpipe", one.pipe_busy_ns)
        self._assert_cube_buffer_limits(plans, model)

    def _assert_cube_buffer_limits(self, plans, model):
        limited = replace(
            DEVICE, local_memory_bytes={**DEVICE.local_memory_bytes, "L0B": 5000}
        )
        rejected = (
            CostModel(Profile(limited, ()))
            .evaluate_plans((plans[1],))
            .variants[0]
            .cases[0]
        )
        self.assertIn("L0B peak 6144 B", "".join(rejected.reasons))

        case = plans[0].cases[0]
        phase = case.phases[0]
        work = phase.groups[0]
        steps = tuple(step for step in work.steps if step.id != "init")
        invalid = replace(
            case, phases=(replace(phase, groups=(replace(work, steps=steps),)),)
        )
        rejected = (
            model.evaluate_plans((OperatorPlan("invalid", (invalid,)),))
            .variants[0]
            .cases[0]
        )
        self.assertIn("uninitialized", "".join(rejected.reasons))

    def _assert_topk_index_casts(self, ops, case):
        self.assertNotIn("Ascend:WidenTopKIndex", ops)
        self.assertTrue(
            any(
                use.primitive.op == "Cast" and use.primitive.out_dtype == "int64"
                for use in case.costs
            )
        )
        self.assertTrue(
            any(
                use.primitive.op == "Cast"
                and use.primitive.dtype == "int32"
                and use.primitive.out_dtype == "float32"
                for use in case.costs
            )
        )

    def _assert_topk_output_stores(self, case):
        stores = [
            use for use in case.costs if use.primitive.op == "Ascend:StoreTopKOutput"
        ]
        self.assertEqual({use.primitive.dtype for use in stores}, {"float16", "int64"})
        merges = [
            use.primitive.dimensions
            for use in case.costs
            if use.primitive.op == "VMRGSORT"
        ]
        self.assertIn((32, 32), merges)
        self.assertTrue(
            any(
                "right=1," in use.primitive.path
                for use in case.costs
                if use.primitive.op == "Ascend:TopKMergePairs"
            )
        )
