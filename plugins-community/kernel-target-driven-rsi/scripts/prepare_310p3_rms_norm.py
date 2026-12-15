#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Prepare a code-first FP32 RMSNorm campaign for Ascend310P3."""

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

try:
    from scripts.plugin_paths import PLUGIN_ROOT
except ImportError:
    from plugin_paths import PLUGIN_ROOT

from campaign_foundation.realization import source_hashes
from campaign_foundation.staged import OptimizationConfig
from cost_model.cli_output import write_json_line
from cost_model.contracts import read_campaign, write_selected_contract
from cost_model.profile import file_digest
from examples.ascend310p3.evaluate_310p3 import SOC, cann_root, cann_version
from scripts.prepare_reference import reference_document
from scripts.standalone_baseline import prepare_campaign


CASES = (
    (1, 4096, 1e-5),
    (13, 776, 1e-6),
    (17, 1024, 1e-5),
    (64, 4096, 1e-5),
)


def _rms_campaign(adapter, settings, version, device):
    cycles = settings.max_cycles
    repeats = settings.improvement_repeats
    return dict(
        evaluation_backend="standalone", campaign_id="310p3-rms-norm",
        operator="rms_norm", soc=SOC, cann_version=version, device=str(device),
        dsl="ascend-c", adapter=adapter.name, adapter_sha256=file_digest(adapter),
        description=(
            "Compute out[row, col] = x[row, col] * gamma[col] / "
            "sqrt(mean(x[row, :] ** 2) + epsilon) for contiguous FP32 rows. "
            "Preserve launch_rms_norm and the row-major FP32 output. Widths are "
            "multiples of 8 up to 4096. Epsilon is positive. The external harness "
            "checks every element, including zero and near-zero rows."
        ),
        target_score=90, max_candidates=cycles + 1,
        max_cycles=3 + cycles * (1 + 2 * repeats),
        cases=[
            dict(case_id=f"fp32-{rows}x{width}", input_shape=[[rows, width], [width]],
                 dtype=["float32", "float32"], attrs={"epsilon": epsilon})
            for rows, width, epsilon in CASES
        ],
    )


def prepare(output, device, config_path=None, guidance=None):
    output = output.resolve()
    config_path = (config_path or PLUGIN_ROOT / "config/optimization.json").resolve()
    settings = OptimizationConfig.load(config_path)
    cann = cann_root()
    version = cann_version(cann)
    example = PLUGIN_ROOT / "examples/ascend310p3/rms_norm"
    output.mkdir(parents=True)
    baseline = output / "baseline"
    baseline.mkdir()
    shutil.copyfile(example / "rms_norm.asc", baseline / "rms_norm.asc")
    adapter = output / "evaluate_rms_norm.py"
    shutil.copyfile(example.parent / "evaluate_310p3.py", adapter)
    shutil.copyfile(example.parent / "harness_common.h", output / "harness_common.h")
    shutil.copyfile(example / "harness.cpp", output / "harness.cpp")

    campaign = _rms_campaign(adapter, settings, version, device)
    if guidance:
        campaign["description"] += "\n\n" + guidance.read_text(encoding="utf-8").strip()
    campaign_path = prepare_campaign(output, campaign, baseline, target_ratio=0.5)

    reference_path = output / "reference.json"
    write_selected_contract(reference_path, reference_document(
        read_campaign(campaign_path), None, source_hashes(baseline, None),
    ))
    profile_receipt = subprocess.check_output(
        [sys.executable, "-m", "cost_model.initialize", "--cann", str(cann),
         "--soc", SOC, "--device-only", "--cache", str(output / "profiles")],
        cwd=PLUGIN_ROOT,
    )
    return {
        "campaign": str(campaign_path), "baseline_source": str(baseline),
        "reference": str(reference_path), "profile": json.loads(profile_receipt)["profile"],
        "config": str(config_path),
        "agent_settings": str(PLUGIN_ROOT / "config/standalone.agent_settings.json"),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="fresh campaign input directory")
    parser.add_argument("--device", type=int, default=0, help="AscendCL logical device index")
    parser.add_argument("--config", type=Path, help="optimization JSON used to size the campaign budgets")
    parser.add_argument("--guidance", type=Path, help="optional search hints to include in the sealed task")
    args = parser.parse_args()
    if args.device < 0:
        parser.error("--device must be nonnegative")
    try:
        result = prepare(args.output, args.device, args.config, args.guidance)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Cannot prepare the Ascend310P3 RMSNorm campaign: {exc}\n")
    write_json_line(result, sys.stdout, indent=2)


if __name__ == "__main__":
    main()
