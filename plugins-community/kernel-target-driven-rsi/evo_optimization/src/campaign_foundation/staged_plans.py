# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Condition each CostModel comparison on the winning plan of the preceding stage."""

from dataclasses import asdict, replace
from math import isfinite

from cost_model.contracts import (
    case_descriptions,
    REFERENCE,
    SCHEMA,
    evaluate_contracts,
    parse_contracts,
    selected_contract,
)
from cost_model.graph import specialize
from cost_model.plan import CasePlan, GraphPlan, OperatorPlan
from cost_model.profile import digest
from cost_model.scoring import official_score
from cost_model.selection import measurement_queue

from .cost_models import DEFAULT_COST_MODEL


STAGE_FIELDS = {
    "math": {"graph", "case"},
    "dataflow": {"slots", "spill", "storage", "fp32_scratch_buffers", "buffer_policy"},
    "tiling": {"tile_elements", "core_limit", "tail_policy", "min_elements_per_core"},
}

STAGE_GUIDANCE = {
    "math": (
        "Explore algebraic simplification, identity "
        "operations, cast placement, and equivalent "
        "fusion or decomposition. Preserve special values "
        "and numerical tolerances."
    ),
    "dataflow": (
        "Explore one or two buffering slots, work-buffer "
        "reuse, and spilling. Match the concrete reserved "
        "buffers: use exp_fixed for fixed Exp queues/scratch, "
        "not graph_liveness unless the implementation "
        "actually reuses those allocations. Two slots "
        "alone do not establish runtime overlap. Inspect "
        "overlap sensitivity and peak UB."
    ),
    "tiling": (
        "Explore tile length, aligned or rollback tails, "
        "and core partitioning. Account for alignment, "
        "repeated tail work, and the full weighted case "
        "set."
    ),
}

ARCHITECTURE = "architecture"
ARCHITECTURE_FIELDS = {"graph"} | STAGE_FIELDS["dataflow"]
ARCHITECTURE_GUIDANCE = (
    "Propose one coherent change to the algorithm or dataflow that addresses the "
    "observed search limit. Include any coupled tiling changes it requires. "
    "Explain why tuning the current design cannot achieve the expected effect "
    "and how to falsify the proposed mechanism. Return no idea if evidence is insufficient."
)


def _output_types(plan):
    types = specialize(plan.graph, plan.case).types
    return tuple(types[name] for name in plan.graph.outputs)


def read_reference(data, identity):
    if data.get("schema") != SCHEMA or data.get("identity") != identity.identity:
        raise ValueError(
            "reference requires a crc-idea-contracts-v1 bundle for the sealed task"
        )
    if not data["reference"]:
        # No-plan reference (code_first target): there is no execution plan to
        # validate, so return an empty plan shell.
        return OperatorPlan(REFERENCE, ())
    # Run the same signature checks used for generated ideas.
    sample = data["reference"]
    bundle = {
        **data,
        "ideas": [
            {
                "id": "reference-check",
                "title": "Reference validation",
                "affected_case_ids": list(identity.case_ids),
                "cases": sample,
            }
        ],
    }
    reference = parse_contracts(bundle, identity).reference
    for case in reference.cases:
        if isinstance(case, CasePlan) and (not case.phases or case.unsupported_reason):
            raise ValueError(
                f"{case.name}: reference needs a complete explicit execution plan"
            )
    return reference


def _execution_changes(base, trial):
    """Recognize resource-only edits to explicit plans for restricted stages."""

    def normalize(plan, fields):
        return tuple(
            replace(
                phase,
                groups=tuple(replace(group, **fields) for group in phase.groups),
                launch_blocks=1
                if "cores" in fields and phase.launch_blocks is not None
                else phase.launch_blocks,
            )
            for phase in plan.phases
        )

    if normalize(base, {"cores": 1, "tiles_per_core": 1}) == normalize(
        trial, {"cores": 1, "tiles_per_core": 1}
    ):
        return "tiling"
    if normalize(base, {"slots": 1}) == normalize(trial, {"slots": 1}):
        return "dataflow"
    return "phases"


def _check_graph_changes(base, trial, changed, stage, restrict_stage_changes, idea):
    fields = {
        name
        for name in GraphPlan.__dataclass_fields__
        if getattr(base, name) != getattr(trial, name)
    }
    changed.update(fields)
    if (
        stage != ARCHITECTURE
        and restrict_stage_changes
        and fields - STAGE_FIELDS[stage]
    ):
        raise ValueError(f"{idea.name}/{base.name}: changes outside the {stage} stage")
    if fields & {"graph", "case"}:
        if (
            replace(trial.case, attrs=base.case.attrs) != base.case
            or (trial.graph.inputs != base.graph.inputs)
            or _output_types(trial) != _output_types(base)
        ):
            raise ValueError(
                f"{idea.name}/{base.name}: math changed case metadata or the tensor interface"
            )


def _check_changes(stage, reference, idea, *, restrict_stage_changes=False):
    changed = set()
    for base, trial in zip(reference.cases, idea.cases, strict=True):
        if trial == base:
            continue
        if type(trial) is not type(base):
            raise ValueError(f"{idea.name}/{base.name}: plan representation changed")
        if isinstance(trial, CasePlan):
            if (
                not trial.phases
                or trial.unsupported_reason
                or trial.weight != base.weight
            ):
                raise ValueError(
                    f"{idea.name}/{base.name}: explicit plan changed weight or lost coverage"
                )
            kind = _execution_changes(base, trial)
            if restrict_stage_changes and stage != ARCHITECTURE and kind != stage:
                raise ValueError(
                    f"{idea.name}/{base.name}: changes outside the {stage} stage"
                )
            changed.add(kind if kind != "phases" else "graph")
            continue
        _check_graph_changes(base, trial, changed, stage, restrict_stage_changes, idea)
    if not changed:
        raise ValueError(f"{idea.name}: identical to the stage reference")
    if stage == ARCHITECTURE and not changed & (ARCHITECTURE_FIELDS | {"dataflow"}):
        raise ValueError(
            f"{idea.name}: architecture must change the algorithm or dataflow"
        )


def _stage_bundle(
    reference,
    identity,
    stage,
    cost_model_name,
    ub_capacity_fraction,
    profile_ub_bytes,
    model,
):
    case_documents = [asdict(case) for case in reference.cases]
    bundle = {
        "schema": SCHEMA,
        "identity": identity.identity,
        "reference": case_documents,
        "source": {
            "stage": stage,
            "cost_model": cost_model_name,
            "ub_capacity_fraction_applied": ub_capacity_fraction,
            "profile_ub_bytes": profile_ub_bytes or model.profile.device.ub_bytes,
            "ub_limit_bytes": model.profile.device.ub_bytes,
            "ub_limit_is_usable": True,
            "ub_instruction": "ub_limit_bytes is already reduced and aligned; do not apply a capacity fraction again.",
        },
    }
    return bundle


def _admit_stage_ideas(
    reference, ideas, bundle, identity, stage, restrict_stage_changes, projection, device
):
    accepted = []
    seen = set()
    plans = [reference.cases]
    rejected = []
    for idea in ideas:
        try:
            parsed = parse_contracts({**bundle, "ideas": [idea]}, identity).ideas[0]
            if projection is not None:
                from cost_model.projection import check_projection_plans

                check_projection_plans(
                    (parsed,), dma_elements=projection["dma_service"]["transfer_bytes"] // 4,
                    alignment=device.dma_alignment_bytes,
                )
            _check_changes(
                stage, reference, parsed, restrict_stage_changes=restrict_stage_changes
            )
            if parsed.name in seen or parsed.cases in plans:
                raise ValueError(f"{parsed.name}: duplicate idea ID or plan")
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
            rejected.append({"idea": idea, "reason": str(exc)})
            continue
        seen.add(parsed.name)
        plans.append(parsed.cases)
        accepted.append(idea)
    return accepted, rejected


def _queue_stage_measurements(result, measured_plans, contracts, limit):
    measured = {result.reference_id}
    if measured_plans is not None:
        measured.update(
            idea.name
            for idea in contracts.ideas
            if plan_fingerprint(idea) in measured_plans
        )
    queue = measurement_queue(
        result.evaluation,
        limit,
        measured,
        prior_measurements=max(0, len(measured_plans or ()) - 1),
    )
    return queue


def _unpriced_stage_variants(result, score_anchors):
    incomplete = []
    for variant in result.evaluation.variants:
        if any(case.status == "rejected" for case in variant.cases):
            continue
        objective = (
            variant.predicted_official_score
            if score_anchors is not None
            else variant.score_ns
        )
        if objective is None:
            incomplete.append(variant)
    return incomplete


def _score_outside_domain(variant, anchors):
    if variant.score_ns is None or any(c.status != "estimated" for c in variant.cases):
        return False
    times = {case.name: case.time_ns for case in variant.cases}
    return all(t is not None and isfinite(t) and t > 0 for t in times.values()) and (
        official_score(times, anchors) is None
    )


def _missing_stage_primitives(queue, incomplete):
    order = {row["candidate"]: i for i, row in enumerate(queue)}
    requests = {}
    for variant in sorted(incomplete, key=lambda v: order.get(v.name, len(queue))):
        for case in variant.cases:
            requests.update(
                dict.fromkeys(
                    use.primitive for use in case.costs if use.cost.ns is None
                )
            )
    return requests


def _rank_stage_evidence(
    result, measured_plans, contracts, limit, evidence, score_anchors, identity
):
    queue = _queue_stage_measurements(result, measured_plans, contracts, limit)
    evidence["measurement_queue"] = queue
    incomplete = _unpriced_stage_variants(result, score_anchors)
    # Spend the primitive-recovery budget in candidate priority order.
    requests = _missing_stage_primitives(queue, incomplete)
    evidence["measurement_requests"] = [asdict(key) for key in requests]
    if measured_plans is not None:
        chosen = queue[0]["candidate"] if queue and not incomplete else None
        status = (
            "selected for measurement" if chosen else "no unmeasured complete candidate"
        )
        result = replace(
            result,
            selected_idea_id=chosen,
            selection_status=status,
            selection_policy="measurement",
        )
    evidence["evaluation"] = asdict(result)
    evidence["status"] = (
        "incomplete_coverage" if incomplete else result.selection_status
    )
    contract = (
        selected_contract(identity, contracts, result)
        if result.selected_idea_id
        else None
    )
    return evidence, contract


def rank_stage(
    stage,
    ideas,
    limit,
    reference,
    identity,
    model,
    *,
    model_only,
    scales,
    ub_capacity_fraction,
    score_anchors=None,
    profile_ub_bytes=None,
    restrict_stage_changes=False,
    measured_plans=None,
    cost_model_name=DEFAULT_COST_MODEL,
    projection=None,
):
    if not isinstance(ideas, list) or len(ideas) > limit:
        raise ValueError(f"{stage} handoff must contain up to {limit} ideas")
    bundle = _stage_bundle(
        reference,
        identity,
        stage,
        cost_model_name,
        ub_capacity_fraction,
        profile_ub_bytes,
        model,
    )
    if projection is not None:
        bundle["source"]["projection_310p3"] = projection
    accepted, rejected = _admit_stage_ideas(
        reference, ideas, bundle, identity, stage, restrict_stage_changes,
        projection, model.profile.device,
    )
    bundle["ideas"] = accepted
    evidence = {
        "contracts": bundle,
        "rejected": rejected,
        "case_time_scales": scales,
        "status": "invalid_ideas" if rejected else "no_ideas",
    }
    if not accepted:
        return evidence, None
    contracts = parse_contracts(bundle, identity)
    result = evaluate_contracts(
        model,
        contracts,
        model_only=model_only,
        case_scales=scales,
        score_anchors=score_anchors,
    )
    # Compare the entire batch in one unit. Missing costs still require recovery.
    unpriced = _unpriced_stage_variants(result, score_anchors)
    if score_anchors is not None and unpriced and all(
        _score_outside_domain(variant, score_anchors) for variant in unpriced
    ):
        evidence["latency_fallback"] = {
            "reason": "official score undefined for complete timings",
            "variants": [variant.name for variant in unpriced],
        }
        score_anchors = None
        result = evaluate_contracts(
            model, contracts, model_only=model_only, case_scales=scales
        )
    return _rank_stage_evidence(
        result, measured_plans, contracts, limit, evidence, score_anchors, identity
    )


def _select_by_recommendation(proposal, candidates, campaign, measured_ns, anchors):
    recommended_id = proposal.get("recommended_idea_id")
    recommended = []
    if isinstance(recommended_id, str) and recommended_id.strip():
        recommended = [idea for idea in candidates if idea.get("id") == recommended_id]
    reason = proposal.get("selection_reason")
    if len(recommended) == 1 and isinstance(reason, str) and reason.strip():
        idea = recommended[0]
        basis = "agent_recommendation"
    elif len(candidates) == 1:
        idea = candidates[0]
        basis, reason = "only_idea", "Only one idea was proposed."
    else:
        headroom = {}
        for case in campaign.case_ids:
            score = official_score({case: measured_ns[case]}, {case: anchors[case]})
            if score is not None:
                headroom[case] = max(0.0, 100.0 - score) / len(campaign.case_ids)

        def affected_headroom(candidate):
            cases = candidate.get("affected_case_ids")
            if not isinstance(cases, list):
                return 0.0
            return sum(points for case, points in headroom.items() if case in cases)

        idea = max(candidates, key=affected_headroom)
        basis = "case_headroom"
        reason = (
            f"Highest total score headroom in the named cases "
            f"({affected_headroom(idea):.2f} points). Proposal order breaks ties."
        )
    return idea, basis, reason


def code_first_select(proposal, campaign, measured_ns, anchors):
    """Choose one idea for measurement using the stage recommendation or case headroom."""
    ideas = proposal.get("ideas")
    if ideas == []:
        return {"status": "no_ideas", "selection_policy": "code_first"}, None
    candidates = []
    if isinstance(ideas, list):
        candidates = [idea for idea in ideas if isinstance(idea, dict) and idea]
    if not candidates:
        return {
            "status": "invalid_ideas",
            "selection_policy": "code_first",
            "rejected": [
                {"reason": "expected an ideas array containing an idea object"}
            ],
        }, None

    idea, basis, reason = _select_by_recommendation(
        proposal, candidates, campaign, measured_ns, anchors
    )

    case_ids = campaign.case_ids
    selection = {
        "policy": "code_first",
        "status": "code_first_selected",
        "basis": basis,
        "reason": reason,
        "selected_idea_id": idea.get("id"),
    }
    evidence = {
        "status": selection["status"],
        "selection_policy": selection["policy"],
        "selected_idea_id": selection["selected_idea_id"],
        "selection_reason": reason,
        "rejected": [],
    }
    contract = {
        "schema": "crc-code-first-idea-v1",
        "idea": idea,
        "cases": case_descriptions(case_ids, campaign),
        "selection": selection,
    }
    return evidence, contract


def plan_fingerprint(plan):
    return digest([asdict(case) for case in plan.cases])


def plan_from_contract(document, identity):
    from cost_model.cli import parse_handoff

    return parse_handoff(document["plan"], identity.case_ids)[0]


def reference_timings(reference: OperatorPlan, model, soc):
    variant = model.evaluate_plans((reference,), device_id=soc).variants[0]
    if variant.score_ns is None:
        details = "; ".join(
            f"{case.name}: {case.status}"
            for case in variant.cases
            if case.status != "estimated"
        )
        raise ValueError(
            f"the reference plan needs complete costs for every open case ({details})"
        )
    return {case.name: case.time_ns for case in variant.cases}


def reference_scales(reference: OperatorPlan, model, soc, measured_ns):
    return timing_scales(reference_timings(reference, model, soc), measured_ns)


def timing_scales(modeled_ns, measured_ns):
    if modeled_ns.keys() != measured_ns.keys() or any(
        not isfinite(value) or value <= 0
        for timings in (modeled_ns, measured_ns)
        for value in timings.values()
    ):
        raise ValueError(
            "official timings and modeled reference must yield positive finite case scales"
        )
    scales = {name: measured_ns[name] / time_ns for name, time_ns in modeled_ns.items()}
    if any(not isfinite(value) or value <= 0 for value in scales.values()):
        raise ValueError("baseline calibration scales must be positive and finite")
    return scales
