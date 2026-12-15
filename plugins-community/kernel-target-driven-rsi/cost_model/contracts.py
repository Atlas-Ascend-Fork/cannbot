# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Compare generated idea contracts against one sealed CRC campaign."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from cost_model.bench import read_cases
from cost_model.cli import (
    add_pointwise_options, add_projection_options, plan_profile, pointwise_option, read_plan_case,
)
from cost_model.cli_output import write_json_line
from cost_model.evaluate import CostModel, Evaluation, PlanCostModel
from cost_model.plan import GraphPlan, OperatorPlan
from cost_model.profile import digest, file_digest
from cost_model.residual import ResidualModel
from cost_model.residual import features as residual_features
from cost_model.standalone import case_definitions, score_anchors_ns, validate_projection_platform

SCHEMA = "crc-idea-contracts-v1"
SELECTED_SCHEMA = "crc-selected-idea-contract-v1"
REFERENCE = "reference"


@dataclass(frozen=True)
class Campaign:
    identity: dict
    case_ids: tuple[str, ...]
    rows: tuple
    config_sha256: str
    task_hashes: dict[str, str]
    cases_path: Path
    score_anchors_ns: dict[str, tuple[float, float]] | None = None
    projection_310p3_platform: Path | None = None


def _read_inline_campaign(cases_path, data, config, campaign_path):
    if cases_path is not None:
        raise ValueError("standalone campaigns define cases inline")
    indexed = case_definitions(data["cases"])
    platform = data.get("projection_310p3_platform")
    validate_projection_platform(platform, data["soc"], data.get("dsl", "ascend-c"))
    if platform is not None:
        platform = (campaign_path.resolve().parent / platform).resolve()
    identity = {
        key: data[key]
        for key in ("operator", "soc", "cann_version", "evaluation_backend")
    }
    identity.update(
        case_manifest_sha256=digest(data["cases"]),
        contract_sha256=digest([data["description"], data["adapter_sha256"]]),
    )
    return Campaign(
        identity,
        tuple(indexed),
        tuple(
            (case["input_shape"], case["dtype"], case.get("attrs", {}))
            for case in indexed.values()
        ),
        sha256(config).hexdigest(),
        {"adapter": data["adapter_sha256"]},
        campaign_path,
        score_anchors_ns(data["cases"]),
        platform,
    )


def _read_sealed_cases(data, path, identity):
    case_ids = tuple(data["case_ids"])
    rows = {}
    for operator, case, shapes, dtypes, attrs in read_cases(path):
        if not case or operator.casefold() != identity["operator"].casefold():
            raise ValueError("case operator or ID differs from the sealed CRC campaign")
        name = f"{identity['rel_path']}_{case}"
        if name in rows:
            raise ValueError(f"duplicate case {name}")
        rows[name] = shapes, dtypes, attrs
    if (
        not case_ids
        or len(set(case_ids)) != len(case_ids)
        or set(rows) != set(case_ids)
    ):
        raise ValueError("campaign must enumerate all case IDs of its sealed manifest")
    return case_ids, rows


def read_campaign(campaign_path: Path, cases_path: Path | None = None) -> Campaign:
    config = campaign_path.read_bytes()
    data = json.loads(config)
    if data.get("evaluation_backend") == "standalone":
        return _read_inline_campaign(cases_path, data, config, campaign_path)
    if data.get("evaluation_backend", "cannbench") != "cannbench":
        raise ValueError("unknown evaluation_backend")
    identity = {
        key: data[key]
        for key in ("operator", "rel_path", "bench_commit", "soc", "cann_version")
    }
    rel = Path(identity["rel_path"])
    if rel.is_absolute() or ".." in rel.parts:
        raise ValueError("invalid CRC task path")
    path = (
        cases_path
        if cases_path is not None
        else Path(data["bench_checkout"]) / "tasks" / rel / "cases.csv"
    )
    identity["case_manifest_sha256"] = data["task_hashes"]["cases.csv"]
    identity["contract_sha256"] = data["task_hashes"]["proto.yaml"]
    if file_digest(path) != identity["case_manifest_sha256"]:
        raise ValueError("cases.csv checksum differs from the sealed CRC campaign")
    case_ids, rows = _read_sealed_cases(data, path, identity)
    return Campaign(
        identity,
        case_ids,
        tuple(rows[name] for name in case_ids),
        sha256(config).hexdigest(),
        data["task_hashes"],
        path,
    )


@dataclass(frozen=True)
class Contracts:
    identity: dict
    reference: OperatorPlan
    ideas: tuple[OperatorPlan, ...]
    descriptions: dict
    source: dict
    sha256: str


@dataclass(frozen=True)
class ContractEvaluation:
    identity: dict
    contracts_sha256: str
    source: dict
    reference_id: str
    selected_idea_id: str | None
    modeled_leader_id: str | None
    selection_status: str
    selection_policy: str
    descriptions: dict
    deltas_vs_reference_ns: dict[str, dict[str, float | None]]
    evaluation: Evaluation
    overlap_sensitive_against: tuple[str, ...] = ()


def _indexed_cases(cases, expected, label, signatures):
    if not isinstance(cases, list):
        raise ValueError(f"{label}: cases must be a list")
    indexed = {case["name"]: case for case in cases}
    if len(indexed) != len(cases) or set(indexed) != set(expected):
        raise ValueError(f"{label}: case IDs differ from declared scope")
    plans = {name: read_plan_case(raw) for name, raw in indexed.items()}
    for name, plan in plans.items():
        if not isinstance(plan, GraphPlan):
            continue
        shapes, dtypes = signatures[name]
        specs = []
        for tensor in plan.graph.inputs.values():
            shape = [
                plan.case.dimensions.get(d) if isinstance(d, str) else d
                for d in tensor.shape
            ]
            dtype = plan.case.dtypes.get(tensor.dtype, tensor.dtype)
            specs.append((shape, dtype))
        if specs != list(zip(shapes, dtypes, strict=True)):
            raise ValueError(
                f"{label}/{name}: graph input shapes or dtypes differ from the sealed case"
            )
    return plans


def _is_new_variant_name(key, descriptions):
    if not isinstance(key, str) or not key.strip():
        return False
    return not (key == REFERENCE or key in descriptions)


def _has_unique_known_cases(affected, case_ids):
    if not isinstance(affected, list) or not affected:
        return False
    return set(affected) <= set(case_ids) and len(affected) == len(set(affected))


def parse_contracts(data, campaign: Campaign) -> Contracts:
    if data["schema"] != SCHEMA or data["identity"] != campaign.identity:
        raise ValueError(
            "contract schema or task identity differs from the sealed CRC campaign"
        )
    case_ids = campaign.case_ids
    signatures = {
        name: (shapes, dtypes)
        for name, (shapes, dtypes, _) in zip(case_ids, campaign.rows, strict=True)
    }
    reference = _indexed_cases(data["reference"], case_ids, REFERENCE, signatures)
    descriptions = {}
    plans = []
    for idea in data["ideas"]:
        key, title = idea["id"], idea["title"]
        if not _is_new_variant_name(key, descriptions):
            raise ValueError(f"duplicate, reserved or invalid idea ID {key!r}")
        if not isinstance(title, str) or not title.strip():
            raise ValueError(f"{key}: missing idea title")
        affected = idea["affected_case_ids"]
        if not _has_unique_known_cases(affected, case_ids):
            raise ValueError(
                f"{key}: affected_case_ids must list distinct campaign cases"
            )
        changed = _indexed_cases(idea["cases"], affected, key, signatures)
        descriptions[key] = {
            "title": title,
            "affected_case_ids": affected,
            "expected_mechanism": idea.get("expected_mechanism", ""),
            "source": idea.get("source", {}),
        }
        plans.append(
            OperatorPlan(
                key, tuple(changed.get(name, reference[name]) for name in case_ids)
            )
        )
    if not plans:
        raise ValueError("provide at least one idea contract")
    return Contracts(
        campaign.identity,
        OperatorPlan(REFERENCE, tuple(reference[name] for name in case_ids)),
        tuple(plans),
        descriptions,
        data.get("source", {}),
        digest(data),
    )


def _official_contenders(complete, leader_lower):
    for variant in complete[1:]:
        if not (
            variant.official_score_range is None
            or variant.official_score_range[1] >= leader_lower
        ):
            continue
        yield variant.name


def _timing_contenders(complete, leader_upper):
    for variant in complete[1:]:
        if not (
            variant.overlap_score_range_ns is not None
            and variant.overlap_score_range_ns[0] <= leader_upper
        ):
            continue
        yield variant.name


def _identify_model_leader(evaluation, objective):
    complete = [
        variant for variant in evaluation.variants if objective(variant) is not None
    ]
    leader = complete[0].name if complete else None
    if len(complete) > 1 and objective(complete[0]) == objective(complete[1]):
        leader = None
    reference = next(v for v in evaluation.variants if v.name == REFERENCE)
    return complete, leader, reference


def _select_model_leader(
    evaluation, complete, objective, reference, model_only, leader
):
    # An invalid variant can be ruled out. An unsupported or unpriced
    # variant may be faster, so model-only selection still requires coverage.
    feasible = [
        variant
        for variant in evaluation.variants
        if not any(case.status == "rejected" for case in variant.cases)
    ]
    fully_compared = len(complete) == len(feasible) and objective(reference) is not None
    policy = "model_only" if model_only else "calibrated"
    can_select = (
        fully_compared
        and leader is not None
        and (model_only or evaluation.status == "ranked")
    )
    if not can_select:
        status, selected = "ranking uncertain", None
    elif leader == REFERENCE:
        status, selected = "retain reference", None
    else:
        status, selected = (
            ("selected by cost model" if model_only else "selected"),
            leader,
        )
    return policy, status, selected


def _case_timing_deltas(reference, evaluation):
    deltas = {
        variant.name: {
            trial.name: trial.time_ns - base.time_ns
            if trial.time_ns is not None and base.time_ns is not None
            else None
            for base, trial in zip(reference.cases, variant.cases, strict=True)
        }
        for variant in evaluation.variants
        if variant.name != REFERENCE
    }
    return deltas


def _rank_sensitive_contenders(leader, score_anchors, complete):
    sensitive = ()
    if (
        leader is not None
        and score_anchors is not None
        and complete[0].official_score_range is not None
    ):
        leader_lower, _ = complete[0].official_score_range
        sensitive = tuple(_official_contenders(complete, leader_lower))
    elif leader is not None and complete[0].overlap_score_range_ns is not None:
        _, leader_upper = complete[0].overlap_score_range_ns
        sensitive = tuple(_timing_contenders(complete, leader_upper))
    return sensitive


def evaluate_contracts(
    model: PlanCostModel,
    contracts: Contracts,
    *,
    model_only: bool = False,
    case_scales: dict[str, float] | None = None,
    score_anchors=None,
) -> ContractEvaluation:
    evaluation = model.evaluate_plans(
        (contracts.reference, *contracts.ideas),
        device_id=contracts.identity["soc"],
        case_scales=case_scales,
        score_anchors=score_anchors,
    )

    def objective(variant):
        return (
            variant.predicted_official_score
            if score_anchors is not None
            else variant.score_ns
        )

    complete, leader, reference = _identify_model_leader(evaluation, objective)
    policy, status, selected = _select_model_leader(
        evaluation, complete, objective, reference, model_only, leader
    )
    deltas = _case_timing_deltas(reference, evaluation)
    sensitive = _rank_sensitive_contenders(leader, score_anchors, complete)
    return ContractEvaluation(
        contracts.identity,
        contracts.sha256,
        contracts.source,
        REFERENCE,
        selected,
        leader,
        status,
        policy,
        contracts.descriptions,
        deltas,
        evaluation,
        sensitive,
    )


def _case_classes(winner, estimates):
    classes = {}
    for plan, estimate in zip(winner.cases, estimates, strict=True):
        if isinstance(plan, GraphPlan):
            features = {
                "kind": "graph",
                "tile_elements": plan.tile_elements,
                "slots": plan.slots,
                "core_limit": plan.core_limit,
                "tail_policy": plan.tail_policy,
                "spill": plan.spill,
                "fp32_scratch_buffers": plan.fp32_scratch_buffers,
                "buffer_policy": plan.buffer_policy,
                "storage": plan.storage,
                "min_elements_per_core": plan.min_elements_per_core,
                "input_dtypes": [
                    plan.case.dtypes.get(spec.dtype, spec.dtype)
                    for spec in plan.graph.inputs.values()
                ],
                "operations": [node.op for node in plan.graph.nodes],
            }
        else:
            features = {"kind": "explicit", "case_id": plan.name}
        entry = classes.setdefault(
            digest(features), {"features": features, "case_ids": [], "peak_ub_bytes": 0}
        )
        entry["case_ids"].append(plan.name)
        entry["peak_ub_bytes"] = max(entry["peak_ub_bytes"], estimate.peak_ub_bytes)
    return list(classes.values())


def case_descriptions(case_ids, campaign):
    items = []
    for name, (shapes, dtypes, attrs) in zip(case_ids, campaign.rows, strict=True):
        items.append(
            {
                "name": name,
                "input_shapes": shapes,
                "input_dtypes": dtypes,
                "attrs": attrs,
            }
        )
    return items


def _can_compare_estimates(winner, case_ids, estimate):
    if (
        tuple((case.name for case in winner.cases)) != case_ids
        or tuple((case.name for case in estimate.cases)) != case_ids
    ):
        return False
    return not (
        estimate.score_ns is None
        or any((case.status != "estimated" for case in estimate.cases))
    )


def _case_prediction(case, result):
    return {
        "name": case.name,
        "device_time_ns": case.time_ns,
        "raw_device_time_ns": case.raw_time_ns
        if case.raw_time_ns is not None
        else case.time_ns,
        "reference_time_scale": case.reference_time_scale,
        "raw_execution_ns": case.execution_ns,
        "analytic_time_ns": case.analytic_time_ns,
        "timing_source": case.timing_source,
        "residual_features": asdict(query)
        if (
            query := residual_features(
                result.evaluation.device_id,
                result.evaluation.profile_fingerprint,
                case,
            )
        )
        else None,
        "timing_scope": case.timing_scope,
        "raw_startup_ns": case.startup_ns,
        "phase_resources": case.phase_resources,
        "physical_lower_bound_ns": case.physical_lower_bound_ns,
        "time_basis": "reference_scaled"
        if case.raw_time_ns is not None
        else "raw_model",
        "peak_ub_bytes": case.peak_ub_bytes,
        "used_cores": case.used_cores,
        "gm_traffic_bytes": case.gm_traffic_bytes,
        "dominant_pipes": case.dominant_pipes,
        "overlap_range_ns": case.overlap_range_ns,
        "tail_start_element": case.tail_start_element,
        "tail_rollback_elements": case.tail_rollback_elements,
        "tail_recomputed_elements": case.tail_recomputed_elements,
        "reasons": case.reasons,
        **(
            {"peak_local_memory_bytes": case.peak_local_memory_bytes}
            if case.peak_local_memory_bytes
            else {}
        ),
    }


def _selection_summary(result, estimate):
    return {
        "status": result.selection_status,
        "policy": result.selection_policy,
        "ranking_status": result.evaluation.status,
        "ranking_reasons": result.evaluation.reasons,
        "criterion": result.evaluation.criterion,
        "score_ns": estimate.score_ns,
        "predicted_official_score": estimate.predicted_official_score,
        "official_score_range": estimate.official_score_range,
        "overlap_score_range_ns": estimate.overlap_score_range_ns,
        "overlap_sensitive_against": result.overlap_sensitive_against,
        "profile_fingerprint": result.evaluation.profile_fingerprint,
        "target_soc": result.evaluation.device_id,
        "modeled_soc": result.evaluation.modeled_soc,
        "predictions": [_case_prediction(case, result) for case in estimate.cases],
    }


def selected_contract(
    campaign: Campaign, contracts: Contracts, result: ContractEvaluation
) -> dict:
    """Materialize the complete winning plan for the CRC implement role."""
    selected = result.selected_idea_id
    if selected is None:
        raise ValueError(f"no idea selected ({result.selection_status})")
    if (
        campaign.identity != contracts.identity
        or result.identity != contracts.identity
        or result.contracts_sha256 != contracts.sha256
    ):
        raise ValueError(
            "selection does not belong to this campaign and contract batch"
        )
    winner = next(plan for plan in contracts.ideas if plan.name == selected)
    estimate = next(
        variant for variant in result.evaluation.variants if variant.name == selected
    )
    case_ids = campaign.case_ids
    if not _can_compare_estimates(winner, case_ids, estimate):
        raise ValueError("selected idea does not have a complete evaluated plan")

    return {
        "schema": SELECTED_SCHEMA,
        "identity": {
            **campaign.identity,
            "campaign_config_sha256": campaign.config_sha256,
            "task_hashes": campaign.task_hashes,
            "contracts_sha256": contracts.sha256,
        },
        "idea": {"id": selected, **contracts.descriptions[selected]},
        "source": contracts.source,
        "cases": case_descriptions(case_ids, campaign),
        "case_classes": _case_classes(winner, estimate.cases),
        "plan": {
            "schema": "device-execution-plan-v1",
            "case_ids": list(case_ids),
            "variants": [asdict(winner)],
        },
        "selection": _selection_summary(result, estimate),
    }


def write_selected_contract(path: Path, document: dict) -> None:
    payload = json.dumps(document, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    staged = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as stream:
            staged = Path(stream.name)
            stream.write(payload)
        staged.replace(path)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


def _contract_arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--campaign", type=Path, required=True)
    parser.add_argument(
        "--cases", type=Path, help="override path to the sealed cases.csv"
    )
    parser.add_argument("--contracts", type=Path, required=True)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--residual-model", type=Path)
    add_pointwise_options(parser)
    add_projection_options(parser)
    parser.add_argument(
        "--model-only",
        action="store_true",
        help="select the unique minimum fully covered modeled score",
    )
    parser.add_argument(
        "--selected-contract-out",
        type=Path,
        help="write the selected idea as a standalone CRC implement input",
    )
    args = parser.parse_args()
    return parser, args


def _check_output_path(args, campaign, projection):
    inputs = (args.campaign, args.contracts, args.profile, campaign.cases_path)
    if projection is not None:
        platform = args.project_to_310p3 or campaign.projection_310p3_platform
        inputs += tuple(
            platform / f"{projection[name]}.ini"
            for name in ("source_soc", "target_soc")
        )
        if args.project_to_310p3 is None:
            from cost_model.projection import WARM_DMA_SERVICE

            inputs += (WARM_DMA_SERVICE,)
        elif args.projection_dma_service is not None:
            inputs += (args.projection_dma_service,)
    if args.residual_model:
        inputs += (args.residual_model,)
    if args.pointwise_model:
        inputs += (args.pointwise_model,)
    output = args.selected_contract_out
    if output.resolve() in {path.resolve() for path in inputs}:
        raise ValueError(
            "selected contract output must differ from input paths"
        )


def main():
    parser, args = _contract_arguments()
    try:
        campaign = read_campaign(args.campaign, args.cases)
        docs = json.loads(args.contracts.read_text(encoding="utf-8"))
        contracts = parse_contracts(docs, campaign)
        profile, projection = plan_profile(
            args, (contracts.reference, *contracts.ideas),
            campaign_platform=campaign.projection_310p3_platform,
        )
        model = CostModel(
            profile,
            residual_model=ResidualModel.load(args.residual_model),
            pointwise_model=pointwise_option(args),
        )
        result = evaluate_contracts(
            model,
            contracts,
            model_only=args.model_only,
            score_anchors=campaign.score_anchors_ns,
        )
        if args.selected_contract_out is not None:
            _check_output_path(args, campaign, projection)
            selected = selected_contract(campaign, contracts, result)
            if projection is not None:
                selected["selection"]["projection"] = projection
            write_selected_contract(args.selected_contract_out, selected)
    except (ValueError, KeyError, OSError, TypeError, csv.Error) as exc:
        parser.exit(2, f"contract evaluation failed: {exc}\n")
    document = asdict(result)
    if projection is not None:
        document["projection"] = projection
    write_json_line(document, sys.stdout, indent=2, ensure_ascii=False, allow_nan=False)


if __name__ == "__main__":
    main()
