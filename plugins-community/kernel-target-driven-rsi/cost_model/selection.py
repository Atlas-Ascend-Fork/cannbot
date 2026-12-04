# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Budgeted measurement order for an already ranked set of candidate plans."""

import json


def candidate_id(variant):
    if hasattr(variant, "name"):
        return variant.name
    key = (
        f"tile={variant.tile_elements},cores={variant.core_limit},"
        f"slots={variant.buffers},spill={int(variant.spill)}"
    )
    return key + (
        ",storage=" + json.dumps(variant.storage, sort_keys=True)
        if variant.storage
        else ""
    )


def _uncertain_primitives(v, evaluation):
    uncertain = set()
    for case in v.cases:
        uncertain.update(
            use.primitive
            for use in case.costs
            if _needs_measurement(use.cost, evaluation.device_id)
        )
    return uncertain


def _needs_measurement(cost, device_id):
    return cost.kind != "exact" or any(
        record.original_cycles is not None
        or (record.modeled_soc and record.modeled_soc != device_id)
        for record in cost.records
    )


def _eligible_candidates(evaluation, measured):
    candidates = {candidate_id(v): v for v in evaluation.variants}
    if measured - candidates.keys():
        raise ValueError("measured IDs must belong to this candidate set")
    eligible = {
        name: v
        for name, v in candidates.items()
        if all(c.status in {"estimated", "incomplete"} for c in v.cases)
    }
    return eligible


def _uncertain_contenders(remaining, bounds, eligible, leader_range, uncertain, seen):
    contenders = []
    for name in remaining:
        interval = bounds(eligible[name])
        if interval and leader_range and interval[0] > leader_range[1]:
            continue
        novelty = len(uncertain[name] - seen)
        width = interval[1] - interval[0] if interval else 0
        if novelty or width:
            contenders.append((name, novelty, width))
    return contenders


def measurement_queue(evaluation, budget, measured=(), *, prior_measurements=None):
    """Alternate predicted winners and contenders with untested cost assumptions."""
    if type(budget) is not int or budget < 0:
        raise ValueError("measurement budget must be a nonnegative integer")
    measured = set(measured)
    if prior_measurements is None:
        prior_measurements = len(measured)
    if type(prior_measurements) is not int or prior_measurements < 0:
        raise ValueError("prior measurement count must be a nonnegative integer")
    eligible = _eligible_candidates(evaluation, measured)
    official = evaluation.ranking_metric == "official_score"

    def objective(v):
        return v.predicted_official_score if official else v.score_ns

    def bounds(v):
        if official:
            interval = v.official_score_range
            return (-interval[1], -interval[0]) if interval else None
        return v.overlap_score_range_ns

    uncertain = {
        name: _uncertain_primitives(v, evaluation) for name, v in eligible.items()
    }
    seen = set().union(*(uncertain.get(name, set()) for name in measured))
    remaining = [name for name in eligible if name not in measured]
    leader = next((v for v in eligible.values() if objective(v) is not None), None)
    leader_range = bounds(leader) if leader else None
    result = []
    for turn in range(min(budget, len(remaining))):
        chosen = remaining[0]
        reason = (
            "predicted rank"
            if objective(eligible[chosen]) is not None
            else "unpriced candidate"
        )
        if (turn + prior_measurements) % 2 or leader is None:
            contenders = _uncertain_contenders(
                remaining, bounds, eligible, leader_range, uncertain, seen
            )
            if contenders:
                chosen, _, _ = max(contenders, key=lambda row: row[1:])
                reason = "untested cost signatures or overlap-sensitive ranking"
        result.append({"candidate": chosen, "reason": reason})
        remaining.remove(chosen)
        seen.update(uncertain[chosen])
    return result
