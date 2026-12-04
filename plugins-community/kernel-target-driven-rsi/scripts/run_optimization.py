#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Run or verify the kernel-target-driven-rsi node from a plugin checkout or installation."""

import argparse
from pathlib import Path
import sys


try:
    from scripts.plugin_paths import PLUGIN_ROOT
except ImportError:  # Direct execution places scripts/ on the import path.
    from plugin_paths import PLUGIN_ROOT

from cost_model.cli_output import write_json_line
from campaign_foundation.agent_runner import add_agent_arguments, agent_backend
from campaign_foundation.config import load_optimization_campaign
from campaign_foundation.staged import (
    OptimizationConfig,
    StagedOptimization,
    verify_result,
)
from campaign_foundation.state import Campaign


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--campaign", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--agent-settings", type=Path)
    parser.add_argument(
        "--config", type=Path, default=PLUGIN_ROOT / "config" / "optimization.json"
    )
    parser.add_argument(
        "--reference", type=Path, help="reference GraphPlans in a CRC ideas bundle"
    )
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--baseline-source", type=Path)
    add_agent_arguments(parser)
    parser.add_argument(
        "--verify",
        action="store_true",
        help="validate the published source and official report",
    )
    args = parser.parse_args()
    if not args.verify:
        if sys.platform != "linux":
            parser.error("live campaign evaluation requires Linux on an Ascend host")
        if not all((args.reference, args.profile, args.baseline_source)):
            parser.error("a run requires --reference, --profile, and --baseline-source")
    try:
        config = load_optimization_campaign(args.campaign)
        if args.verify and not (args.root / "optimization-result.json").is_file():
            raise ValueError("optimization-result.json is missing")
        backend = None if args.verify else agent_backend(parser, args)
        campaign = Campaign(
            args.root, config, args.agent_settings, agent_backend=backend
        )
        if args.verify:
            result = verify_result(campaign, campaign.root / "optimization-result.json")
        else:
            settings = OptimizationConfig.load(args.config)
            result = StagedOptimization(
                campaign,
                args.campaign,
                settings,
                args.reference,
                args.profile,
                args.baseline_source,
            ).run()
    except (ValueError, KeyError, TypeError, OSError, RuntimeError) as exc:
        parser.exit(1, f"kernel-target-driven-rsi failed: {exc}\n")
    write_json_line(result, sys.stdout, indent=2)


if __name__ == "__main__":
    main()
