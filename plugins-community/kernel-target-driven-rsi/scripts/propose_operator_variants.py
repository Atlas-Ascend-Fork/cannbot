#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Create source-pinned CRC alternatives from operator-supplied edit recipes."""

import sys

import argparse
from pathlib import Path, PurePosixPath
import re
import shutil

from operator_plan import read_json, write_json

from campaign_foundation.config import CampaignConfig
from campaign_foundation.operator_identity import operator_source_dir
from campaign_foundation.profiled_alternative import PROFILED_STAGES
from campaign_foundation.report import validate_success_report
from campaign_foundation.state import _digest
from cost_model.cli_output import write_json_line
from cost_model.profile import file_digest


def _matches_published_source(publication, source, report):
    if publication["status"] != "succeeded" or not source.is_dir():
        return False
    return not (
        _digest(source) != publication["source_sha256"]
        or file_digest(report) != publication["report_sha256"]
    )


def load_winner(path):
    publication = read_json(path)
    source = (path.resolve().parent / publication["source"]).resolve(strict=True)
    report = (path.resolve().parent / publication["report"]).resolve(strict=True)
    if not _matches_published_source(publication, source, report):
        raise ValueError("published winner or report failed its integrity check")
    return source, report, publication


def copy_candidate(source, target):
    shutil.copytree(
        source,
        target,
        ignore=shutil.ignore_patterns(
            "build",
            "dist",
            "*.so",
            "__pycache__",
            "*.pyc",
            ".pytest_cache",
            "*.egg-info",
            "implementation.json",
            "CONTRACT.md",
        ),
    )


def _is_exact_replacement(old, new, count, text):
    if not old or old == new:
        return False
    if type(count) is not int or count < 1:
        return False
    return text.count(old) == count


def anchored_replace(text, old, new, count=1):
    if not _is_exact_replacement(old, new, count, text):
        raise ValueError(
            f"expected {count} occurrences of a changing source anchor: {old!r}"
        )
    return text.replace(old, new)


def write_proposals(output, winner, source, publication, proposals, *, operator=None):
    document = {
        "baseline_source": str(source),
        "baseline_source_sha256": publication["source_sha256"],
        "proposals": proposals,
    }
    if winner is not None:
        document["winner_sha256"] = file_digest(winner)
    if operator is not None:
        document["operator"] = operator
    write_json(output / "proposals.json", document)
    write_json_line(document, sys.stdout, indent=2)


def plan_edits(source, operator, recipes_path):
    recipes = read_json(recipes_path)
    if recipes.get("operator", operator) != operator:
        raise ValueError("recipes name a different operator")
    native = operator_source_dir(source, operator)
    plans = []
    seen = set()
    for row in recipes["variants"]:
        name = row["id"]
        if (
            name in seen
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*", name)
            or name == "baseline"
        ):
            raise ValueError(f"invalid or duplicate variant ID {name!r}")
        seen.add(name)
        if "stage" in row and row["stage"] not in PROFILED_STAGES:
            raise ValueError(f"{name}: invalid stage {row['stage']!r}")
        changes = {}
        for edit in row["edits"]:
            relative = PurePosixPath(edit["path"])
            if relative.is_absolute() or ".." in relative.parts or "\\" in edit["path"]:
                raise ValueError(f"invalid source edit path {relative}")
            path = (source / relative).resolve(strict=True)
            if not path.is_file() or not path.is_relative_to(native):
                raise ValueError(
                    f"source edit is outside the {operator} operator: {relative}"
                )
            text = (
                changes[relative]
                if relative in changes
                else path.read_text(encoding="utf-8")
            )
            changes[relative] = anchored_replace(
                text, edit["from"], edit["to"], edit.get("count", 1)
            )
        changes = {
            path: text
            for path, text in changes.items()
            if (source / path).read_text(encoding="utf-8") != text
        }
        if not changes or not row["expected_mechanism"].strip():
            raise ValueError(f"{name}: require actual edits and an expected mechanism")
        topology = (recipes_path.resolve().parent / row["topology"]).resolve(
            strict=True
        )
        plans.append((row, topology, changes))
    if not plans:
        raise ValueError("supply at least one operator edit recipe")
    return plans


def _proposal_source(args, parser, config):
    if args.winner:
        if args.baseline_sha256:
            parser.error("--baseline-sha256 is for --baseline-source")
        source, report, publication = load_winner(args.winner)
        if validate_success_report(report, config) != publication["official_score"]:
            raise ValueError(
                "published winner score differs from the pinned official report"
            )
    else:
        source = args.baseline_source.resolve(strict=True)
        if not source.is_dir() or _digest(source) != args.baseline_sha256:
            raise ValueError("fresh baseline source differs from --baseline-sha256")
        publication = {"source_sha256": args.baseline_sha256}
    return source, publication


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("campaign", "recipes", "output"):
        parser.add_argument(f"--{arg}", required=True, type=Path)
    origin = parser.add_mutually_exclusive_group(required=True)
    origin.add_argument("--winner", type=Path)
    origin.add_argument("--baseline-source", type=Path)
    parser.add_argument(
        "--baseline-sha256", help="pinned CRC tree digest of a fresh baseline"
    )
    args = parser.parse_args()
    config = CampaignConfig.load(args.campaign)
    config.verify_sources()
    source, publication = _proposal_source(args, parser, config)
    if args.output.resolve().is_relative_to(source):
        raise ValueError("proposals must be outside the pinned source snapshot")
    plans = plan_edits(source, config.operator, args.recipes)
    args.output.mkdir()
    proposals = []
    for row, topology, changes in plans:
        target = args.output / row["id"]
        copy_candidate(source, target)
        for path, text in changes.items():
            (target / path).write_text(text, encoding="utf-8")
        proposals.append(
            {
                "id": row["id"],
                "source": str(target.resolve()),
                "source_sha256": _digest(target),
                "expected_mechanism": row["expected_mechanism"],
                "changed_files": [path.as_posix() for path in changes],
                "topology": str(topology),
                "topology_sha256": file_digest(topology),
                "source_checks": row.get("source_checks", []),
                **({"stage": row["stage"]} if "stage" in row else {}),
            }
        )
    write_proposals(
        args.output,
        args.winner,
        source,
        publication,
        proposals,
        operator=config.operator,
    )


if __name__ == "__main__":
    main()
