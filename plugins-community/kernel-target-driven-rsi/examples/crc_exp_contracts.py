# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Turn the archived CRC EXP ideas into pre-codegen CostModel contracts."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, replace
from pathlib import Path

from cost_model.bench import exp_workload
from cost_model.cli_output import write_json_line
from cost_model.contracts import SCHEMA, read_campaign
from cost_model.plan import CasePlan, GraphPlan
from cost_model.profile import file_digest

# Chosen for this analytical reference from the idea's stated "from" tile.
# Cases use one reference slot; pipeline and tiling ideas change it explicitly.
BASE_TILE = 4096
MIN_ELEMENTS_PER_CORE = 65536


def exp_graph_plan(name, row, core_limit, *, unit_scale=False, zero_shift=False):
    shapes, dtypes, attrs = row
    if len(shapes) != 1 or len(dtypes) != 1:
        raise ValueError(f"{name}: EXP fixture expects one typed input")
    graph, case = exp_workload(
        name,
        shapes[0],
        dtypes[0],
        attrs,
        omit_unit_scale=unit_scale,
        omit_zero_shift=zero_shift,
    )
    return GraphPlan(
        name,
        graph,
        case,
        BASE_TILE,
        core_limit=core_limit,
        tail_policy="rollback",
        fp32_scratch_buffers=2,
        buffer_policy="exp_fixed",
    )


def concrete_case(path, change, base, row):
    if path == "tiling.ub_factor.large" and change["from"] == base.tile_elements:
        return replace(base, tile_elements=change["to"])
    if (
        path == "arithmetic.scale_one"
        and change["to"] == "skip multiply when scale is exactly one"
    ):
        return exp_graph_plan(base.name, row, base.core_limit, unit_scale=True)
    if (
        path == "arithmetic.shift_zero"
        and change["to"] == "skip add when shift is exactly zero"
    ):
        return exp_graph_plan(base.name, row, base.core_limit, zero_shift=True)
    if (
        path == "pipeline.tile_schedule"
        and change["to"] == "overlap adjacent tiles with two in-flight queue slots"
    ):
        return replace(base, slots=2)
    if (
        path == "buffers.fp32_scratch_count"
        and change["from"] == 2
        and change["to"] == 1
    ):
        if base.fp32_scratch_buffers == 2:
            return replace(base, fp32_scratch_buffers=1)
        reason = "one-buffer scratch policy requires an FP32 EXP graph"
    elif (
        path == "tiling.core_partition"
        and change["to"]
        == "minimum elements per active core with aligned contiguous blocks"
    ):
        return replace(base, min_elements_per_core=MIN_ELEMENTS_PER_CORE)
    else:
        reason = f"no executable interpretation for CRC change {path!r}"
    return CasePlan(base.name, (), unsupported_reason=reason)


def _archive_ideas(archive, campaign, rows, reference):
    ideas = []
    for entry in archive["ideas"]:
        action = entry["action"]
        for field in (
            "operator",
            "contract_sha256",
            "bench_commit",
            "soc",
            "cann_version",
        ):
            if action[field] != campaign.identity[field]:
                raise ValueError(f"{entry['title']}: inconsistent CRC {field}")
        affected = entry["case_ids"]
        if (
            set(affected) != set(action["identity"]["case_ids"])
            or not set(affected) <= rows.keys()
        ):
            raise ValueError(f"{entry['title']}: inconsistent CRC affected cases")
        change = action["change"]
        variant = [
            asdict(concrete_case(change["path"], change, reference[name], rows[name]))
            for name in affected
        ]
        ideas.append(
            {
                "id": action["action_id"],
                "title": entry["title"],
                "affected_case_ids": affected,
                "expected_mechanism": action["expected_mechanism"],
                "cases": variant,
                "source": {"family_id": action["family_id"], "change": change},
            }
        )
    return ideas


def make_contracts(campaign_path, ideas_path, core_limit, cases_path=None):
    campaign = read_campaign(campaign_path, cases_path)
    archive = json.loads(ideas_path.read_text(encoding="utf-8"))
    if archive["operator"] != "Exp" or campaign.identity["operator"] != "Exp":
        raise ValueError("this example translates archived EXP ideas")
    if type(core_limit) is not int or core_limit <= 0:
        raise ValueError("reference core limit must be positive")
    rows = dict(zip(campaign.case_ids, campaign.rows, strict=True))
    reference = {
        name: exp_graph_plan(name, row, core_limit) for name, row in rows.items()
    }
    ideas = _archive_ideas(archive, campaign, rows, reference)
    return {
        "schema": SCHEMA,
        "identity": campaign.identity,
        "reference": [asdict(x) for x in reference.values()],
        "ideas": ideas,
        "source": {
            "idea_archive": str(ideas_path),
            "idea_archive_sha256": file_digest(ideas_path),
            "reference": {
                "tile_elements": BASE_TILE,
                "slots": 1,
                "core_limit": core_limit,
                "tail_policy": "rollback",
                "fp32_scratch_buffers": 2,
                "arithmetic": "FP32 affine then Exp, cast back as needed",
            },
            "concretization": {
                "minimum_elements_per_core": MIN_ELEMENTS_PER_CORE,
                "scratch": "single scratch aliases scalar steps, Exp writes output",
                "timing": "same cached vector instruction latency with full aliasing",
            },
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--campaign", type=Path, required=True)
    parser.add_argument("--ideas", type=Path, required=True)
    parser.add_argument("--cases", type=Path)
    parser.add_argument(
        "--cores",
        type=int,
        required=True,
        help="core limit assumed for the reference contract",
    )
    args = parser.parse_args()
    try:
        value = make_contracts(args.campaign, args.ideas, args.cores, args.cases)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(2, f"could not translate CRC ideas: {exc}\n")
    write_json_line(value, sys.stdout, indent=2, ensure_ascii=False, allow_nan=False)


if __name__ == "__main__":
    main()
