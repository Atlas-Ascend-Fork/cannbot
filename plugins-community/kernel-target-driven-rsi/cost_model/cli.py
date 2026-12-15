# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Evaluate an operator execution-plan handoff against a cached device profile."""

import argparse
import csv
import json
import sys
from dataclasses import asdict
from pathlib import Path

import cost_model
from cost_model.cli_output import write_json_line
from cost_model.matmul import DenseMatmul, DenseMatmulModel
from cost_model.plan import GraphPlan
from cost_model.pointwise import PointwiseModel
from cost_model.residual import ResidualModel, features
from cost_model.selection import candidate_id, measurement_queue


def add_pointwise_options(parser):
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--pointwise-model",
        type=Path,
        help="override the bundled device-specific task calibration",
    )
    group.add_argument(
        "--no-pointwise-model",
        action="store_true",
        help="disable pointwise task calibration",
    )


def pointwise_option(args):
    if args.no_pointwise_model:
        return None
    return PointwiseModel.load(args.pointwise_model) if args.pointwise_model else ...


def add_measurement_options(parser):
    add_pointwise_options(parser)
    parser.add_argument(
        "--residual-model", type=Path, help="use a validated task residual calibration"
    )
    parser.add_argument(
        "--feedback-operator", help="include a template for matched hardware series"
    )
    parser.add_argument(
        "--measurement-budget",
        type=int,
        help="return up to N candidates to build and measure",
    )
    parser.add_argument(
        "--measured",
        action="append",
        default=[],
        help="exclude a previously measured candidate ID",
    )


def _feedback_rows(result, args):
    rows = []
    for variant in result.variants:
        for case in variant.cases:
            query = features(result.device_id, result.profile_fingerprint, case)
            if query:
                rows.append(
                    {
                        "operator": args.feedback_operator,
                        "case": case.name,
                        "variant": candidate_id(variant),
                        "features": asdict(query),
                        "series_ns": {},
                    }
                )
    return rows


def evaluation_document(result, args):
    document = asdict(result)
    if getattr(args, "feedback_operator", None):
        rows = _feedback_rows(result, args)
        document["feedback_rows"] = rows
    if args.measurement_budget is not None:
        document["measurement_queue"] = measurement_queue(
            result, args.measurement_budget, args.measured
        )
    elif args.measured:
        raise ValueError("--measured requires --measurement-budget")
    return document


def _step(raw):
    return cost_model.Step(
        **{
            **raw,
            "primitive": cost_model.Primitive(**raw["primitive"]),
            "reads": tuple(cost_model.Slice(**span) for span in raw.get("reads", ())),
            "writes": tuple(cost_model.Slice(**span) for span in raw.get("writes", ())),
            "after": tuple(raw.get("after", ())),
        }
    )


def _group(raw):
    return cost_model.WorkGroup(
        **{
            **raw,
            "allocations": tuple(
                cost_model.Buffer(**{**buf, "shape": tuple(buf.get("shape", ()))})
                for buf in raw["allocations"]
            ),
            "steps": tuple(_step(step) for step in raw["steps"]),
            "tail_steps": tuple(_step(step) for step in raw.get("tail_steps", ())),
        }
    )


def _required_field(raw, name):
    try:
        return raw[name]
    except KeyError as exc:
        raise KeyError(f"execution plan is missing {name!r}") from exc


def _phase(raw):
    if raw.get("dense_matmul") is not None:
        spec = DenseMatmul(**raw["dense_matmul"])
        if "groups" not in raw:
            if set(raw) != {"dense_matmul"}:
                raise ValueError("unexpected fields in compact dense matmul phase")
            return spec.phase()
        raw = {**raw, "dense_matmul": spec}
    return cost_model.Phase(
        **{
            **raw,
            "groups": tuple(_group(group) for group in _required_field(raw, "groups")),
        }
    )


def read_plan_case(raw):
    if raw.get("dense_matmul") is not None:
        spec = DenseMatmul(**raw["dense_matmul"])
        if "phases" not in raw:
            if set(raw) - {"name", "weight", "dense_matmul"}:
                raise ValueError("unexpected fields in dense matmul case")
            return spec.plan(raw["name"], raw.get("weight", 1.0))
        raw = {**raw, "dense_matmul": spec}
    if "graph" in raw:
        graph = raw["graph"]
        inputs = {
            name: cost_model.TensorType(tuple(spec["shape"]), spec["dtype"])
            for name, spec in graph["inputs"].items()
        }
        nodes = tuple(
            cost_model.Node(
                **{
                    **node,
                    "result": cost_model.TensorType(
                        tuple(node["result"]["shape"]), node["result"]["dtype"]
                    ),
                    "inputs": tuple(node["inputs"]),
                    "after": tuple(node.get("after", ())),
                }
            )
            for node in graph["nodes"]
        )
        return GraphPlan(
            **{
                **raw,
                "graph": cost_model.MathGraph(inputs, nodes, tuple(graph["outputs"])),
                "case": cost_model.Case(**_required_field(raw, "case")),
            }
        )
    return cost_model.CasePlan(
        **{**raw, "phases": tuple(_phase(phase) for phase in raw.get("phases", ()))}
    )


def read_handoff(path, expected_case_ids=None):
    return parse_handoff(
        json.loads(path.read_text(encoding="utf-8")), expected_case_ids
    )


def parse_handoff(data, expected_case_ids=None):
    if data["schema"] != "device-execution-plan-v1":
        raise ValueError("unsupported operator plan schema")
    expected = data["case_ids"]
    if (
        not isinstance(expected, list)
        or not expected
        or not all(isinstance(name, str) and name for name in expected)
    ):
        raise ValueError("case_ids must list all benchmark cases")
    if len(set(expected)) != len(expected):
        raise ValueError("case_ids must be unique")
    if expected_case_ids is not None and set(expected_case_ids) != set(expected):
        raise ValueError("plan case_ids differ from the benchmark manifest")
    plans = []
    for variant in data["variants"]:
        cases = {case["name"]: case for case in variant["cases"]}
        if len(variant["cases"]) != len(expected) or cases.keys() != set(expected):
            raise ValueError("each variant must include every case_id exactly once")
        plans.append(
            cost_model.OperatorPlan(
                **{
                    **variant,
                    "cases": tuple(read_plan_case(cases[name]) for name in expected),
                }
            )
        )
    return tuple(plans)


def add_projection_options(parser):
    parser.add_argument("--projection-dma-service", type=Path, metavar="JSON",
                        help="use measured warm 310P3 DMA service at the calibrated command size")
    parser.add_argument(
        "--projection-dma-overlap", action="store_true",
        help="model DMA completion latency separately from the transfer issue interval",
    )
    parser.add_argument(
        "--project-to-310p3", type=Path, metavar="PLATFORM_CONFIG",
        help="reschedule a 910B1 msKPP profile on one 310P3 AI Core using CANN SoC .ini files",
    )
    parser.add_argument(
        "--projection-vector-scale", type=float, metavar="FACTOR",
        help="assumed target/source FP32 elementwise vector cycle ratio (default 1)",
    )
    parser.add_argument(
        "--projection-l2-hit-rate", type=float, metavar="FRACTION",
        help="assumed fraction of both read and write bytes served at L2 on 310P3 (0..1, default 0)",
    )


def plan_profile(args, plans, *, campaign_platform=None):
    profile = cost_model.Profile.load(args.profile)
    if args.project_to_310p3 is not None:
        from cost_model.projection import project_310p3

        scale = args.projection_vector_scale
        hit_rate = args.projection_l2_hit_rate
        return project_310p3(
            profile, args.project_to_310p3, plans,
            vector_scale=1.0 if scale is None else scale,
            l2_hit_rate=0.0 if hit_rate is None else hit_rate,
            dma_overlap=args.projection_dma_overlap,
            dma_service=args.projection_dma_service,
        )
    if args.projection_dma_service is not None:
        raise ValueError("--projection-dma-service requires --project-to-310p3")
    if args.projection_dma_overlap:
        raise ValueError("--projection-dma-overlap requires --project-to-310p3")
    if args.projection_vector_scale is not None:
        raise ValueError("--projection-vector-scale requires --project-to-310p3")
    if args.projection_l2_hit_rate is not None:
        raise ValueError("--projection-l2-hit-rate requires --project-to-310p3")
    if campaign_platform is not None:
        from cost_model.projection import project_310p3_campaign

        return project_310p3_campaign(profile, campaign_platform, plans)
    return profile, None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--device")
    add_projection_options(parser)
    add_measurement_options(parser)
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--matmul-model", type=Path, help="use a dense FP16 GEMM task calibration"
    )
    group.add_argument(
        "--no-matmul-model", action="store_true", help="use the analytical Cube plan"
    )
    parser.add_argument(
        "--cases", type=Path, help="verify all cases against a CANN Bench cases.csv"
    )
    args = parser.parse_args()
    try:
        from cost_model.bench import read_cases

        expected = [row[1] for row in read_cases(args.cases)] if args.cases else None
        plans = read_handoff(args.plan, expected)
        matmul_model = (
            DenseMatmulModel.load(args.matmul_model) if args.matmul_model else ...
        )
        profile, projection = plan_profile(args, plans)
        model = cost_model.CostModel(
            profile,
            residual_model=ResidualModel.load(args.residual_model),
            pointwise_model=pointwise_option(args),
            matmul_model=None if args.no_matmul_model else matmul_model,
        )
        result = model.evaluate_plans(plans, device_id=args.device)
        document = evaluation_document(result, args)
        if projection is not None:
            document["projection"] = projection
    except (OSError, ValueError, KeyError, TypeError, csv.Error) as exc:
        parser.exit(2, f"evaluation failed: {exc}\n")
    write_json_line(document, sys.stdout, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
