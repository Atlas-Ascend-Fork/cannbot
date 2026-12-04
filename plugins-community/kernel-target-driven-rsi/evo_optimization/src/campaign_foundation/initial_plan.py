# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Deterministic generator and validator for initial operator architectural plans.

Evaluates a discrete set of candidate architectures against all open task cases,
verifies Unified Buffer (UB) budgets, selects the Pareto-optimal plan prior to building,
and formats initial_operator_plan.json.
"""

import hashlib
import json
import math
from pathlib import Path
from typing import Any, Sequence

from .config import CampaignConfig
from .cost_model import (
    ArchitecturePlan,
    BufferSpec,
    CaseCostPrediction,
    NormalizedCase,
    PlatformParams,
    estimate_case_time,
    get_default_platform_params,
    normalize_case,
)


def default_candidate_architectures(operator: str) -> list[ArchitecturePlan]:
    """Discrete candidate architectures evaluated for initial operator baseline."""

    # Standard work buffers for Ascend C operators requiring intermediate float32 precision
    def make_work_buffers(tile: int) -> tuple[BufferSpec, ...]:
        return (
            BufferSpec("workA", tile, 4, slots=1),
            BufferSpec("workB", tile, 4, slots=1),
        )

    candidates = []
    layouts = (
        ("single", 1, (1024, 2048, 4096)),
        ("ping_pong", 2, (1024, 2048, 4096, 8192)),
    )
    for buffering, depth, tile_sizes in layouts:
        for tile in tile_sizes:
            candidates.append(
                ArchitecturePlan(
                    name=f"{buffering}_{tile}",
                    tile_size=tile,
                    buffering=buffering,
                    in_queue_depth=depth,
                    out_queue_depth=depth,
                    work_buffers=make_work_buffers(tile),
                    tail_strategy="data_copy_pad_aligned",
                    algorithm="direct_fp32_compute",
                )
            )
    return candidates


def _pinned_case_rows(rows, config):
    result = {}
    for item in rows:
        if item.get("operator") != config.operator:
            continue
        case_id = f"{config.rel_path}_{item.get('case_id')}"
        if case_id in config.case_ids:
            result[case_id] = item
    return result


def load_task_cases(config: CampaignConfig) -> list[NormalizedCase]:
    """Load and normalize task cases from pinned cases.yaml or cases.csv."""
    task_dir = Path(config.bench_checkout) / "tasks" / config.rel_path
    yaml_path = task_dir / "cases.yaml"
    csv_path = task_dir / "cases.csv"

    # Check for metadata anchors
    anchor_path = (
        Path(config.bench_checkout) / "tasks" / "metadata" / f"{config.soc}.json"
    )
    perf_metadata = None
    if anchor_path.is_file():
        try:
            perf_metadata = json.loads(anchor_path.read_text(encoding="utf-8")).get(
                "cases"
            )
        except Exception:
            perf_metadata = None

    raw_cases: dict[str, dict[str, Any]] = {}
    if yaml_path.is_file():
        try:
            import yaml

            content = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
            raw_cases = _pinned_case_rows(content.get("cases", []), config)
        except Exception:
            raw_cases = {}

    if not raw_cases and csv_path.is_file():
        import csv

        try:
            with csv_path.open(newline="", encoding="utf-8") as stream:
                raw_cases = _pinned_case_rows(csv.DictReader(stream), config)
        except Exception:
            raw_cases = {}

    # Ensure every open case ID from config has a record
    normalized_list = []
    for cid in config.case_ids:
        spec = raw_cases.get(cid, {})
        # If shape is not explicitly given, default to 1M elements for Level 1 benchmarks
        if not spec.get("input_shape") and not spec.get("shape"):
            spec["shape"] = [1048576]
        if not spec.get("dtype"):
            spec["dtype"] = "float16"
        normalized_list.append(normalize_case(spec, cid, perf_metadata))

    return normalized_list


def select_best_architecture(
    cases: Sequence[NormalizedCase],
    candidates: Sequence[ArchitecturePlan],
    platform: PlatformParams,
) -> tuple[ArchitecturePlan, list[CaseCostPrediction], list[dict[str, str]]]:
    """Deterministic Pareto selector that rejects invalid plans and ranks feasible ones."""
    rejected: list[dict[str, str]] = []
    feasible: list[tuple[ArchitecturePlan, list[CaseCostPrediction], float, float]] = []

    for arch in candidates:
        predictions: list[CaseCostPrediction] = []
        is_feasible = True
        rejection_reason = ""

        for case in cases:
            pred = estimate_case_time(case, arch, platform)
            if not pred.fits_ub:
                is_feasible = False
                rejection_reason = (
                    f"UB capacity exceeded for case {case.case_id} ({case.dtype}): "
                    f"peak_bytes {pred.peak_ub_bytes} > safe_limit {platform.ub_capacity_bytes}"
                )
                break
            predictions.append(pred)

        if not is_feasible:
            rejected.append({"name": arch.name, "reason": rejection_reason})
            continue

        # Aggregate total time across all cases
        total_time_low = sum(p.time_us_low for p in predictions)
        total_time_high = sum(p.time_us_high for p in predictions)

        feasible.append((arch, predictions, total_time_low, total_time_high))

    if not feasible:
        raise RuntimeError(
            "All candidate architectures were rejected by the cost model"
        )

    # Ranking rules:
    # 1. Prefer ping_pong double-buffering over single buffering if it fits comfortably
    # 2. Prefer larger tile sizes (up to 4096) to minimize launch and descriptor costs
    # 3. Minimize total_time_high (conservative upper-bound latency)
    def rank_key(
        item: tuple[ArchitecturePlan, list[CaseCostPrediction], float, float],
    ) -> tuple[Any, ...]:
        arch, _, _, total_high = item
        buffering_priority = 0 if arch.buffering == "ping_pong" else 1
        # Tile size preference: 4096 is optimal sweet spot on Ascend 910B; 8192 may increase latency for small cases
        tile_preference = -arch.tile_size
        return (buffering_priority, total_high, tile_preference, arch.name)

    feasible.sort(key=rank_key)
    best_arch, best_preds, _, _ = feasible[0]

    return best_arch, best_preds, rejected


def _classify_cases_by_dtype(cases):
    case_classes: list[dict[str, Any]] = []
    classes_by_dtype: dict[str, list[str]] = {}
    for case in cases:
        classes_by_dtype.setdefault(case.dtype, []).append(case.case_id)

    for dtype, cids in classes_by_dtype.items():
        case_classes.append(
            {
                "case_ids": cids,
                "features": {
                    "dtype": dtype,
                    "count": len(cids),
                },
            }
        )

    # Prepare buffer descriptions for plan
    return case_classes


def _describe_candidate_buffers(cases, chosen_arch):
    sample_dtype_bytes = cases[0].dtype_bytes if cases else 2
    buffers_json = [
        {
            "name": b.name,
            "elements": b.elements,
            "element_bytes": b.element_bytes,
            "slots": b.slots,
        }
        for b in chosen_arch.buffers_for_dtype(sample_dtype_bytes)
    ]

    return buffers_json


def _describe_case_predictions(predictions):
    preds_json = []
    for p in predictions:
        rec: dict[str, Any] = {
            "case_id": p.case_id,
            "time_us_low": p.time_us_low,
            "time_us_high": p.time_us_high,
            "score_status": p.score_status,
            "dominant_terms": p.dominant_terms,
            "uncertainties": p.uncertainties,
        }
        if p.predicted_score_low is not None:
            rec["predicted_score_low"] = p.predicted_score_low
        if p.predicted_score_high is not None:
            rec["predicted_score_high"] = p.predicted_score_high
        preds_json.append(rec)
    return preds_json


def _describe_chosen_architecture(chosen_arch, platform, buffers_json):
    return {
        "algorithm": chosen_arch.algorithm,
        "host_tiling": {
            "block_factor_alignment": 32,
            "core_allocation": chosen_arch.core_allocation,
            "tile_size": chosen_arch.tile_size,
        },
        "kernel_dataflow": {
            "buffering": chosen_arch.buffering,
            "in_queue_depth": chosen_arch.in_queue_depth,
            "out_queue_depth": chosen_arch.out_queue_depth,
            "intermediate_precision": "float32",
        },
        "launch": {
            "max_block_dim": platform.aiv_cores,
        },
        "buffers": buffers_json,
        "tail_strategy": chosen_arch.tail_strategy,
        "semantic_invariants": [
            "preserve_exact_aclnn_abi",
            "correct_dtype_casting",
            "accurate_nan_inf_propagation",
        ],
    }


def build_initial_operator_plan(
    config: CampaignConfig,
    config_path: Path | None = None,
    platform: PlatformParams | None = None,
) -> dict[str, Any]:
    """Generate the full initial_operator_plan.json dictionary."""
    if platform is None:
        platform = get_default_platform_params(
            soc=config.soc, cann_version=config.cann_version
        )

    config_sha256 = ""
    if config_path and Path(config_path).is_file():
        config_sha256 = hashlib.sha256(Path(config_path).read_bytes()).hexdigest()

    cases = load_task_cases(config)
    candidates = default_candidate_architectures(config.operator)
    chosen_arch, predictions, rejected = select_best_architecture(
        cases, candidates, platform
    )

    # Classify cases by dtype and size range
    case_classes = _classify_cases_by_dtype(cases)
    buffers_json = _describe_candidate_buffers(cases, chosen_arch)
    preds_json = _describe_case_predictions(predictions)

    plan = {
        "schema_version": 1,
        "identity": {
            "campaign_config_sha256": config_sha256,
            "task_hashes": config.task_hashes,
            "soc": config.soc,
            "cann_version": config.cann_version,
        },
        "model_version": "initial-cost-v1",
        "model_coverage": "full",
        "parameters": platform.to_parameter_records(),
        "case_classes": case_classes,
        "chosen_plan": _describe_chosen_architecture(
            chosen_arch, platform, buffers_json
        ),
        "predictions": preds_json,
        "rejected_plans": rejected,
        "required_validation": ["build", "full_official_eval"],
    }

    validate_initial_operator_plan(plan, config)
    return plan


def _has_positive_interval(low, high):
    if low <= 0 or high <= 0 or low > high:
        return False
    return bool(math.isfinite(low)) and bool(math.isfinite(high))


def validate_initial_operator_plan(
    plan: dict[str, Any], config: CampaignConfig
) -> None:
    """Validate that initial_operator_plan.json strictly satisfies its schema and contracts."""
    if not isinstance(plan, dict):
        raise ValueError("plan must be a JSON object")
    if plan.get("schema_version") != 1:
        raise ValueError("unsupported schema_version in initial_operator_plan")
    if plan.get("model_version") != "initial-cost-v1":
        raise ValueError("invalid model_version")

    identity = plan.get("identity")
    if not isinstance(identity, dict):
        raise ValueError("missing identity object")
    if (
        identity.get("soc") != config.soc
        or identity.get("cann_version") != config.cann_version
    ):
        raise ValueError("SoC or CANN version identity mismatch in plan")

    chosen = plan.get("chosen_plan")
    if not isinstance(chosen, dict):
        raise ValueError("missing chosen_plan object")
    for key in (
        "algorithm",
        "host_tiling",
        "kernel_dataflow",
        "launch",
        "buffers",
        "tail_strategy",
    ):
        if key not in chosen:
            raise ValueError(f"chosen_plan missing required key: {key}")

    # Validate predictions cover every open case exactly once
    predictions = plan.get("predictions")
    if not isinstance(predictions, list) or len(predictions) != len(config.case_ids):
        raise ValueError("predictions count does not match open case count")

    seen_cases = set()
    for pred in predictions:
        if not isinstance(pred, dict):
            raise ValueError("each prediction must be an object")
        cid = pred.get("case_id")
        if cid not in config.case_ids or cid in seen_cases:
            raise ValueError(f"unexpected or duplicate predicted case ID: {cid}")
        seen_cases.add(cid)
        low, high = pred.get("time_us_low"), pred.get("time_us_high")
        if not isinstance(low, (int, float)) or not isinstance(high, (int, float)):
            raise ValueError(f"prediction times must be numeric for {cid}")
        if not _has_positive_interval(low, high):
            raise ValueError(f"invalid time bounds [{low}, {high}] for {cid}")

    if seen_cases != set(config.case_ids):
        raise ValueError("predictions do not cover all open cases")


def plan_initial_operator(campaign: Any, workspace: Path) -> tuple[dict[str, Any], str]:
    """Execute the deterministic cost model and write initial_operator_plan.json."""
    workspace = Path(workspace)
    plan_path = workspace / "initial_operator_plan.json"
    config_path = getattr(campaign, "config_path", None)

    plan = build_initial_operator_plan(campaign.config, config_path)
    content = json.dumps(plan, indent=2, ensure_ascii=False)
    plan_path.write_text(content, encoding="utf-8")

    plan_sha256 = hashlib.sha256(content.encode("utf-8")).hexdigest()
    return plan, plan_sha256
