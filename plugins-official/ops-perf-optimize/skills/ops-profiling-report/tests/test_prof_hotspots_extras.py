# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Per-launch simulator table previews."""

from unittest import TestCase

from prof_hotspots_extras import extra_metrics


class Tables(dict):
    def __init__(self, declared=None, **tables):
        super().__init__(tables)
        self.declared = declared or {}

    def rows(self, name):
        return iter(self[name])


class TestExtraMetrics(TestCase):
    def test_heatmap_and_gaps(self):
        cell = {
            "CoreId": "0",
            "CoreTypeId": 2,
            "MemoryType": 1,
            "CellRow": 0,
            "CellCol": 0,
            "ReadAddresses": "8",
        }
        tables = Tables(
            {"TraceBubbles": 0},
            TraceBubbleSummary=[],
            MemoryHeatmapCells=[
                dict(cell, WriteAddresses=1),
                dict(cell, CellCol=1, WriteAddresses="10"),
                dict(cell, WriteAddresses=None),
            ],
        )
        result = extra_metrics(tables, 1)
        heat = result["MemoryHeatmapCells"]
        self.assertEqual(heat["invalid_rows"], 1)
        self.assertEqual([c["CellCol"] for c in heat["preview"]], [1])
        self.assertEqual(result["TraceBubbles"]["status"], "declared_empty")
        self.assertEqual(result["TraceBubbleSummary"]["status"], "empty")
        self.assertEqual(result["MemoryHeatmapLayout"]["status"], "missing")

    def test_failed_and_unconfirmed_snapshots(self):
        tables = Tables(
            AnalysisState=[
                {"AnalysisName": "roofline", "AnalysisPassed": x} for x in ("1", 0)
            ],
            RooflinePoints=[{}],
            SpeedOfLightData=[{"SolType": "VECTOR", "SolThroughput": 74.5}],
        )
        result = extra_metrics(tables, 3)
        self.assertEqual(result["RooflinePoints"]["status"], "snapshot_unavailable")
        self.assertEqual(result["RooflinePoints"]["rows"], 1)
        self.assertNotIn("preview", result["RooflinePoints"])
        self.assertEqual(result["SpeedOfLightData"]["status"], "unverified")
        self.assertEqual(
            result["SpeedOfLightData"]["preview"], tables["SpeedOfLightData"]
        )
        tables["AnalysisState"].append(
            {"AnalysisName": "speed_of_light", "AnalysisPassed": 1}
        )
        tables["SpeedOfLightData"].append({"SolType": "MEMORY", "SolThroughput": "nan"})
        sol = extra_metrics(tables, 3)["SpeedOfLightData"]
        self.assertEqual(sol["preview"], [tables["SpeedOfLightData"][0]])
        self.assertEqual(sol["status"], "partial")

    def test_bubble_preview(self):
        gap = {
            "CoreId": 0,
            "CoreTypeId": 1,
            "MainPipeline": "MTE1",
            "SubType": "x",
            "Category": "y",
            "TickStart": 1,
        }
        tables = Tables(
            TraceBubbles=[
                dict(gap, TickEnd=n + 1, GapUs=n / 1000, GapTicks=n) for n in (1, 20)
            ]
        )
        result = extra_metrics(tables, 1)["TraceBubbles"]
        self.assertEqual(result["preview"], [tables["TraceBubbles"][1]])
        self.assertEqual(result["status"], "unverified")

    def test_roofline(self):
        point = {
            "FunctionPC": 0,
            "ExecutionMode": "SIMD",
            "MemoryLevel": "UB",
            "DurationTicks": 10,
            "TotalOperations": 12,
            "ProcessedBytes": 6,
            "ArithmeticIntensity": 2,
            "ThroughputGBs": 3,
            "PerformanceGFlops": 6,
        }
        tables = Tables(
            AnalysisState=[{"AnalysisName": "roofline", "AnalysisPassed": "1"}],
            RooflinePoints=[point],
        )
        result = extra_metrics(tables, 1)["RooflinePoints"]
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["preview"], [point])
