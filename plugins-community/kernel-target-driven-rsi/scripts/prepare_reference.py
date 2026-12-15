#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Seal an authored device execution plan against a baseline and campaign cases."""

import argparse
from dataclasses import asdict
import json
from pathlib import Path


# Importing plugin_paths makes the bundled packages available to standalone scripts.
try:
    from scripts import plugin_paths
except ImportError:  # Direct execution places scripts/ on the import path.
    import plugin_paths

from campaign_foundation.config import (
    StandaloneConfig,
    full_support,
    load_optimization_campaign,
)
from campaign_foundation.realization import source_hashes
from campaign_foundation.staged_plans import read_reference
from cost_model.cli import read_handoff
from cost_model.contracts import SCHEMA, read_campaign
from cost_model.profile import file_digest


def reference_document(campaign, plan, files, *, plan_sha256=None):
    document = {
        "schema": SCHEMA,
        "identity": campaign.identity,
        "source": {"files_sha256": files},
        "reference": [] if plan is None else [asdict(case) for case in plan.cases],
    }
    if plan_sha256 is not None:
        document["source"]["plan_sha256"] = plan_sha256
    read_reference(document, campaign)
    return document


def _baseline_plan(path, campaign, config):
    platform = getattr(config, "projection_310p3_platform", None)
    if path is None:
        if full_support(config.soc, getattr(config, "dsl", "ascend-c"), platform):
            raise ValueError("--plan is required for a model-driven campaign")
        return None, None
    plans = read_handoff(path, campaign.case_ids)
    if len(plans) != 1:
        raise ValueError("supply one baseline plan covering every campaign case")
    if platform:
        from cost_model.projection import check_projection_plans

        check_projection_plans(plans)
    return plans[0], file_digest(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--campaign", required=True, type=Path)
    parser.add_argument("--baseline-source", required=True, type=Path)
    parser.add_argument(
        "--plan",
        type=Path,
        help="device execution plan; omit for a code_first target with no plan",
    )
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        config = load_optimization_campaign(args.campaign)
        config.verify_sources()
        campaign = read_campaign(args.campaign)
        plan, plan_sha256 = _baseline_plan(args.plan, campaign, config)
        if args.output.resolve().is_relative_to(
            args.baseline_source.resolve(strict=True)
        ):
            raise ValueError("reference output must be outside the baseline source")
        reference = reference_document(
            campaign,
            plan,
            source_hashes(
                args.baseline_source,
                None if isinstance(config, StandaloneConfig) else config.operator,
                dsl=getattr(config, "dsl", "ascend-c"),
            ),
            plan_sha256=plan_sha256,
        )
        with args.output.open("x", encoding="utf-8") as output:
            json.dump(reference, output, indent=2)
            output.write("\n")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"Cannot prepare the CRC baseline reference: {exc}\n")


if __name__ == "__main__":
    main()
