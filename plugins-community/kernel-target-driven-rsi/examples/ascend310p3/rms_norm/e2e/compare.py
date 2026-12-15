#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Compare the recorded RMSNorm timings or inspect a completed run without an NPU."""

import argparse
import hashlib
import json
import logging
from pathlib import Path
import sys


HERE = Path(__file__).resolve().parent
PLUGIN = HERE.parents[3]
sys.path[:0] = [str(PLUGIN), str(PLUGIN / "evo_optimization/src")]


def compare(work):
    from campaign_foundation.config import load_optimization_campaign
    from campaign_foundation.report import validate_success_report

    folder = work or HERE / "recorded"
    result = json.loads((folder / "verification.json").read_bytes())
    status = json.loads((folder / (".workflow/status.json" if work else "status.json")).read_bytes())
    state = folder / ("crc-campaign/optimization/state.json" if work else "state.json")
    campaign_path = folder / ("inputs/campaign.json" if work else "campaign.json")
    if hashlib.sha256(state.read_bytes()).hexdigest() != result["optimization_state_sha256"]:
        raise ValueError("Optimization state differs from verification.json")
    inputs = json.loads(state.read_bytes())["inputs"]
    if hashlib.sha256(campaign_path.read_bytes()).hexdigest() != inputs["campaign_sha256"]:
        raise ValueError("Campaign differs from the optimization inputs")
    campaign = load_optimization_campaign(campaign_path)
    report = Path(result["report"]) if work else folder / "report.json"
    if hashlib.sha256(report.read_bytes()).hexdigest() != result["report_sha256"]:
        raise ValueError("Report digest differs from verification.json")
    score = validate_success_report(report, campaign)
    if score != result["official_score"]:
        raise ValueError("Recomputed score differs from verification.json")
    rows = json.loads(report.read_bytes())["cases"]
    times = {row["case_id"]: row["elapsed_us"] for row in rows}
    verdict = status["tasks"]["kernel-target-driven-rsi"]["status"]
    output = [f"CannBot verdict {verdict}", f"CRC publication {result['status']}"]
    if inputs["baseline_sha256"] == result["source_sha256"]:
        output.append("Baseline retained. Timing ratios reflect repeat measurements of the same kernel.")
    output.append("Case              Baseline (us)  Published (us)     Ratio")
    for case in campaign.cases:
        name, base = case["case_id"], case["baseline_us"]
        output.append(f"{name:16} {base:13.3f} {times[name]:15.3f} {base / times[name]:8.2f}x")
    output.append(f"Score {score:.2f}  Target {campaign.target_score}  Gap {result['target_gap']:.2f}")
    output.append(f"target_achieved={result['target_achieved']}  stop_reason={result['stop_reason']}")
    if work:
        output.append(f"Kernel {Path(result['source']) / 'rms_norm.asc'}")
        output.append(f"Report {report}")
    logging.info("%s", "\n".join(output))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, help="completed project (default: recorded example)")
    compare(parser.parse_args().work_dir)
