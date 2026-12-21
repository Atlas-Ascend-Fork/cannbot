#!/usr/bin/env python3
# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""L0 Roofline prefilter adapter (evidence mode by default).

Calls the installed or vendored calibrated Ascend950 vector roofline engine for every
candidate that maps to a case id and records theoretical lower bounds in the
``prefilter.l0`` slot. Candidates without a case mapping stay in ``unmapped``
and are never pruned. This adapter never prunes: it only records bounds.

Scope: pure RegBase vector kernels only (the engine rejects Cube/matmul).
"""

from __future__ import annotations

import argparse
import copy
import importlib
import json
import math
import os
import sys
from pathlib import Path

from validate_schedule_contract import ref

SCRIPT_DIR = Path(__file__).resolve().parent


def default_skill_dir():
    env = os.environ.get("OPS_THEORETICAL_SKILL")
    if env:
        return Path(env)
    installed = SCRIPT_DIR.parent.parent / "ops-theoretical-performance-estimation"
    if (installed / "scripts/perf.py").is_file():
        return installed
    anchor = SCRIPT_DIR
    for base in (Path.cwd(), *Path.cwd().parents, *anchor.parents):
        candidate = (
            base / "vendor/cannbot-skills/ops/ops-theoretical-performance-estimation"
        )
        if (candidate / "scripts/perf.py").is_file():
            return candidate
    return None


def _evidence(paths):
    seen, out = set(), []
    for path in paths:
        if path is None:
            continue
        path = Path(path)
        if not path.is_file():
            continue
        key = str(path.resolve())
        if key in seen:
            continue
        seen.add(key)
        out.append(ref(path))
    return out


def run_engine(skill_dir, op, cases):
    """Return ({case_id: result}, hardware_variant) from the vendored engine."""
    scripts = Path(skill_dir) / "scripts"
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    perf = importlib.import_module("perf")
    bridge = importlib.import_module("_engine_bridge")
    spec, rows = bridge.evaluate_spec(perf.build_case_for(op), Path(cases))
    results = {}
    for row in rows:
        result = dict(row["result"])
        result["_template"] = row["case_dict"].get("_template")
        results[row["case"]["case_id"]] = result
    return results, spec.get("hardware_variant")


def case_id_for(node):
    factors = node.get("factors") or {}
    bindings = node.get("bindings") or {}
    return factors.get("case_id") or bindings.get("case_id")


def _is_finite_number(value, *, positive=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value) and (value > 0 if positive else value >= 0)


def _dominant_pipe(result):
    best_name = None
    best_val = 0.0
    for name, key in (
        ("mte2", "mte2_time_us"),
        ("vector", "vector_time_us"),
        ("mte3", "mte3_time_us"),
    ):
        raw = result.get(key)
        if _is_finite_number(raw, positive=True):
            val = float(raw)
            if val > best_val:
                best_name = name
                best_val = val
    if best_name is not None:
        return best_name
    bound = result.get("bound")
    if isinstance(bound, str) and bound.strip():
        return bound[:-6] if bound.endswith("_bound") else bound
    return None


def annotate_frontier(frontier, fragment):
    """Write lower_bound_us onto mapped non-open nodes without pruning."""
    annotated = copy.deepcopy(frontier)
    bounds = {}
    for item in fragment.get("candidates", []):
        bounds[item["scheme_id"]] = float(item["bound_us"])
    for node in annotated.get("nodes", []):
        if node.get("explore_tag") == "open":
            continue
        scheme = node.get("scheme_id")
        if scheme in bounds and "lower_bound_us" not in node:
            node["lower_bound_us"] = bounds[scheme]
    annotated.setdefault("prefilter", {})["l0"] = fragment
    return annotated


def _evaluate_frontier_node(node, results, best, has_best):
    scheme = node.get("scheme_id")
    case_id = case_id_for(node)
    if not case_id:
        return None, {"scheme_id": scheme, "reason": "no case_id mapping"}
    result = results.get(case_id)
    if result is None:
        return None, {
            "scheme_id": scheme,
            "reason": f"case_id {case_id} not in engine report",
        }
    bound = result.get("theoretical_time_us")
    if not _is_finite_number(bound, positive=True):
        return None, {
            "scheme_id": scheme,
            "reason": "engine returned no positive bound",
        }
    bound_f = float(bound)
    candidate = {
        "scheme_id": scheme,
        "case_id": case_id,
        "template": result.get("_template"),
        "bound": result.get("bound"),
        "bound_us": bound_f,
        "headroom_us": max(0.0, float(best) - bound_f) if has_best else None,
        "speedup_upper_bound": float(best) / bound_f if has_best else None,
        "dominant_pipe": _dominant_pipe(result),
        "mte2_us": result.get("mte2_time_us"),
        "vector_us": result.get("vector_time_us"),
        "mte3_us": result.get("mte3_time_us"),
    }
    return candidate, None


def build_fragment(frontier, results, evidence, op, hardware_variant=None):
    best = frontier.get("best_total_us")
    has_best = _is_finite_number(best, positive=True)
    candidates, unmapped = [], []
    for node in frontier.get("nodes", []):
        if node.get("explore_tag") == "open":
            continue
        candidate, missing = _evaluate_frontier_node(node, results, best, has_best)
        if candidate is not None:
            candidates.append(candidate)
        else:
            unmapped.append(missing)
    bounds = [item["bound_us"] for item in candidates]
    return {
        "status": "applied" if candidates else "unsupported",
        "reason": None if candidates else "no candidate mapped to a roofline case",
        "method": "a5-vector-roofline-calibrated",
        "mode": "evidence",
        "operator": op,
        "hardware_variant": hardware_variant,
        "best_total_us": best,
        "bound_floor_us": min(bounds) if bounds else None,
        "coverage": len(candidates),
        "unmapped": unmapped,
        "candidates": candidates,
        "pruned": [],
        "budget_skipped": 0,
        "evidence": evidence,
    }


def _build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--op", required=True)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--frontier", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--skill-dir", type=Path)
    parser.add_argument(
        "--engine-report",
        type=Path,
        help="precomputed {case_id: result} JSON (tests/offline)",
    )
    parser.add_argument(
        "--annotate-frontier",
        nargs="?",
        const="__INPLACE__",
        default=None,
        help="write lower_bound_us onto mapped nodes without pruning (optional path; defaults to --frontier)",
    )
    return parser


def _load_engine_results(args):
    if args.engine_report:
        payload = json.loads(args.engine_report.read_text(encoding="utf-8"))
        results = payload.get("results", payload)
        variant = payload.get("hardware_variant")
        evidence = _evidence([args.engine_report, args.cases, args.frontier])
        return results, variant, evidence
    skill_dir = args.skill_dir or default_skill_dir()
    if skill_dir is None:
        raise FileNotFoundError(
            "roofline skill not found; pass --skill-dir or set OPS_THEORETICAL_SKILL"
        )
    results, variant = run_engine(skill_dir, args.op, args.cases)
    flow = Path(skill_dir) / "references/examples" / f"{args.op}_flow.json"
    hardware = Path(skill_dir) / "references/hardware/ascend950pr.json"
    evidence = _evidence(
        [
            Path(skill_dir) / "scripts/perf.py",
            Path(skill_dir) / "scripts/flow_runtime.py",
            Path(skill_dir) / "scripts/evaluate_a5_vector_roofline.py",
            hardware,
            flow,
            args.cases,
            args.frontier,
        ]
    )
    return results, variant, evidence


def _write_annotated_frontier(args, frontier, fragment):
    target = (
        args.frontier
        if args.annotate_frontier == "__INPLACE__"
        else Path(args.annotate_frontier)
    )
    annotated = annotate_frontier(frontier, fragment)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(annotated, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return str(target.resolve())


def main(argv=None):
    args = _build_parser().parse_args(argv)
    try:
        frontier = json.loads(args.frontier.read_text(encoding="utf-8"))
        results, variant, evidence = _load_engine_results(args)
        if args.annotate_frontier and (
            args.annotate_frontier == "__INPLACE__"
            or Path(args.annotate_frontier).resolve() == args.frontier.resolve()
        ):
            evidence = [
                ref for ref in evidence if ref["path"] != str(args.frontier.resolve())
            ]
        fragment = build_fragment(frontier, results, evidence, args.op, variant)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps(fragment, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        summary = {
            "status": fragment["status"],
            "out": str(args.out.resolve()),
            "coverage": fragment["coverage"],
            "unmapped": len(fragment["unmapped"]),
            "pruned": 0,
            "mode": "evidence",
        }
        if args.annotate_frontier is not None:
            summary["annotated_frontier"] = _write_annotated_frontier(
                args, frontier, fragment
            )
        print(json.dumps(summary, ensure_ascii=False))
        return 0
    except (OSError, ValueError, KeyError, TypeError, ImportError) as error:
        print(
            json.dumps({"status": "invalid", "reason": str(error)}, ensure_ascii=False)
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
