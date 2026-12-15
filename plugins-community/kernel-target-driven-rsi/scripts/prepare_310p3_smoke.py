#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Prepare and measure the bundled standalone Ascend310P3 AddMul baseline."""

import argparse
import json
import shutil
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

try:
    from scripts.plugin_paths import PLUGIN_ROOT
except ImportError:
    from plugin_paths import PLUGIN_ROOT

from campaign_foundation.staged_plans import reference_timings
from cost_model import CostModel, Profile
from cost_model.cli_output import write_json_line
from cost_model.contracts import read_campaign, write_selected_contract
from cost_model.profile import file_digest
from cost_model.projection import SOURCE, TARGET, project_310p3_campaign
from examples.ascend310p3.evaluate_310p3 import ELEMENT_COUNTS, cann_root, cann_version
from examples.projected_add_plan import add_plans
from scripts.prepare_reference import reference_document
from scripts.standalone_baseline import prepare_campaign


def _project_baseline(cann, platform, output, donor):
    if donor is None:
        receipt = subprocess.check_output(
            [sys.executable, "-m", "cost_model.initialize", "--cann", str(cann),
             "--platform-config", str(platform), "--cache", str(output / "profiles"),
             "--soc", SOURCE, "--dtypes", "float32", "--sizes", "4096", "--alignments", "32",
             "--ops", "Add", "Mul", "Relu", "--mskpp-sync"],
            cwd=PLUGIN_ROOT,
        )
        donor = Path(json.loads(receipt)["profile"])
    donor = donor.resolve(strict=True)
    one_slot, two_slots = add_plans(mul=True)
    projected, provenance = project_310p3_campaign(Profile.load(donor), platform, (one_slot, two_slots))
    model = CostModel(projected)
    for plan in (one_slot, two_slots):
        reference_timings(plan, model, TARGET)
    return donor, one_slot, provenance


def _addmul_campaign(output, device, version):
    return dict(
        evaluation_backend="standalone", campaign_id="310p3-addmul-smoke",
        operator="RsiAddMul310P",
        description="Compute (x + y) * y in FP32 on contiguous equal vectors. "
                    "Preserve launch_addmul and exact results for the supplied finite inputs. "
                    "Use single-core, 4096-element whole-tile plans with independent input and output queues.",
        soc=TARGET, cann_version=version, device=str(device), dsl="ascend-c",
        projection_310p3_platform="platform", adapter="evaluate_addmul.py",
        adapter_sha256=file_digest(output / "evaluate_addmul.py"), target_score=90,
        max_candidates=2, max_cycles=6,
        cases=[
            dict(case_id=f"fp32-{n}", input_shape=[[n], [n]], dtype=["float32", "float32"])
            for n in ELEMENT_COUNTS
        ],
    )


def _write_reference(output, campaign_path, baseline, one_slot):
    from campaign_foundation.realization import source_hashes

    plan_path = output / "baseline-plan.json"
    write_selected_contract(plan_path, {
        "schema": "device-execution-plan-v1",
        "case_ids": [case.name for case in one_slot.cases],
        "variants": [asdict(one_slot)],
    })
    reference_path = output / "reference.json"
    write_selected_contract(reference_path, reference_document(
        read_campaign(campaign_path), one_slot, source_hashes(baseline, None),
        plan_sha256=file_digest(plan_path),
    ))
    return reference_path


def prepare(output, device, donor):
    cann = cann_root()
    version = cann_version(cann)
    example = PLUGIN_ROOT / "examples/ascend310p3"
    output = output.resolve()
    output.mkdir(parents=True)
    platform = output / "platform"
    platform.mkdir()
    for soc in (SOURCE, TARGET):
        shutil.copyfile(cann / "aarch64-linux/data/platform_config" / f"{soc}.ini",
                        platform / f"{soc}.ini")

    baseline = output / "baseline"
    baseline.mkdir()
    shutil.copyfile(example / "addmul.asc", baseline / "addmul.asc")
    shutil.copyfile(example / "evaluate_310p3.py", output / "evaluate_addmul.py")
    for name in ("harness.cpp", "harness_common.h"):
        shutil.copyfile(example / name, output / name)

    donor, one_slot, provenance = _project_baseline(cann, platform, output, donor)
    campaign = _addmul_campaign(output, device, version)
    campaign_path = prepare_campaign(output, campaign, baseline, target_ratio=0.75)

    reference_path = _write_reference(output, campaign_path, baseline, one_slot)
    settings = json.loads((PLUGIN_ROOT / "config/optimization.json").read_bytes())
    settings.update(
        max_cycles=1, stage_mode="combined", restrict_stage_changes=True,
        architecture_on_plateau=False, device_profile_cases=0, measurement_scenarios=0,
    )
    config_path = output / "optimization.json"
    write_selected_contract(config_path, settings)
    return {
        "campaign": str(campaign_path), "baseline_source": str(baseline),
        "reference": str(reference_path), "profile": str(donor), "config": str(config_path),
        "projection_310p3": provenance,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="fresh campaign input directory")
    parser.add_argument("--device", type=int, default=0, help="AscendCL logical device index")
    parser.add_argument("--profile", type=Path, help="existing Ascend910B1 donor profile")
    args = parser.parse_args()
    if args.device < 0:
        parser.error("--device must be nonnegative")
    try:
        result = prepare(args.output, args.device, args.profile)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Cannot prepare the Ascend310P3 smoke campaign: {exc}\n")
    write_json_line(result, sys.stdout, indent=2)


if __name__ == "__main__":
    main()
