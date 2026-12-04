# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

from dataclasses import asdict
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from cost_model import (
    Case,
    CostModel,
    MathGraph,
    Node,
    Primitive,
    Profile,
    Record,
    TensorType,
)
from cost_model.cli import parse_handoff
from cost_model.contracts import (
    SCHEMA,
    SELECTED_SCHEMA,
    evaluate_contracts,
    parse_contracts,
    read_campaign,
    selected_contract,
    write_selected_contract,
)
from cost_model.plan import GraphPlan
from cost_model.profile import file_digest
from examples.fake_exp import FAKE_DEVICE


class ContractTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self._write_campaign_fixture(root)
        self._create_contract_plans()
        self.records = [
            Record(
                Primitive.tile(op, "float16", "float16", 64, 32), ns, "test calibration"
            )
            for op, ns in (("GM->UB", 5), ("Muls", 20), ("Exp", 10), ("UB->GM", 7))
        ] + [
            Record(Primitive("Sync", path=path), 1, "test calibration")
            for path in ("MTE2->Vector", "Vector->MTE3")
        ]

    def evaluate(self, records=None, **options):
        contracts = parse_contracts(self.document, self.campaign)
        model = CostModel(
            Profile(FAKE_DEVICE, records if records is not None else self.records)
        )
        return evaluate_contracts(model, contracts, **options)

    def test_selects_only_after_comparing_complete_cases(self):
        with (
            mock.patch(
                "subprocess.Popen", side_effect=AssertionError("unexpected subprocess")
            ),
            mock.patch.dict("sys.modules", {"mskpp": None}),
        ):
            result = self.evaluate()
        self.assertEqual(result.selection_status, "selected")
        self.assertEqual(result.selected_idea_id, "unit-scale")
        self.assertEqual(result.evaluation.variants[0].score_ns, 34)
        self.assertEqual(result.evaluation.variants[0].overlap_score_range_ns, (21, 34))
        self.assertEqual(result.overlap_sensitive_against, ("reference",))
        self.assertEqual(
            result.deltas_vs_reference_ns["unit-scale"], dict(zip(self.names, (-20, 0)))
        )
        self.assertEqual(
            tuple(c.name for c in result.evaluation.variants[0].cases), self.names
        )

    def test_selected_contract_round_trip_preserves_full_plan(self):
        contracts = parse_contracts(self.document, self.campaign)
        model = CostModel(Profile(FAKE_DEVICE, self.records))
        result = evaluate_contracts(model, contracts)
        document = selected_contract(self.campaign, contracts, result)
        out = self.config.with_name("selected.json")
        write_selected_contract(out, document)
        exported = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(exported["schema"], SELECTED_SCHEMA)
        self.assertEqual(exported["idea"]["id"], "unit-scale")
        self.assertEqual(
            exported["identity"]["campaign_config_sha256"], file_digest(self.config)
        )
        self.assertEqual(tuple(c["name"] for c in exported["cases"]), self.names)
        self.assertEqual(exported["selection"]["overlap_score_range_ns"], [21, 34])
        self.assertEqual(
            [group["case_ids"] for group in exported["case_classes"]],
            [[self.names[0]], [self.names[1]]],
        )
        self.assertEqual(exported["case_classes"][0]["features"]["operations"], ["Exp"])
        self.assertEqual(
            exported["case_classes"][1]["features"]["operations"], ["Muls", "Exp"]
        )
        self.assertEqual(
            exported["selection"]["predictions"][0]["gm_traffic_bytes"]["total"], 256
        )
        plans = parse_handoff(exported["plan"], self.names)
        self.assertEqual(plans[0].cases[1], contracts.reference.cases[1])
        replay = model.evaluate_plans(plans)
        self.assertEqual(replay.variants[0], result.evaluation.variants[0])

    def test_uncertain_result_cannot_be_exported(self):
        contracts = parse_contracts(self.document, self.campaign)
        result = self.evaluate(
            [rec for rec in self.records if rec.key.op != "Muls"], model_only=True
        )
        with self.assertRaisesRegex(ValueError, "no idea selected"):
            selected_contract(self.campaign, contracts, result)

    def test_model_only_selection_preserves_simulator_uncertainty(self):
        from dataclasses import replace

        records = [replace(record, source="fake msKPP") for record in self.records]
        self.assertIsNone(self.evaluate(records).selected_idea_id)
        result = self.evaluate(records, model_only=True)
        self.assertEqual(result.selected_idea_id, "unit-scale")
        self.assertEqual(result.selection_status, "selected by cost model")
        self.assertEqual(result.evaluation.status, "ranking uncertain")

    def test_missing_cost_blocks_selection(self):
        result = self.evaluate(
            [rec for rec in self.records if rec.key.op != "Muls"], model_only=True
        )
        self.assertEqual(result.selection_status, "ranking uncertain")
        self.assertIsNone(result.selected_idea_id)

    def test_reference_scaling_is_consistent_in_cases_deltas_and_export(self):
        contracts = parse_contracts(self.document, self.campaign)
        model = CostModel(Profile(FAKE_DEVICE, self.records))
        result = evaluate_contracts(
            model, contracts, case_scales=dict(zip(self.names, (2, 3)))
        )
        winner = result.evaluation.variants[0]
        self.assertEqual(winner.score_ns, 90)
        self.assertEqual([c.time_ns for c in winner.cases], [48, 132])
        self.assertEqual([c.raw_time_ns for c in winner.cases], [24, 44])
        self.assertEqual(
            result.deltas_vs_reference_ns["unit-scale"], dict(zip(self.names, (-40, 0)))
        )
        exported = selected_contract(self.campaign, contracts, result)
        self.assertEqual(exported["selection"]["predictions"][0]["device_time_ns"], 48)
        self.assertEqual(
            exported["selection"]["predictions"][0]["raw_device_time_ns"], 24
        )
        self.assertEqual(
            exported["selection"]["predictions"][0]["reference_time_scale"], 2
        )

    def test_official_score_can_prefer_a_slower_mean_latency(self):
        # Ten ns on case 2 is worth more official points than 20 ns on case 1.
        tensor = TensorType((64,), "float16")
        mid = MathGraph(
            {"x": tensor},
            (
                Node("tmp", "Adds", ("x",), tensor, attrs={"scalar": 1.0}),
                Node("y", "Exp", ("tmp",), tensor),
            ),
            ("y",),
        )
        self.document["ideas"].append(
            dict(
                id="sensitive-case",
                title="Improve second case",
                affected_case_ids=[self.names[1]],
                cases=[asdict(GraphPlan(self.names[1], mid, Case(self.names[1]), 64))],
            )
        )
        records = self.records + [
            Record(
                Primitive.tile("Adds", "float16", "float16", 64, 32),
                10,
                "test calibration",
            )
        ]
        anchors = {self.names[0]: (1000, 1), self.names[1]: (100, 1)}
        self.assertEqual(self.evaluate(records).selected_idea_id, "unit-scale")
        scored = self.evaluate(records, score_anchors=anchors)
        self.assertEqual(scored.selected_idea_id, "sensitive-case")
        winner = scored.evaluation.variants[0]
        self.assertEqual(winner.score_ns, 39)
        self.assertGreater(
            winner.predicted_official_score,
            scored.evaluation.variants[1].predicted_official_score,
        )
        self.assertIn("official score", scored.evaluation.criterion)

    def test_score_anchors_must_cover_every_case(self):
        with self.assertRaisesRegex(ValueError, "cover every case"):
            self.evaluate(score_anchors={self.names[0]: (100, 1)})

    def test_tie_blocks_selection(self):
        self.document["ideas"].append(
            {**self.document["ideas"][0], "id": "duplicate-mechanism"}
        )
        result = self.evaluate(model_only=True)
        self.assertIsNone(result.modeled_leader_id)
        self.assertIsNone(result.selected_idea_id)

    def test_rejects_graph_with_different_input_shape(self):
        inputs = self.document["ideas"][0]["cases"][0]["graph"]["inputs"]
        inputs["x"]["shape"] = (32,)
        with self.assertRaisesRegex(ValueError, "differ from the sealed case"):
            self.evaluate()

    def test_rejects_scope_and_changed_manifest(self):
        self.document["ideas"][0]["affected_case_ids"].append(self.names[1])
        with self.assertRaisesRegex(ValueError, "declared scope"):
            self.evaluate()
        self.cases_path.write_bytes(self.cases_path.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "checksum"):
            read_campaign(self.config, self.cases_path)

    def _write_campaign_fixture(self, root):
        self.cases_path = root / "cases.csv"
        self.cases_path.write_text(
            "operator,case_id,input_shape,dtype,attrs\n"
            'Exp,1,[[64]],"[""float16""]",{}\n'
            'Exp,2,[[64]],"[""float16""]",{}\n',
            encoding="utf-8",
        )
        self.config = root / "campaign.json"
        self.names = ("level1/exp_1", "level1/exp_2")
        self.config.write_text(
            json.dumps(
                {
                    "operator": "Exp",
                    "rel_path": "level1/exp",
                    "bench_commit": "bench",
                    "soc": FAKE_DEVICE.soc,
                    "cann_version": "9.1.0",
                    "case_ids": self.names,
                    "task_hashes": {
                        "cases.csv": file_digest(self.cases_path),
                        "proto.yaml": "pinned-proto",
                    },
                }
            )
        )
        self.campaign = read_campaign(self.config, self.cases_path)

    def _create_contract_plans(self):
        tensor = TensorType((64,), "float16")
        fast = MathGraph({"x": tensor}, (Node("y", "Exp", ("x",), tensor),), ("y",))
        slow = MathGraph(
            {"x": tensor},
            (
                Node("tmp", "Muls", ("x",), tensor, attrs={"scalar": 1.0}),
                Node("y", "Exp", ("tmp",), tensor),
            ),
            ("y",),
        )
        self.document = {
            "schema": SCHEMA,
            "identity": self.campaign.identity,
            "reference": [
                asdict(GraphPlan(name, slow, Case(name), 64)) for name in self.names
            ],
            "ideas": [
                {
                    "id": "unit-scale",
                    "title": "Omit multiplication by one",
                    "affected_case_ids": [self.names[0]],
                    "cases": [
                        asdict(GraphPlan(self.names[0], fast, Case(self.names[0]), 64))
                    ],
                }
            ],
        }
