# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

import json
import shutil
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

import cost_model
from cost_model.evaluate import REUSE, schedule_device, workloads
from cost_model.graph import specialize
from cost_model.initialize import (
    MskppBackend,
    Probe,
    detect_soc,
    grid,
    initialize,
    read_device,
)
from cost_model.lowering import Action, Tile, lower
from cost_model.mskpp_schema import read_isolated, read_rendezvous, read_sync_pair
from cost_model.profile import SYNC_PATHS, Cost, digest, write_manifest
from examples.fake_exp import FAKE_DEVICE, FakeMskpp, fake_overheads


def point(op, elements=64, dtype="float16", out_dtype=None):
    return cost_model.Primitive.tile(op, dtype, out_dtype or dtype, elements, 32)


LEGACY_LAUNCH = cost_model.Primitive("Launch", path="host->device")

TENSOR = cost_model.TensorType(("N",), "float16")
EXP = cost_model.MathGraph(
    {"x": TENSOR}, (cost_model.Node("y", "Exp", ("x",), TENSOR),), ("y",)
)
CHAIN = replace(
    EXP, nodes=(*EXP.nodes, cost_model.Node("z", "Exp", ("y",), TENSOR)), outputs=("z",)
)
CASE = cost_model.Case("64", {"N": 64})


class EvaluatorTests(TestCase):
    def setUp(self):
        self.records = [
            cost_model.Record(point(op, n), duration, "test calibration")
            for op, duration in (("GM->UB", 6), ("Exp", 10), ("UB->GM", 8))
            for n in (64, 128)
        ] + [
            cost_model.Record(
                cost_model.Primitive("Sync", path=path), 1, "test calibration"
            )
            for path in SYNC_PATHS
        ]
        self.profile = cost_model.Profile(FAKE_DEVICE, self.records)

    def test_transfers_and_spill(self):
        result = cost_model.CostModel(self.profile, (64,)).evaluate(CHAIN, [CASE])
        kept, spilled = [
            next(
                v.cases[0]
                for v in result.variants
                if v.spill == spill and v.buffers == 1
            )
            for spill in (False, True)
        ]
        self.assertEqual(kept.time_ns, 36)
        self.assertEqual(
            kept.breakdown_ns, {"GM->UB": 6, "compute": 20, "UB->GM": 8, "sync": 2}
        )
        self.assertEqual(spilled.time_ns, 53)
        self.assertEqual(
            spilled.breakdown_ns, {"GM->UB": 12, "compute": 20, "UB->GM": 16, "sync": 5}
        )

    def test_fanout_spill_reduces_live_ub(self):
        graph = replace(
            EXP,
            nodes=(
                *EXP.nodes,
                cost_model.Node("z", "Exp", ("y",), TENSOR),
                cost_model.Node("independent", "Exp", ("u",), TENSOR, after=("z",)),
                cost_model.Node("q", "Exp", ("y",), TENSOR, after=("independent",)),
            ),
            inputs={**EXP.inputs, "u": TENSOR},
            outputs=("q", "z", "independent"),
        )
        prepared = specialize(graph, CASE)
        kept = lower(graph, prepared, FAKE_DEVICE, 64, False)
        spilled = lower(graph, prepared, FAKE_DEVICE, 64, True)
        self.assertGreater(kept.ub_bytes, spilled.ub_bytes)
        self.assertEqual(
            sum(a.key.op == "GM->UB" and a.value == "y" for a in spilled.actions), 2
        )

    def test_rejections_and_unknown_op(self):
        small = cost_model.Profile(replace(FAKE_DEVICE, ub_bytes=255), self.records)
        rejected = cost_model.CostModel(small, (64,)).evaluate(EXP, [CASE])
        self.assertTrue(
            all("exceeds" in v.cases[0].reasons[0] for v in rejected.variants)
        )
        unknown = replace(EXP, nodes=(replace(EXP.nodes[0], op="Sin"),))
        result = cost_model.CostModel(self.profile, (64,)).evaluate(unknown, [CASE])
        self.assertEqual(result.variants[0].cases[0].status, "unsupported")
        self.assertIn("Sin", result.variants[0].cases[0].reasons[0])
        with self.assertRaises(ValueError):
            cost_model.CostModel(self.profile).evaluate(
                EXP, [CASE], device_id="Ascend910B4"
            )

    def test_dependent_pipes_and_two_buffers(self):
        result = cost_model.CostModel(self.profile, (64,)).evaluate(
            EXP, [cost_model.Case("n", {"N": 192})]
        )
        one = next(v.cases[0] for v in result.variants if v.buffers == 1)
        two = next(v.cases[0] for v in result.variants if v.buffers == 2)
        self.assertEqual(
            one.time_ns, 80
        )  # 3 * (read + sync + compute + sync + write) + 2 reuse
        self.assertEqual(two.time_ns, 53)  # exact fill, steady work and drain
        self.assertEqual(two.pipe_busy_ns, {"MTE2": 19, "Vector": 33, "MTE3": 27})

    def test_directional_slot_reuse_without_launch(self):
        profile = cost_model.Profile(
            FAKE_DEVICE, [r for r in self.records if r.key != REUSE]
        )
        result = cost_model.CostModel(profile, (64,)).evaluate(
            EXP, [cost_model.Case("192", {"N": 192})]
        )
        for variant in result.variants:
            case = variant.cases[0]
            expected_reuse = 3 - variant.buffers
            count = next(
                use.count for use in case.costs if use.primitive.path == "MTE3->MTE2"
            )
            self.assertEqual(count, expected_reuse)
            self.assertEqual(case.sync_work_ns, 6 + expected_reuse)
            self.assertEqual(case.device_time_ns, {1: 80, 2: 53}[variant.buffers])
            self.assertEqual(case.time_ns, case.device_time_ns)
            self.assertEqual(case.coverage["missing"], 0)

    def test_scheduler_independent_and_dependent_pipes(self):
        load = point("GM->UB")
        exp = point("Exp")
        write = point("UB->GM")
        tile = Tile(
            (
                Action(load, "MTE2", ()),
                Action(exp, "Vector", (0,)),
                Action(write, "MTE3", (1,)),
            ),
            0,
        )
        costs = {
            key: Cost(value, "exact")
            for key, value in ((REUSE, 1), (load, 2), (exp, 4), (write, 3))
        }
        self.assertEqual(schedule_device([tile], 2, costs).time_ns, 9)
        self.assertEqual(schedule_device([tile, tile], 2, costs).time_ns, 13)
        self.assertEqual(schedule_device([tile, tile], 1, costs).time_ns, 19)

    def test_workload_distribution(self):
        self.assertEqual(workloads(4, 16, 3), {(2, 0): 1, (1, 16): 1, (1, 0): 1})
        self.assertEqual(workloads(0, 16, 1), {(0, 16): 1})
        self.assertEqual(workloads(2, 0, 2), {(1, 0): 2})
        parallel = cost_model.Profile(
            replace(FAKE_DEVICE, vector_cores=3), self.records
        )
        result = cost_model.CostModel(parallel, (64,)).evaluate(
            EXP, [cost_model.Case("n", {"N": 256})]
        )
        plan = next(
            v.cases[0] for v in result.variants if v.core_limit == 3 and v.buffers == 1
        )
        self.assertEqual((plan.time_ns, plan.used_cores), (53, 3))
        self.assertIn("shared GM bandwidth", " ".join(plan.reasons))
        self.assertEqual(result.status, "ranking uncertain")

    def test_all_cases_and_no_profiler_calls(self):
        with (
            mock.patch(
                "subprocess.Popen", side_effect=AssertionError("unexpected subprocess")
            ),
            mock.patch.object(
                MskppBackend, "run", side_effect=AssertionError("called msKPP")
            ),
            mock.patch.dict("sys.modules", {"mskpp": None}),
        ):
            result = cost_model.CostModel(self.profile, (64, 128)).evaluate(
                EXP,
                [
                    CASE,
                    cost_model.Case("missing", {"N": 32}),
                    cost_model.Case("unaligned", {"N": 65}),
                    cost_model.Case(
                        "bad_attr", {"N": 64}, attrs={"y": {"approximate": "yes"}}
                    ),
                ],
            )
        for variant in result.variants:
            self.assertEqual(
                [case.name for case in variant.cases],
                ["64", "missing", "unaligned", "bad_attr"],
            )
            self.assertEqual(
                [case.status for case in variant.cases],
                ["estimated", "incomplete", "rejected", "unsupported"],
            )
            self.assertIsNone(variant.score_ns)
        self.assertEqual(result.status, "ranking uncertain")

    def test_weighted_score_and_tail(self):
        result = cost_model.CostModel(self.profile, (64,)).evaluate(
            EXP,
            [CASE, cost_model.Case("tail", {"N": 192}, weight=3)],
        )
        for variant in result.variants:
            first, second = variant.cases
            self.assertEqual(
                variant.score_ns, 0.25 * first.time_ns + 0.75 * second.time_ns
            )

        result = cost_model.CostModel(self.profile, (128,)).evaluate(
            EXP, [cost_model.Case("tail", {"N": 192})]
        )
        case = result.variants[0].cases[0]
        exp_sizes = {
            use.primitive.elements for use in case.costs if use.primitive.op == "Exp"
        }
        self.assertEqual(exp_sizes, {64, 128})

    def test_typed_cast_add_and_mul_respect_order(self):
        fp32 = cost_model.TensorType(("N",), "float32")
        graph = cost_model.MathGraph(
            {"x": TENSOR, "y": fp32},
            (
                cost_model.Node("m", "Mul", ("z", "y"), fp32),
                cost_model.Node("z", "Add", ("c", "y"), fp32),
                cost_model.Node("c", "Cast", ("x",), fp32, after=("p",)),
                cost_model.Node("p", "Exp", ("y",), fp32),
            ),
            ("m",),
        )
        prepared = specialize(graph, CASE)
        self.assertEqual([n.name for n in prepared.nodes], ["p", "c", "z", "m"])
        tile = lower(graph, prepared, FAKE_DEVICE, 64, False)
        costs = [
            a.key for a in tile.actions if a.pipe == "Vector" and a.key.op != "Sync"
        ]
        self.assertEqual(
            costs,
            [
                point("Exp", dtype="float32"),
                point("Cast", out_dtype="float32"),
                point("Add", dtype="float32"),
                point("Mul", dtype="float32"),
            ],
        )

    def test_interpolation_and_legacy_launch_is_ignored(self):
        key = point("Exp", 96)
        self.assertEqual(self.profile.lookup(key).kind, "interpolated")
        blocked = cost_model.Profile(
            FAKE_DEVICE,
            [
                *self.records,
                cost_model.Record(point("Exp", 80), None, "test", "not supported"),
            ],
        )
        self.assertEqual(blocked.lookup(key).kind, "missing")
        self.assertEqual(self.profile.lookup(point("Exp", 32)).kind, "missing")
        legacy = cost_model.Profile(
            FAKE_DEVICE,
            [*self.records, cost_model.Record(LEGACY_LAUNCH, 5, "historical")],
        )
        model = cost_model.CostModel(legacy, (64,))
        result = model.evaluate(EXP, [CASE])
        for variant in result.variants:
            case = variant.cases[0]
            self.assertEqual(case.time_ns, 26)
            self.assertEqual(case.device_time_ns, 26)
            self.assertEqual(case.coverage["missing"], 0)
            self.assertNotIn("Host", case.pipe_busy_ns)
            self.assertTrue(all(use.primitive.op != "Launch" for use in case.costs))


class InitializerTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cache = Path(temp.name)
        self.backend = FakeMskpp()

    def test_cache_reuse_and_identity(self):
        points = grid((64,), ("float16", "float32"), (32,))
        original, reused = initialize(
            self.cache, FAKE_DEVICE, points, self.backend, fake_overheads()
        )
        self.assertFalse(reused)
        self.assertEqual(
            initialize(self.cache, FAKE_DEVICE, points, self.backend, fake_overheads()),
            (original, True),
        )
        self.assertEqual((self.backend.probes, self.backend.calls), (1, len(points)))
        loaded = cost_model.Profile.load(original)
        self.assertEqual(loaded.lookup(point("Exp")).ns, 19)
        self.assertEqual(loaded.lookup(point("Exp")).records[0].original_cycles, 29)
        self.assertEqual(len(loaded.lookup(point("Exp")).records[0].raw_files), 4)
        for device, scenarios, backend in (
            (replace(FAKE_DEVICE, soc="OtherSoC"), points, self.backend),
            (FAKE_DEVICE, (*points, point("Exp", 128)), self.backend),
            (FAKE_DEVICE, points, FakeMskpp("other-version")),
        ):
            current, reused = initialize(
                self.cache, device, scenarios, backend, fake_overheads()
            )
            self.assertFalse(reused)
            self.assertNotEqual(current, original)

        raw, _ = loaded.lookup(point("Exp")).records[0].raw_files[0]
        (original.parent / raw).write_text("corrupted", encoding="utf-8")
        with self.assertRaises(ValueError):
            cost_model.Profile.load(original)
        rebuilt, reused = initialize(
            self.cache, FAKE_DEVICE, points, self.backend, fake_overheads()
        )
        self.assertEqual(rebuilt, original)
        self.assertFalse(reused)
        self.assertEqual(cost_model.Profile.load(rebuilt).lookup(point("Exp")).ns, 19)

    def test_schema_and_calibration_invalidate_cache(self):
        scenarios = (point("Exp"),)
        original, _ = initialize(self.cache, FAKE_DEVICE, scenarios, self.backend)
        calibrated, _ = initialize(
            self.cache, FAKE_DEVICE, scenarios, self.backend, fake_overheads()
        )
        self.assertNotEqual(original, calibrated)
        with (
            mock.patch("cost_model.initialize.SCHEMA", "changed"),
            mock.patch("cost_model.profile.SCHEMA", "changed"),
        ):
            changed, reused = initialize(
                self.cache, FAKE_DEVICE, scenarios, self.backend
            )
            self.assertNotEqual(original, changed)
            self.assertFalse(reused)
            with self.assertRaisesRegex(ValueError, "incompatible profile"):
                cost_model.Profile.load(original)

    def test_load_legacy_mskpp_formats_but_reject_unknown_schema(self):
        key = point("Exp")
        path, _ = initialize(self.cache, FAKE_DEVICE, [key], self.backend)
        content = json.loads(path.read_text(encoding="utf-8"))["content"]
        identity = content["identity"]
        self.assertEqual(identity["csv_schema"], "mindstudio-kpp-isolated-v1")
        identity.update(
            csv_schema="mindstudio-kpp-26.1.0-isolated-v1",
            sync_schema="mindstudio-kpp-26.1.0-flag-pair-v1",
            rendezvous_schema="mindstudio-kpp-26.1.0-aiv-rendezvous-v1",
        )
        profile = cost_model.Profile.load(path)

        def copy_bundle():
            target = self.cache / digest(identity) / "profile.json"
            shutil.copytree(path.parent, target.parent)
            write_manifest(
                target,
                identity,
                profile.records.values(),
                modeled_soc=profile.modeled_soc,
            )
            return target

        self.assertEqual(cost_model.Profile.load(copy_bundle()).lookup(key).ns, 19)
        identity["sync_schema"] = "unknown"
        with self.assertRaisesRegex(ValueError, "incompatible profile"):
            cost_model.Profile.load(copy_bundle())

    def test_missing_tool_and_unsupported_scenario(self):
        absent = FakeMskpp(unavailable="no exact SoC backend")
        path, _ = initialize(self.cache, FAKE_DEVICE, (point("Exp"),), absent)
        self.assertEqual(absent.calls, 0)
        self.assertEqual(
            cost_model.Profile.load(path).lookup(point("Exp")).reason,
            "no exact SoC backend",
        )

        class NoCast(FakeMskpp):
            def run(self, device, scenario, folder, modeled_soc):
                if scenario.op == "Cast":
                    raise ValueError("Cast API unavailable")
                return super().run(device, scenario, folder, modeled_soc)

        cast = point("Cast", out_dtype="float32")
        path, _ = initialize(self.cache, FAKE_DEVICE, (cast, point("Exp")), NoCast())
        self.assertIn(
            "Cast API unavailable", cost_model.Profile.load(path).lookup(cast).reason
        )
        self.assertEqual(cost_model.Profile.load(path).lookup(point("Exp")).ns, 19)

    def test_plan_without_a_simulator_adapter_still_creates_a_valid_gap_profile(self):
        key = cost_model.Primitive(
            "Ascend:PackMask", "float32", "int32", "Vector/pack=v1", 32, 8
        )
        path, reused = initialize(
            self.cache, FAKE_DEVICE, (), self.backend, unsupported_keys=(key,)
        )
        self.assertFalse(reused)
        self.assertEqual(self.backend.probes, 0)
        self.assertIn(
            "no verified msKPP adapter",
            cost_model.Profile.load(path).lookup(key).reason,
        )
        self.assertEqual(
            initialize(
                self.cache, FAKE_DEVICE, (), self.backend, unsupported_keys=(key,)
            ),
            (path, True),
        )
        calibrated, _ = initialize(
            self.cache,
            FAKE_DEVICE,
            (),
            self.backend,
            (cost_model.Record(key, 5, "test calibration"),),
            unsupported_keys=(key,),
        )
        self.assertNotEqual(calibrated, path)
        self.assertEqual(cost_model.Profile.load(calibrated).lookup(key).ns, 5)

    def test_reduction_uses_output_count_in_isolated_mskpp_statistics(self):
        key = cost_model.Primitive(
            "ReduceSum", "float32", "float32", "UB->UB/8x16", 32, 128
        )
        (self.cache / "Instruction_statistic.csv").write_text(
            '"Instruction","Duration(us)","Cycle","Ops"\n"VCADD","0.0011","2","8"\n'
        )
        (self.cache / "Pipe_statistic.csv").write_text(
            '"Pipe","Duration(us)","Cycle","Size(B)","Ops"\n'
            '"Total","0.0011","2","0","8"\n"PIPE-V","0.0011","2","-","8"\n'
        )
        event = {
            "ph": "X",
            "name": "VCADD",
            "pid": 0,
            "tid": 5,
            "dur": 0.001081081,
            "args": {"Cycle": 2, "Ops": 8},
        }
        (self.cache / "trace.json").write_text(
            json.dumps({"displayTimeUnit": "ns", "traceEvents": [event]})
        )
        self.assertEqual(read_isolated(self.cache, key), (0.0011, 2))
        with self.assertRaisesRegex(ValueError, "instruction size"):
            read_isolated(self.cache, replace(key, path="UB->UB/4x32"))

    def test_merge_csv_counts_lanes_in_eight_byte_pairs(self):
        key = cost_model.Primitive(
            "VMRGSORT", "float16", "uint32", "UB->UB/pairmerge2/32x32", 32, 64
        )
        (self.cache / "Instruction_statistic.csv").write_text(
            '"Instruction","Duration(us)","Cycle","Ops"\n"VMRGSORT","0.0211","39","256"\n'
        )
        (self.cache / "Pipe_statistic.csv").write_text(
            '"Pipe","Duration(us)","Cycle","Size(B)","Ops"\n'
            '"Total","0.0211","39","0","256"\n"PIPE-V","0.0211","39","-","256"\n'
        )
        event = {
            "ph": "X",
            "name": "VMRGSORT",
            "pid": 0,
            "tid": 5,
            "dur": 39 / 1850,
            "args": {"Cycle": 39, "Ops": 256},
        }
        (self.cache / "trace.json").write_text(
            json.dumps({"displayTimeUnit": "ns", "traceEvents": [event]})
        )
        self.assertEqual(read_isolated(self.cache, key), (0.0211, 39))
        with self.assertRaisesRegex(ValueError, "instruction size"):
            read_isolated(self.cache, replace(key, dtype="float32"))

    def test_sync_schema_uses_pair_makespan_and_checks_direction(self):
        (self.cache / "Instruction_statistic.csv").write_text('"Instruction"\n')
        (self.cache / "Pipe_statistic.csv").write_text(
            '"Pipe","Duration(us)","Cycle","Size(B)","Ops"\n"Total","0.0011","0","0","0"\n'
        )
        events = [
            {
                "ph": "X",
                "name": name,
                "pid": 0,
                "tid": tid,
                "id": 0,
                "dur": 0.001081081,
                "args": {
                    "Cycle": 1,
                    "Task Type": name,
                    "Detail": "PIPE:MTE2,TRIGGERPIPE:V,FLAGID:0",
                },
            }
            for name, tid in (("SET_FLAG", 1), ("WAIT_FLAG", 5))
        ]
        trace = self.cache / "trace.json"
        trace.write_text(json.dumps({"displayTimeUnit": "ns", "traceEvents": events}))
        cycle = 1 / 1850
        self.assertEqual(
            read_sync_pair(
                self.cache, cost_model.Primitive("Sync", path="MTE2->Vector"), cycle
            ),
            (2 * cycle, 2),
        )
        with self.assertRaisesRegex(ValueError, "unexpected flag pair"):
            read_sync_pair(
                self.cache, cost_model.Primitive("Sync", path="Vector->MTE2"), cycle
            )
        events.append(events[0])
        trace.write_text(json.dumps({"displayTimeUnit": "ns", "traceEvents": events}))
        with self.assertRaisesRegex(ValueError, "unexpected flag pair"):
            read_sync_pair(
                self.cache, cost_model.Primitive("Sync", path="MTE2->Vector"), cycle
            )

    def test_sync_mode_cache_and_calibration_override(self):
        class SyncFake(FakeMskpp):
            def sync_pair(self, device, scenario, folder, modeled_soc):
                return 0.001, 2

        backend = SyncFake()
        measured = cost_model.Record(
            cost_model.Primitive("Sync", path="MTE2->Vector"), 9, "calibrated test"
        )
        points = (point("Exp"),)
        without_sync, _ = initialize(
            self.cache, FAKE_DEVICE, points, backend, (measured,)
        )
        with_sync, _ = initialize(
            self.cache, FAKE_DEVICE, points, backend, (measured,), mskpp_sync=True
        )
        self.assertNotEqual(without_sync, with_sync)
        profile = cost_model.Profile.load(with_sync)
        self.assertEqual(profile.lookup(measured.key).ns, 9)
        self.assertEqual(
            profile.lookup(cost_model.Primitive("Sync", path="Vector->MTE3")).ns, 1
        )
        self.assertEqual(
            profile.lookup(cost_model.Primitive("Sync", path="Vector->MTE3"))
            .records[0]
            .original_cycles,
            2,
        )
        self.assertEqual(
            initialize(
                self.cache, FAKE_DEVICE, points, backend, (measured,), mskpp_sync=True
            ),
            (with_sync, True),
        )

    def test_rendezvous_rejects_missing_peer_event(self):
        key = cost_model.Primitive("Rendezvous", path="aiv/mte3-to-mte2-v1", elements=2)
        (self.cache / "Instruction_statistic.csv").write_text('"Instruction"\n')
        (self.cache / "Pipe_statistic.csv").write_text(
            '"Pipe","Duration(us)","Cycle","Size(B)","Ops"\n"Total","0.0022","0","0","0"\n'
        )
        arrival = "PIPE:aiv1_MTE3,TRIGGERPIPE:aiv0_MTE2,FLAGID:0"
        release = "PIPE:aiv0_MTE2,TRIGGERPIPE:aiv1_MTE2,FLAGID:1"
        events = [
            {
                "ph": "M",
                "name": "process_name",
                "pid": pid,
                "args": {"name": f"aiv{pid}"},
            }
            for pid in range(2)
        ]
        for name, pid, tid, flag, detail in (
            ("SET_FLAG", 1, 2, 0, arrival),
            ("WAIT_FLAG", 0, 1, 0, arrival),
            ("SET_FLAG", 0, 1, 1, release),
            ("WAIT_FLAG", 1, 1, 1, release),
        ):
            events.append(
                {
                    "ph": "X",
                    "name": name,
                    "pid": pid,
                    "tid": tid,
                    "id": flag,
                    "args": {"Detail": detail, "Task Type": name, "Cycle": 1},
                }
            )
        trace = self.cache / "trace.json"
        trace.write_text(json.dumps({"displayTimeUnit": "ns", "traceEvents": events}))
        self.assertEqual(read_rendezvous(self.cache, key, 1 / 1850), (4 / 1850, 4))
        events.pop()
        trace.write_text(json.dumps({"displayTimeUnit": "ns", "traceEvents": events}))
        with self.assertRaisesRegex(ValueError, "rendezvous flag set"):
            read_rendezvous(self.cache, key, 1 / 1850)

    def test_aggregated_csv_and_unknown_schema_rejected(self):
        fixture = Path(__file__).parent / "fixtures"
        for original in fixture.iterdir():
            shutil.copy(original, self.cache / original.name)
        self.assertEqual(read_isolated(self.cache, point("Exp")), (0.019, 29))
        trace_path = self.cache / "trace.json"
        trace = json.loads(trace_path.read_text())
        trace["traceEvents"].append(trace["traceEvents"][-1])
        trace_path.write_text(json.dumps(trace))
        with self.assertRaisesRegex(ValueError, "exactly one"):
            read_isolated(self.cache, point("Exp"))
        csv_path = self.cache / "Instruction_statistic.csv"
        csv_path.write_text(
            csv_path.read_text().replace("Duration(us)", "Duration(ns)")
        )
        with self.assertRaisesRegex(ValueError, "unrecognized schema"):
            read_isolated(self.cache, point("Exp"))

    def test_family_match_uses_cann_short_soc(self):
        with (
            mock.patch("shutil.which", return_value="/tools/npu-smi"),
            mock.patch("subprocess.check_output", return_value="Chip Name : 910B4\n"),
        ):
            self.assertEqual(detect_soc(0, 0), "Ascend910B4")
        for name, family in (
            ("Ascend910B", "Ascend910"),
            ("Ascend910B1", "Ascend910B"),
            ("Ascend910B4", "Ascend910B"),
        ):
            (self.cache / f"{name}.ini").write_text(
                f"[version]\nSoC_version={name}\nShort_SoC_version={family}\n"
                "[AICoreSpec]\nub_size=2048\nubblock_size=32\n[SoCInfo]\nvector_core_cnt=1\n",
                encoding="utf-8",
            )
        target = read_device("Ascend910B4", self.cache)
        self.assertEqual(target.soc_family, "Ascend910B")
        probe = MskppBackend(platform_config=self.cache)
        probe.install = (Path("/mskpp/__init__.py"), "26.1.0", "build")
        with mock.patch.object(
            probe, "_worker", return_value={"effective_soc": "ascend910b1"}
        ):
            self.assertEqual(
                probe.probe(target, self.cache), Probe(modeled_soc="Ascend910B1")
            )
        for other in ("Ascend910B", "Ascend910B42", "Ascend910_9391"):
            with mock.patch.object(
                probe, "_worker", return_value={"effective_soc": other}
            ):
                self.assertIn(
                    "outside the allowed SoC family",
                    probe.probe(target, self.cache).reason,
                )
        with mock.patch.object(
            probe, "_worker", return_value={"effective_soc": target.soc}
        ):
            self.assertEqual(
                probe.probe(target, self.cache), Probe(modeled_soc=target.soc)
            )

    def test_family_model_provenance_and_target_limits(self):
        target = replace(
            FAKE_DEVICE, soc="Ascend910B4", soc_family="Ascend910B", ub_bytes=300
        )

        class FamilyFake(FakeMskpp):
            def probe(self, device, folder):
                return Probe(modeled_soc="Ascend910B1")

        backend = FamilyFake()
        path, reused = initialize(
            self.cache,
            target,
            grid((64,), ("float16",), (32,)),
            backend,
            fake_overheads(),
        )
        self.assertFalse(reused)
        profile = cost_model.Profile.load(path)
        estimate = cost_model.CostModel(profile, (64,)).evaluate(
            EXP, [CASE], device_id="ascend910b"
        )
        self.assertEqual(
            (estimate.device_id, estimate.soc_family, estimate.modeled_soc),
            ("Ascend910B4", "Ascend910B", "Ascend910B1"),
        )
        self.assertEqual(estimate.status, "ranking uncertain")
        case = estimate.variants[0].cases[0]
        self.assertEqual(case.status, "estimated")
        self.assertIn(
            "simulator Ascend910B1 for target Ascend910B4", " ".join(case.reasons)
        )
        record = profile.lookup(point("Exp")).records[0]
        self.assertEqual(record.modeled_soc, "Ascend910B1")
        self.assertIn("target Ascend910B4", record.source)
        self.assertEqual(estimate.variants[1].cases[0].status, "rejected")
        with self.assertRaises(ValueError):
            cost_model.CostModel(profile).evaluate(EXP, [CASE], device_id="Ascend910B1")
