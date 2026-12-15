# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Measure timing anchors with a standalone campaign's evaluator."""

import json
from pathlib import Path
import shutil
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory

from campaign_foundation.config import load_optimization_campaign
from campaign_foundation.report import validate_success_report
from cost_model.contracts import write_selected_contract
from cost_model.standalone import SCORING_BASELINE_RATIO


def measure_anchors(work, campaign, baseline, adapter, *, target_ratio):
    """Measure the raw baseline and set targets relative to the scoring baseline."""
    source = work / "source"
    shutil.copytree(baseline, source)
    manifest = work / "campaign.json"
    write_selected_contract(manifest, campaign)

    def invoke(stage, *args):
        subprocess.run(
            [sys.executable, str(adapter), stage, "--campaign", str(manifest), *args],
            cwd=source, check=True, timeout=180, stdout=sys.stderr,
        )

    invoke("build")
    invoke("install")
    samples = {case["case_id"]: [] for case in campaign["cases"]}
    for index in range(3):
        report = work / f"report-{index}.json"
        invoke("evaluate", "--report", str(report))
        for case in json.loads(report.read_bytes())["cases"]:
            samples[case["case_id"]].append(case["elapsed_us"])
    for case in campaign["cases"]:
        baseline_us = median(samples[case["case_id"]])
        scoring_baseline_us = SCORING_BASELINE_RATIO * baseline_us
        case.update(baseline_us=baseline_us, target_us=target_ratio * scoring_baseline_us)


def prepare_campaign(output, campaign, baseline, *, target_ratio):
    campaign_path = output / "campaign.json"
    with TemporaryDirectory(prefix="baseline-build-", dir=output) as temp:
        measure_anchors(Path(temp), campaign, baseline, output / campaign["adapter"], target_ratio=target_ratio)
        write_selected_contract(campaign_path, campaign)
        validate_success_report(Path(temp) / "report-2.json", load_optimization_campaign(campaign_path))
    return campaign_path
