#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Run complete official CANN Bench checks for the requested CRC proposals."""

import argparse
from dataclasses import replace
import json
from pathlib import Path
import sys


# Importing plugin_paths makes the bundled packages available to standalone scripts.
try:
    from scripts import plugin_paths
except ImportError:  # Direct execution places scripts/ on the import path.
    import plugin_paths

from cost_model.cli_output import write_json_line
from campaign_foundation.config import CampaignConfig
from campaign_foundation.execution import CannBenchSteps
from campaign_foundation.report import validate_success_report
from campaign_foundation.state import Campaign, _digest


def _selected_sources(args, parser):
    document = json.loads(args.proposals.read_text(encoding="utf-8"))
    proposals = {row["id"]: row for row in document["proposals"]}
    names = args.variant
    if (
        len(proposals) != len(document["proposals"])
        or len(set(names)) != len(names)
        or any(name not in proposals for name in names)
    ):
        parser.error("select unique declared variants")
    return document, proposals, names


def _verify_proposal_sources(document, config, args, proposals, names):
    if document.get("operator", config.operator) != config.operator:
        raise ValueError("proposals name a different operator")
    sources = {
        name: (args.proposals.resolve().parent / proposals[name]["source"]).resolve(
            strict=True
        )
        for name in names
    }
    for name, source in sources.items():
        if not source.is_dir() or _digest(source) != proposals[name]["source_sha256"]:
            raise ValueError(f"{name}: proposed source changed")
        if args.root.resolve().is_relative_to(source):
            raise ValueError("check root must be outside the pinned source snapshots")
    return sources


def _evaluate_variant(campaign, item, source, name):
    row = next(
        (
            row
            for row in campaign.candidates()
            if row["sha256"] == item["source_sha256"]
        ),
        None,
    )
    candidate = row["id"] if row else campaign.submit(source)
    if not row or row["state"] == "queued":
        steps = CannBenchSteps(campaign, candidate)
        steps.auto_diagnose = False
        if (
            campaign.run_next(
                steps, require_confirmation=False, continue_after_target=True
            )
            != candidate
        ):
            raise RuntimeError(f"{name}: worker did not evaluate candidate {candidate}")
        row = next(row for row in campaign.candidates() if row["id"] == candidate)
    return row


def _record_variant_outcome(row, name, config, outcome):
    if _digest(Path(row["snapshot"])) != row["sha256"]:
        raise ValueError(f"{name}: stored candidate snapshot changed")
    if (
        row["state"] == "succeeded"
        and validate_success_report(Path(row["report"]), config) != row["score"]
    ):
        raise ValueError(f"{name}: reported score differs from CRC campaign")
    outcome[name] = {
        key: row[key] for key in ("id", "state", "score", "report", "error")
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--campaign", required=True, type=Path)
    parser.add_argument("--proposals", required=True, type=Path)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--variant", required=True, action="append")
    args = parser.parse_args()
    document, proposals, names = _selected_sources(args, parser)
    config = CampaignConfig.load(args.campaign)
    config.verify_sources()
    sources = _verify_proposal_sources(document, config, args, proposals, names)
    campaign = Campaign(
        args.root,
        replace(
            config,
            campaign_id=f"{config.campaign_id}-official-check",
            max_candidates=len(names),
            max_cycles=len(names),
        ),
    )
    outcome = {}
    for name in names:
        item = proposals[name]
        source = sources[name]
        row = _evaluate_variant(campaign, item, source, name)
        _record_variant_outcome(row, name, config, outcome)
    write_json_line(outcome, sys.stdout, indent=2)
    return 0 if all(row["state"] == "succeeded" for row in outcome.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
