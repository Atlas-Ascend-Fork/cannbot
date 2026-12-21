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
"""Compare measured medians using the run's frozen effect policy."""

from __future__ import annotations

import argparse
import csv
from decimal import Decimal
import json
import math
import os
from pathlib import Path
import tempfile
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from collections import Counter
from receipts import receipt

# (exclusive upper bound in microseconds, inclusive slowdown in percent)
PRESET = ((15, 20), (50, 10), (math.inf, 5))
CUSTOM = ("max_regression_percent", "case_limits", "requirements")

MEASUREMENT_KEYS = (
    "samples_per_variant",
    "statistic",
    "measurement",
    "warmup",
    "cache",
)


def merge_settings(base, changes):
    if not isinstance(changes, dict):
        raise ValueError("performance_standard must be an object")
    merged = {**base, **changes}
    if "mode" in changes or "tolerance" in changes:
        for key in ("tolerance", *CUSTOM):
            if key not in changes:
                merged.pop(key, None)
    if "objective" in changes:
        target = changes["objective"]
        if not isinstance(target, dict):
            raise ValueError("objective must be an object")
        previous = base.get("objective") or {}
        if target.get("mode", previous.get("mode")) == previous.get("mode"):
            merged["objective"] = {**previous, **target}
    return merged


def effective_standard(config, state=None):
    active = dict(
        objective=config.get("optimization_objective") or {},
        samples_per_variant=1,
        statistic="median",
        aggregation="geometric_mean",
        measurement="auto",
        warmup=None,
        cache="auto",
        mode="strict",
    )
    allowed = set(active) | {"tolerance", *CUSTOM}
    active = merge_settings(active, config.get("performance_standard", {}))
    operator = (state or {}).get("operator", {})
    active = merge_settings(active, operator.get("performance_overrides", {}))
    unknown = active.keys() - allowed
    if unknown:
        raise ValueError(f"unknown performance fields: {sorted(unknown)}")
    _validate_tolerance(active)
    _validate_sampling(active)
    objective = active["objective"]
    metrics = {
        "geometric_mean": "geomean_speedup",
        "arithmetic_mean": "mean_speedup",
        "minimum": "min_speedup",
    }
    if (
        objective.get("scope") == "aggregate"
        and objective.get("metric") in metrics.values()
    ):
        if "aggregation" not in config.get(
            "performance_standard", {}
        ) and "aggregation" not in operator.get("performance_overrides", {}):
            active["aggregation"] = next(
                k for k, v in metrics.items() if v == objective["metric"]
            )
        metric = metrics.get(active["aggregation"])
        if metric is None:
            raise ValueError("unsupported aggregation for performance objective")
        active["objective"] = {**objective, "metric": metric}
    return active


def _validate_tolerance(active):
    if active["mode"] == "strict":
        if "tolerance" in active:
            raise ValueError("only tolerant mode accepts a tolerance")
    elif active["mode"] == "tolerant":
        if active.setdefault("tolerance", "preset") not in ("preset", "custom"):
            raise ValueError("choose preset or custom tolerance")
    else:
        raise ValueError("choose strict or tolerant mode")
    if active.get("tolerance") == "custom":
        limits = active.get("case_limits", {})
        if not isinstance(limits, dict) or not all(i.strip() for i in limits):
            raise ValueError("case_limits must map case IDs to percentages")
        if "requirements" in active and not (
            isinstance(active["requirements"], str) and active["requirements"].strip()
        ):
            raise ValueError("custom requirements must be nonempty")
        if (
            "max_regression_percent" not in active
            and not limits
            and not active.get("requirements")
        ):
            raise ValueError("custom tolerance needs limits or requirements")
        for limit in [active.get("max_regression_percent", 0), *limits.values()]:
            if type(limit) not in (float, int) or not math.isfinite(limit) or limit < 0:
                raise ValueError("expected nonnegative finite regression percent")
    elif set(active).intersection(CUSTOM):
        raise ValueError("custom limits require tolerant mode and custom tolerance")


def _validate_sampling(active):
    for name, options in {
        "statistic": ("median", "mean", "min"),
        "aggregation": ("geometric_mean", "arithmetic_mean", "minimum"),
        "measurement": ("auto", "kernel_timing", "invocation_timing"),
        "cache": ("auto", "clear_l2", "preserve"),
    }.items():
        if active[name] not in options:
            raise ValueError(f"invalid {name}: expected one of {options}")
    count, warmup = active["samples_per_variant"], active["warmup"]
    if type(count) is not int or count <= 0:
        raise ValueError("samples_per_variant must be a positive integer")
    if warmup is not None and (type(warmup) is not int or warmup < 0):
        raise ValueError("warmup must be a nonnegative integer")


def uses_original_baseline(manifest):
    return manifest["configuration"].get("tuning_mode", "standard") == "standard"


def standard_for_manifest(manifest_path, state=None):
    manifest_path = Path(manifest_path)
    config = json.loads(manifest_path.read_bytes())["configuration"]
    path = manifest_path.with_name("workflow-state.json")
    if state is None and path.is_file():
        state = json.loads(path.read_bytes())
    if (
        state is not None
        and state.get("manifest", {}).get("sha256") != receipt(manifest_path)["sha256"]
    ):
        raise ValueError("workflow state manifest SHA mismatch")
    return effective_standard(config, state)


def measurement_settings(standard):
    return {key: standard[key] for key in MEASUREMENT_KEYS}


def compatible_measurement(summary, standard):
    return measurement_settings(summary["standard"]) == measurement_settings(standard)


def score(summary):
    return summary["aggregate_speedup"]


def load_performance(path: Path) -> tuple[list[str], dict[str, float]]:
    order: list[str] = []
    values: dict[str, float] = {}
    with path.open(newline="", encoding="utf-8") as stream:
        reader = csv.DictReader(stream)
        required = {"case_id", "total_us"}
        if not reader.fieldnames or not required.issubset(reader.fieldnames):
            raise ValueError(f"{path}: expected columns {sorted(required)}")
        for line_number, row in enumerate(reader, start=2):
            case_id = row["case_id"].strip()
            if not case_id:
                raise ValueError(f"{path}:{line_number}: empty case_id")
            if case_id in values:
                raise ValueError(f"{path}:{line_number}: duplicate case_id {case_id}")
            try:
                total_us = float(row["total_us"])
            except ValueError as error:
                raise ValueError(
                    f"{path}:{line_number}: invalid total_us for {case_id}"
                ) from error
            if not math.isfinite(total_us) or total_us <= 0:
                raise ValueError(
                    f"{path}:{line_number}: total_us must be finite and > 0"
                )
            order.append(case_id)
            values[case_id] = total_us
    if not order:
        raise ValueError(f"{path}: no performance cases")
    return order, values


def classify_case(case_id, baseline_us, candidate_us, *, standard, review=None):
    base, current = Decimal(str(baseline_us)), Decimal(str(candidate_us))
    limit = 0
    if standard.get("mode", "strict") == "tolerant":
        if standard.get("tolerance", "preset") == "preset":
            limit = next(percent for end, percent in PRESET if base < end)
        else:
            # A free-form contract can replace all numeric caps. If only
            # some IDs have exceptions, the rest remain protected.
            default = None if standard.get("requirements") else 0
            limit = standard.get("case_limits", {}).get(
                case_id, standard.get("max_regression_percent", default)
            )
    allowed = None if limit is None else base * Decimal(str(limit)) / 100
    status = _verdict(review, ("noise", "confirmed", "pending"))
    if status == "noise":
        label = "noise"
    elif status == "pending":
        label = "pending"
    elif current < base:
        label = "improvement"
    elif current == base:
        label = "unchanged"
    elif allowed is None:
        label = "custom"
    elif current <= base + allowed:
        label = "within_tolerance"
    else:
        label = "regression" if status == "confirmed" else "pending"
    return dict(
        case_id=case_id,
        baseline_total_us=baseline_us,
        candidate_total_us=candidate_us,
        speedup=baseline_us / candidate_us,
        delta_us=float(current - base),
        delta_percent=float((current - base) * 100 / base),
        threshold_percent=limit,
        threshold_value=None if allowed is None else float(allowed),
        classification=label,
        reason=(review or {}).get("reason", ""),
    )


def _verdict(item, choices):
    if item is None:
        return None
    reason = item.get("reason") if isinstance(item, dict) else None
    if (
        not isinstance(reason, str)
        or not reason.strip()
        or item.get("status") not in choices
    ):
        raise ValueError(f"review needs status in {choices} and a reason")
    return item["status"]


def decision(verdicts):
    if "fail" in verdicts:
        return "fail"
    return "confirmation_required" if "confirmation_required" in verdicts else "pass"


def evaluate(summary, standard):
    """Apply the live limits to the original measurements, including noise."""
    review = summary.get("review", {})
    if not isinstance(review, dict) or review.keys() - {"cases", "custom", "overall"}:
        raise ValueError("review expects cases, custom or overall")
    notes = review.get("cases", {})
    if not isinstance(notes, dict) or notes.keys() - {
        row["case_id"] for row in summary["cases"]
    }:
        raise ValueError("review contains unknown cases")
    cases = [
        classify_case(
            row["case_id"],
            row["baseline_total_us"],
            row["candidate_total_us"],
            standard=standard,
            review=notes.get(row["case_id"]),
        )
        for row in summary["cases"]
    ]
    ratios = [row["speedup"] for row in cases]
    aggregate = {
        "geometric_mean": lambda a: math.exp(math.fsum(map(math.log, a)) / len(a)),
        "arithmetic_mean": lambda a: math.fsum(a) / len(a),
        "minimum": min,
    }
    reduce_ratios = aggregate.get(standard["aggregation"])
    if reduce_ratios is None:
        raise ValueError("unsupported performance aggregation")
    value = reduce_ratios(ratios)
    counts = Counter(row["classification"] for row in cases)
    checks = []
    if counts["regression"]:
        checks.append("fail")
    if counts["pending"]:
        checks.append("confirmation_required")
    # An opinion on a replaced custom contract cannot certify its successor.
    original = summary.get("standard", standard)
    for name in ("overall", "custom"):
        if name == "custom" and not standard.get("requirements"):
            continue
        result = _verdict(review.get(name), ("pass", "fail", "pending"))
        if name == "custom" and any(original.get(k) != standard.get(k) for k in CUSTOM):
            result = None
        if result == "fail":
            checks.append("fail")
        if result == "pending" or (name == "custom" and not result):
            checks.append("confirmation_required")
    verdict = decision(checks)
    return {
        **summary,
        "standard": standard,
        "cases": cases,
        "total_case_count": len(cases),
        "counts": dict(counts),
        "aggregate_speedup": value,
        "decision": verdict,
        "improved": verdict == "pass" and value > 1 and counts["improvement"] > 0,
    }


def summarize(baseline_path, candidate_path, *, standard=None, review_path=None):
    order, baseline = load_performance(baseline_path)
    _, candidate = load_performance(candidate_path)
    if baseline.keys() != candidate.keys():
        raise ValueError(
            f"case set mismatch: {sorted(baseline.keys() ^ candidate.keys())}"
        )
    summary = dict(
        baseline_path=str(baseline_path.resolve()),
        candidate_path=str(candidate_path.resolve()),
        cases=[
            dict(
                case_id=i,
                baseline_total_us=baseline[i],
                candidate_total_us=candidate[i],
            )
            for i in order
        ],
    )
    if review_path:
        summary["review_path"] = str(Path(review_path).resolve())
        summary["review"] = json.loads(Path(review_path).read_text())
        summary["review_receipt"] = receipt(review_path)
    return evaluate(
        summary, effective_standard({"performance_standard": standard or {}})
    )


def recompute_summary(summary):
    return summarize(
        Path(summary["baseline_path"]),
        Path(summary["candidate_path"]),
        standard=summary["standard"],
        review_path=summary.get("review_path"),
    )


def summary_dependency_paths(summary):
    return [summary["review_path"]] if "review_path" in summary else []


def atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
            stream.write(content)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def render_csv(cases: list[dict]) -> str:
    from io import StringIO

    output = StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=list(cases[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(cases)
    return output.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("manifest", "baseline", "candidate", "out-csv", "out-json"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument(
        "--review", type=Path, help="case and aggregate assessments (JSON)"
    )
    args = parser.parse_args()
    summary = summarize(
        args.baseline,
        args.candidate,
        standard=standard_for_manifest(args.manifest),
        review_path=args.review,
    )
    atomic_write_text(args.out_csv, render_csv(summary["cases"]))
    atomic_write_text(
        args.out_json, json.dumps(summary, ensure_ascii=False, indent=2) + "\n"
    )


if __name__ == "__main__":
    main()
