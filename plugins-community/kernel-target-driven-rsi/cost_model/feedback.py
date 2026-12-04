# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Fit and evaluate residual calibration using matched hardware measurement series."""

import argparse
import json
import sys
from collections import defaultdict
from dataclasses import dataclass
from itertools import combinations
from math import comb, isfinite
from pathlib import Path
from statistics import mean, median

from cost_model.cli_output import write_json_line
from cost_model.residual import Example, Features, ResidualModel


@dataclass(frozen=True)
class Observation:
    case: str
    variant: str
    example: Example
    series_ns: dict

    @property
    def case_key(self):
        f = self.example.features
        return f.soc, f.profile, self.example.operator, self.case


def input_items(paths):
    for path in paths:
        raw = json.loads(path.read_text(encoding="utf-8"))
        for item in raw["feedback_rows"]:
            series = item["series_ns"]
            if (
                not isinstance(series, dict)
                or not series
                or any(
                    not key or type(t) not in (int, float) or not isfinite(t) or t <= 0
                    for key, t in series.items()
                )
            ):
                raise ValueError(
                    "series_ns requires positive task durations keyed by independent capture ID"
                )
            if not all(
                isinstance(item[k], str) and item[k]
                for k in ("operator", "case", "variant")
            ):
                raise ValueError(
                    "each measurement requires operator, case and variant IDs"
                )
            yield item


def read_rows(paths):
    rows, seen = [], set()
    for item in input_items(paths):
        series = item["series_ns"]
        observed = item.get("observed_ns", median(series.values()))
        row = Observation(
            item["case"],
            item["variant"],
            Example(item["operator"], Features(**item["features"]), observed),
            series,
        )
        key = (*row.case_key, row.variant)
        if key in seen:
            raise ValueError(f"duplicate case/variant observation: {key}")
        seen.add(key)
        rows.append(row)
    if not rows:
        raise ValueError("no feedback rows")
    return rows


def paired(first, second, comparisons, margin_ns, looks=1):
    """Sign test and order-statistic interval, adjusted for pairs and planned looks."""
    if type(looks) is not int or looks < 1:
        raise ValueError("planned looks must be a positive integer")
    if first.keys() != second.keys():
        return {"decision": "unmatched_series"}
    differences = sorted(second[k] - t for k, t in first.items())
    n = len(differences)
    wins = sum(d > margin_ns for d in differences)
    losses = sum(d < -margin_ns for d in differences)
    # Two directions, Bonferroni over all candidate pairs within this case.
    tail = sum(comb(n, i) for i in range(max(wins, losses), n + 1))
    multiplicity = 2 * comparisons * looks
    outcomes = 1 << n
    p = min(1.0, (multiplicity * tail) / outcomes)
    interval = (None, None)
    cumulative = 0
    for i in range(n // 2):
        cumulative += comb(n, i)
        if 20 * multiplicity * cumulative > outcomes:
            break
        interval = differences[i], differences[-i - 1]
    decision = "unresolved"
    if p <= 0.05:
        decision = "first_faster" if wins > losses else "second_faster"
    return {
        "decision": decision,
        "series": n,
        "median_second_minus_first_ns": median(differences),
        "median_difference_ci_ns": interval,
        "adjusted_p": p,
    }


def metrics(rows, predictions):
    errors, percentages, choices = [], [], defaultdict(list)
    for row, predicted in zip(rows, predictions, strict=True):
        measured = row.example.observed_ns
        error = abs(predicted - measured)
        errors.append(error)
        percentages.append(100 * error / measured)
        choices[row.case_key].append((predicted, row.variant, measured))
    regrets, top3 = [], []
    for variants in choices.values():
        if len(variants) >= 2:
            chosen = min(variants)[
                2
            ]  # Stable ID tie break for equal predicted latency.
            best = min(v[2] for v in variants)
            regrets.append(chosen - best)
            top3.append(any(v[2] == best for v in sorted(variants)[:3]))
    return {
        "variants": len(rows),
        "mae_ns": mean(errors),
        "mape_pct": mean(percentages),
        "compared_cases": len(regrets),
        "top1_hits": regrets.count(0),
        "top3_hits": sum(top3),
        "mean_regret_ns": mean(regrets) if regrets else None,
    }


def hold_out(rows, train):
    """Every variant and shape of the target operator stays outside training."""
    predictions = [None] * len(rows)
    for op in sorted({r.example.operator for r in rows}):
        model = train([r for r in rows if r.example.operator != op])
        for i, row in enumerate(rows):
            if row.example.operator == op:
                predictions[i] = model.estimate(row.example.features)
    return predictions


def compare(rows, predictions):
    raw = [r.example.features.total_ns for r in rows]
    adjusted = [
        base if pred is None else pred
        for base, pred in zip(raw, predictions, strict=True)
    ]
    return {
        "analytic": metrics(rows, raw),
        "calibrated": metrics(rows, adjusted),
        "covered_variants": sum(p is not None for p in predictions),
    }


def _improves_prediction(base, candidate):
    if not (
        base["compared_cases"]
        and candidate["mae_ns"] < base["mae_ns"]
        and (candidate["mape_pct"] <= base["mape_pct"])
    ):
        return False
    return (
        candidate["mean_regret_ns"] <= base["mean_regret_ns"]
        and candidate["top1_hits"] >= base["top1_hits"]
    )


def fit(rows):
    profiles = defaultdict(list)
    for row in rows:
        f = row.example.features
        profiles[f.soc, f.profile].append(row)
    approved = []
    for group in profiles.values():
        predictions = hold_out(
            group, lambda train: ResidualModel(r.example for r in train)
        )
        scores = compare(group, predictions)
        base, candidate = scores["analytic"], scores["calibrated"]
        # A cheaper latency error must also preserve measured top-1 selection quality.
        if _improves_prediction(base, candidate):
            approved.extend(row.example for row in group)
    return ResidualModel(approved)


def _has_valid_comparison_limits(margin_ns, looks):
    if not isfinite(margin_ns) or margin_ns < 0:
        return False
    return not (type(looks) is not int or looks < 1)


def pair_report(groups, margin_ns, looks=1):
    if not _has_valid_comparison_limits(margin_ns, looks):
        raise ValueError(
            "expected a finite nonnegative margin and a positive number of planned looks"
        )
    pairs = []
    for (soc, profile, op, case), group in sorted(groups.items()):
        for a, b in combinations(sorted(group), 2):
            pairs.append(
                {
                    "soc": soc,
                    "profile": profile,
                    "operator": op,
                    "case": case,
                    "first": a,
                    "second": b,
                    **paired(group[a], group[b], comb(len(group), 2), margin_ns, looks),
                }
            )
    return pairs


def measured_pairs(paths, margin_ns, looks=1):
    groups = defaultdict(dict)
    for item in input_items(paths):
        context = item.get("features") or item
        key = context["soc"], context["profile"], item["operator"], item["case"]
        group = groups[key]
        name = item["variant"]
        if name in group:
            raise ValueError(f"duplicate case/variant observation: {key}, {name}")
        group[name] = item["series_ns"]
    if not groups:
        raise ValueError("no feedback rows")
    return {
        "margin_ns": margin_ns,
        "planned_looks": looks,
        "pairs": pair_report(groups, margin_ns, looks),
    }


def ranking_evidence(rows, predictions, margin_ns=0, looks=1):
    groups, times = defaultdict(dict), {}
    for row, prediction in zip(rows, predictions, strict=True):
        groups[row.case_key][row.variant] = row.series_ns
        raw = row.example.features.total_ns
        times[(*row.case_key, row.variant)] = (
            raw,
            prediction if prediction is not None else raw,
        )
    pairs = pair_report(groups, margin_ns, looks)
    correct = [0, 0]
    resolved = 0
    for pair in pairs:
        if pair["decision"] not in ("first_faster", "second_faster"):
            continue
        resolved += 1
        key = tuple(pair[k] for k in ("soc", "profile", "operator", "case"))
        first, second = (times[(*key, pair[k])] for k in ("first", "second"))
        for i in range(2):
            correct[i] += (
                first[i] < second[i]
                if pair["decision"] == "first_faster"
                else second[i] < first[i]
            )
    return {
        "margin_ns": margin_ns,
        "planned_looks": looks,
        "resolved_pairs": resolved,
        "analytic_correct_pairs": correct[0],
        "calibrated_correct_pairs": correct[1],
        "pairs": pairs,
    }


def validate(rows, margin_ns=0, looks=1):
    # The profile admission decision is itself fitted inside each outer training fold.
    predictions = hold_out(rows, fit)
    report = compare(rows, predictions)
    by_operator = defaultdict(list)
    for row, prediction in zip(rows, predictions, strict=True):
        by_operator[row.example.operator].append((row, prediction))
    report["by_operator"] = {
        op: compare(*zip(*items)) for op, items in sorted(by_operator.items())
    }
    report.update(ranking_evidence(rows, predictions, margin_ns, looks))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    train = commands.add_parser("fit")
    check = commands.add_parser("validate")
    pairs = commands.add_parser(
        "pairs",
        help="compare measured candidates, including opaque or multiphase plans",
    )
    for sub in (train, check, pairs):
        sub.add_argument("inputs", nargs="+", type=Path)
    for sub in (check, pairs):
        sub.add_argument("--margin-ns", type=float, default=0)
        sub.add_argument(
            "--looks",
            type=int,
            default=1,
            help="maximum number of preplanned interim analyses",
        )
    args = parser.parse_args()
    try:
        if args.action == "pairs":
            doc = measured_pairs(args.inputs, args.margin_ns, args.looks)
        else:
            rows = read_rows(args.inputs)
            doc = (
                fit(rows).document()
                if args.action == "fit"
                else validate(rows, args.margin_ns, args.looks)
            )
        write_json_line(doc, sys.stdout, indent=2, allow_nan=False)
    except (KeyError, TypeError, ValueError, OSError) as exc:
        parser.exit(2, f"feedback failed: {exc}\n")


if __name__ == "__main__":
    main()
