# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Shared collection inspection accepts both producer generations without leaking duplicate metrics."""

import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills/ops-profiling-report/scripts"))
import report_contract
from report_common import receipt

SKILL = ROOT.parents[1] / "vendor/cannbot-skills/tools/tool-npu-compute"


def current_producer(tmp_path):
    root = tmp_path / "collection"
    shutil.copytree(SKILL / "tests/fixtures/real-capture", root)
    path = root / "summary.jsonl"
    records = [
        json.loads(line) for line in path.read_text().splitlines() if line.strip()
    ]
    records[-1].update(
        aic_flops_theoretical=432.54,
        aiv_flops_theoretical=27.03,
        aic_flops="NA",
        aiv_flops=23.132423,
    )
    records[0]["aic_mte1_active_bw(GB/s)"] = "NA"
    records.insert(
        -1, {"category": "PerformanceHints", "hints": ["observed diagnostic hint"]}
    )
    path.write_text("".join(json.dumps(row) + "\n" for row in records))
    return root, path, records


@pytest.mark.parametrize("extensions", [False, True])
def test_shared_collection_inventory_only_exports_supplemental_metrics(
    tmp_path, extensions
):
    if extensions:
        root, _, _ = current_producer(tmp_path)
    else:
        root = shutil.copytree(
            SKILL / "tests/fixtures/real-capture", tmp_path / "collection"
        )
    with sqlite3.connect(root / "summary.db") as db:
        db.executescript("""
            CREATE TABLE SourceCounter (address, instructions_executed, active_threads,
                avg_cache_lines_num, avg_cache_line_utilization, ub_bank_conflict);
            INSERT INTO SourceCounter VALUES (256, 8, 100, 4, 0.3, NULL);
        """)
    db.close()
    before = [receipt(p) for p in sorted(root.iterdir()) if p.is_file()]
    binding = report_contract.prepare({"tools": ["npu-compute"]})["report_context"]
    assert Path(binding["upstream_skill"]).resolve() == (SKILL / "SKILL.md").resolve()
    result = tmp_path / "result"
    subprocess.run(
        [
            sys.executable,
            "-I",
            binding["tool_script"],
            "report",
            "--case-id",
            "example",
            "--collection",
            str(root),
            "--out",
            str(result),
        ],
        cwd=tmp_path,
        check=True,
    )
    child = json.loads((result / "profile-report.json").read_text())
    assert child["status"] == "diagnostic_valid"
    assert not child["measurements"] and not child["performance_eligible"]
    assert set(child["diagnostics"]) == {"SourceCounter"}
    fields = child["diagnostics"]["SourceCounter"]["instructions"][0]
    assert fields["mean_active_threads_per_warp_execution"] == 12.5
    assert fields["ub_bank_conflict"] is None
    excluded = (
        "Task Duration",
        "L2Cache",
        "PerformanceHints",
        "observed diagnostic hint",
        "aiv_flops",
        "PipeUtilization",
    )
    for path in result.iterdir():
        text = path.read_text()
        assert all(key not in text for key in excluded)
    assert before == [receipt(p) for p in sorted(root.iterdir()) if p.is_file()]
