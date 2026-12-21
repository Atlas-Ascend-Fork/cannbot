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

"""Check both frozen full inventories for per-case regression after integration.

This numerical gate complements source isolation and runtime route verification;
it does not prove chip dispatch semantics or measurement provenance by itself.
"""

from __future__ import annotations

import argparse
import ast
import csv
import json
import re
from collections import defaultdict
from functools import cache
from pathlib import Path

from cli_output import emit

from prepare_case_sets import (
    atomic_json,
    case_id,
    case_ids_from_collection,
    identity,
    inventory_csv,
    load_manifest,
    read_csv,
)
from summarize_performance_effects import decision, standard_for_manifest, summarize


def functional_case_kinds(collection: dict) -> tuple[set[str], dict[str, str]]:
    timed, errors, _ = _functional_rows(collection)
    return set(timed), errors


def _functional_rows(collection):
    """Partition the frozen inventory once, retaining rows needed for failure attribution."""
    _, rows = read_csv(inventory_csv(Path(collection["path"])))
    timed, expected_errors, host = {}, {}, {}
    for index, row in enumerate(rows):
        identifier = case_id(row, index, collection)
        if row.get("execution_kind") == "host_only":
            host[identifier] = row.get("host_assertion") or row.get("pytest_nodeid")
            continue
        enabled = row.get("is_enabled", "").lower()
        expected = row.get("expected_error", "")
        if expected and enabled in ("", "false", "0", "no"):
            expected_errors[identifier] = expected
        elif not expected and enabled in ("", "true", "1", "yes"):
            timed[identifier] = row
        elif expected and enabled in ("true", "1", "yes"):
            raise ValueError(
                f"enabled functional case has expected_error: {identifier}"
            )
        else:
            raise ValueError(
                f"disabled functional case lacks expected_error: {identifier}"
            )
    if len(timed.keys() | expected_errors.keys() | host.keys()) != len(rows):
        raise ValueError("frozen collection contains duplicate case IDs")
    return timed, expected_errors, host


def validate_host_checks(path: Path, expected: dict[str, str]) -> dict:
    from validate_execution_identity import file_identity

    evidence = json.loads(path.read_text())
    rows = evidence.get("results")
    if not isinstance(rows, list) or len(rows) != len(expected):
        raise ValueError("host-only functional coverage mismatch")
    seen, dependencies = set(), []
    for row in rows:
        identifier = row.get("case_id")
        if identifier in seen or identifier not in expected:
            raise ValueError("host-only assertion/coverage did not pass")
        if row.get("status") != "PASS" or row.get("assertion") != expected[identifier]:
            raise ValueError("host-only assertion/coverage did not pass")
        seen.add(identifier)
        raw = row.get("raw_evidence", {})
        if not raw.get("path") or file_identity(Path(raw["path"])) != raw:
            raise ValueError("host-only raw evidence changed")
        dependencies.append(raw)
    return {
        "evidence": identity(path),
        "case_ids": sorted(seen),
        "raw_evidence": dependencies,
    }


def validate_expected_errors(path: Path, expected: dict[str, str]) -> dict:
    evidence = json.loads(path.read_text(encoding="utf-8"))
    rows = evidence.get("results")
    if not isinstance(rows, list):
        raise ValueError(f"expected-error evidence requires results list: {path}")
    observed: dict[str, dict] = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("case_id"), str):
            raise ValueError(f"malformed expected-error result: {path}")
        identifier = row["case_id"]
        if identifier in observed:
            raise ValueError(f"duplicate expected-error result: {identifier}")
        observed[identifier] = row
    if set(observed) != set(expected):
        raise ValueError(
            f"expected-error coverage mismatch: missing={sorted(set(expected) - set(observed))}, "
            f"extra={sorted(set(observed) - set(expected))}"
        )
    for identifier, frozen_substring in expected.items():
        row = observed[identifier]
        if row.get("status") != "PASS":
            raise ValueError(f"expected-error case did not pass: {identifier}")
        if row.get("expected_substring") != frozen_substring:
            raise ValueError(f"expected-error substring changed: {identifier}")
        if frozen_substring not in str(row.get("error_excerpt", "")):
            raise ValueError(f"expected-error message mismatch: {identifier}")
    return {"evidence": identity(path), "case_ids": sorted(expected)}


def _ttk_tiling_failures(result, log):
    """Group TTK rows and worker-local errors once per pair of source files."""
    outputs, failures = defaultdict(list), defaultdict(list)
    for item in read_csv(result)[1]:
        outputs[item.get("testcase_name")].append(item)
    workers, reasons = {}, defaultdict(list)
    with log.open(errors="replace") as stream:
        for line in stream:
            if start := re.search(r"\[(\d+) (\S+) OnBinCompilation\]", line):
                workers[start[1]] = start[2]
                reasons.pop(start[1], None)
            elif error := re.search(
                r"\[OPS_BASE\]\[(\w+)\]\[(\d+)\] (.+Reason: .+)", line
            ):
                reasons[error[2]].append((error[1], error[3].strip()))
            elif end := re.search(
                r"\[(\d+) (\S+) OnBinOpTiling\].*: OPTILING_FAILURE\s*$", line
            ):
                if workers.pop(end[1], None) == end[2]:
                    failures[end[2]].append(reasons.pop(end[1], []))
    return outputs, failures


def _empty_tiling_rejection(row, frozen, soc, read_ttk):
    """Identify a pre-launch rejection by the TTK result and the matching worker's error."""
    files = {Path(r["path"]): r["sha256"] for r in row["raw_evidence"]}
    (result,) = (p for p in files if p.suffix == ".csv")
    (log,) = (p for p in files if p.suffix == ".log")
    name = frozen.get("testcase_name")
    outputs, failures = read_ttk(result, log)
    (actual,) = outputs[name]
    fields = (
        "op_name",
        "input_shapes",
        "input_dtypes",
        "output_shapes",
        "output_dtypes",
        "attributes",
        "input_data_ranges",
    )
    if not name or any(actual.get(k) != frozen.get(k, "") for k in fields):
        raise ValueError("tiling failure does not match the frozen case")
    expected = {
        "soc": soc,
        "bin_tiling_time_us": "OPTILING_FAILURE",
        "bin_block_dim": "INVALID_TILING",
        "bin_perf_us": "INVALID_TILING",
        "bin_precision": "INVALID_TILING",
        "precision_status": "FAIL",
        "memory_oob_status": "PASS",
    }
    if (
        row.get("failure_kind") != "OPTILING_FAILURE"
        or any(actual.get(k) != v for k, v in expected.items())
        or not any(0 in shape for shape in ast.literal_eval(frozen["output_shapes"]))
    ):
        raise ValueError(f"unproven empty-output tiling failure: {name}")
    if len(failures[name]) != 1 or not failures[name][0]:
        raise ValueError(f"missing or ambiguous tiling error for {name}")
    return failures[name][0], files[log]


def validate_baseline_failure_side(
    path: Path, side: str, frozen_cases: set
) -> tuple[dict, dict]:
    """Bind raw results for cases for which the baseline has no device timing."""
    from validate_execution_identity import file_identity

    evidence = json.loads(path.read_text(encoding="utf-8"))
    rows = evidence.get("results")
    if not isinstance(rows, list) or not rows:
        raise ValueError(
            f"baseline-failure evidence requires non-empty results: {path}"
        )
    observed: dict[str, dict] = {}
    raw_dependencies = []
    fingerprint = cache(file_identity)
    for row in rows:
        identifier = row.get("case_id")
        if not isinstance(identifier, str) or identifier in observed:
            raise ValueError(f"malformed or duplicate baseline-failure case: {path}")
        raw = row.get("raw_evidence", [])
        if not isinstance(raw, list) or not raw:
            raise ValueError(
                f"baseline-failure case {identifier} ({side}) needs raw_evidence"
            )
        for item in raw:
            if fingerprint(Path(item["path"])) != item:
                raise ValueError(
                    f"baseline-failure raw evidence changed: {identifier} ({side})"
                )
        if identifier not in frozen_cases:
            raise ValueError(
                f"baseline-failure case absent from frozen functional inventory: {identifier}"
            )
        if side == "baseline" and (
            row.get("status") == "PASS" or not row.get("failure_kind")
        ):
            raise ValueError(
                f"baseline-failure before row must be a classified failure: {identifier}"
            )
        raw_dependencies.extend(raw)
        observed[identifier] = row
    return {
        "evidence": identity(path),
        "case_ids": sorted(observed),
        "raw_evidence": raw_dependencies,
    }, observed


def _frozen_collection(manifest: dict, name: str) -> dict:
    collection = manifest["collections"].get(f"{name}_full")
    if name == "performance" and not collection:
        collection = manifest["collections"].get("generalization_full")
    if not collection:
        raise ValueError(f"{name} full collection is not ready")
    if identity(Path(collection["path"]))["sha256"] != collection["sha256"]:
        raise ValueError(f"{name} collection identity changed")
    return collection


def _untimed_functional_summary(baseline: Path, candidate: Path) -> dict:
    for path in (baseline, candidate):
        with path.open(newline="") as stream:
            reader = csv.DictReader(stream)
            if (
                not reader.fieldnames
                or not {"case_id", "total_us"}.issubset(reader.fieldnames)
                or list(reader)
            ):
                raise ValueError(
                    "untimed functional inventory requires header-only performance files"
                )
    return {
        "cases": [],
        "total_case_count": 0,
        "decision": "pass",
        "timing_not_applicable": True,
    }


def _mismatched_target_soc(row: dict, target_soc: str) -> bool:
    if row.get("target_soc", target_soc) != target_soc:
        return True
    return "target_socs" in row and target_soc not in row["target_socs"]


def _validate_functional_evidence(
    host_cases: dict,
    expected_errors: dict[str, str],
    results_entry: dict,
    functional_errors: tuple[Path, Path] | None,
    functional_host_checks: tuple[Path, Path] | None,
) -> None:
    if expected_errors:
        if functional_errors is None:
            raise ValueError(
                "expected-error rows require before/after functional error evidence"
            )
        results_entry["expected_errors"] = {
            "baseline": validate_expected_errors(functional_errors[0], expected_errors),
            "candidate": validate_expected_errors(
                functional_errors[1], expected_errors
            ),
        }
    if host_cases:
        if not all(host_cases.values()):
            raise ValueError(
                "host_only functional case requires its frozen assertion/nodeid"
            )
        if functional_host_checks is None:
            raise ValueError(
                "host-only rows require before/after functional assertion evidence"
            )
        results_entry["host_checks"] = {
            "baseline": validate_host_checks(functional_host_checks[0], host_cases),
            "candidate": validate_host_checks(functional_host_checks[1], host_cases),
        }


def _validate_collection(
    name: str,
    manifest: dict,
    target_soc: str,
    paths: dict[str, tuple[Path, Path]],
    reviews,
    functional_errors: tuple[Path, Path] | None,
    functional_host_checks: tuple[Path, Path] | None,
    functional_baseline_failures: tuple[Path, Path] | None = None,
    *,
    standard,
    summaries,
) -> dict:
    collection = _frozen_collection(manifest, name)
    baseline_failures = {}
    if name == "functional":
        frozen, expected_errors, host_cases = _functional_rows(collection)
        expected = set(frozen)
        if functional_baseline_failures is not None:
            failed, before = validate_baseline_failure_side(
                functional_baseline_failures[0], "baseline", expected
            )
            checked, after = validate_baseline_failure_side(
                functional_baseline_failures[1], "candidate", expected
            )
            if before.keys() != after.keys():
                raise ValueError("baseline-failure before/after case sets differ")
            read_ttk = cache(_ttk_tiling_failures)
            for case, row in after.items():
                if row.get("status") == "PASS":
                    continue
                if row.get("status") != "known_baseline_failure":
                    raise ValueError(f"unresolved functional failure: {case}")
                original, before_log = _empty_tiling_rejection(
                    before[case], frozen[case], target_soc, read_ttk
                )
                current, after_log = _empty_tiling_rejection(
                    row, frozen[case], target_soc, read_ttk
                )
                if original != current or before_log == after_log:
                    raise ValueError(f"changed or reused tiling failure: {case}")
                checked.setdefault("known_baseline_failures", []).append(case)
            expected.difference_update(before)
            baseline_failures = {"baseline": failed, "candidate": checked}
    else:
        expected = case_ids_from_collection(collection)
    baseline, candidate = paths[name]
    # Same timing inputs may cover both inventories. Always check each
    # inventory (including host-only cases and failures) independently.
    review = reviews.get(name)
    key = baseline, candidate, review, bool(expected)
    if key not in summaries:
        summaries[key] = (
            summarize(baseline, candidate, standard=standard, review_path=review)
            if expected
            else _untimed_functional_summary(baseline, candidate)
        )
    summary = summaries[key]
    actual = {row["case_id"] for row in summary["cases"]}
    if actual != expected:
        raise ValueError(
            f"{name} full coverage mismatch: missing={sorted(expected - actual)}, extra={sorted(actual - expected)}"
        )
    results_entry = {
        "baseline": identity(baseline),
        "candidate": identity(candidate),
        "collection": collection,
        "summary": summary,
    }
    if name == "functional":
        _validate_functional_evidence(
            host_cases,
            expected_errors,
            results_entry,
            functional_errors,
            functional_host_checks,
        )
        if baseline_failures:
            results_entry["baseline_failures"] = baseline_failures
    return results_entry


def validate(
    manifest_path: Path,
    target_soc: str,
    paths: dict[str, tuple[Path, Path]],
    functional_errors: tuple[Path, Path] | None = None,
    functional_host_checks: tuple[Path, Path] | None = None,
    functional_baseline_failures: tuple[Path, Path] | None = None,
    reviews: dict[str, Path] | None = None,
) -> dict:
    manifest = load_manifest(manifest_path)
    if target_soc not in manifest["configuration"]["target_socs"]:
        raise ValueError("target_soc is not in frozen TARGET_SOCS")
    reviews = dict(reviews or {})
    if paths["functional"] == paths["performance"] and "performance" in reviews:
        reviews.setdefault("functional", reviews["performance"])
    standard = standard_for_manifest(manifest_path)
    summaries = {}
    results = {
        name: _validate_collection(
            name,
            manifest,
            target_soc,
            paths,
            reviews,
            functional_errors,
            functional_host_checks,
            functional_baseline_failures,
            standard=standard,
            summaries=summaries,
        )
        for name in ("functional", "performance")
    }
    return {
        "schema_version": 3,
        "manifest": identity(manifest_path),
        "target_soc": target_soc,
        "decision": decision(
            [item["summary"]["decision"] for item in results.values()]
        ),
        "collections": results,
    }


def review_paths(gate):
    return {
        name: Path(item["summary"]["review_path"])
        for name, item in gate["collections"].items()
        if "review_path" in item["summary"]
    }


def _gate_evidence_pair(gate: dict, key: str) -> tuple[Path, Path] | None:
    side = gate["collections"].get("functional", {}).get(key)
    if not side:
        return None
    return (
        Path(side["baseline"]["evidence"]["path"]),
        Path(side["candidate"]["evidence"]["path"]),
    )


def checked_gate_dependencies(gate: dict, manifest_path: Path) -> list[str]:
    from summarize_performance_effects import summary_dependency_paths

    paths_by_kind = {
        kind: (Path(item["baseline"]["path"]), Path(item["candidate"]["path"]))
        for kind, item in gate["collections"].items()
    }
    functional_errors = _gate_evidence_pair(gate, "expected_errors")
    functional_host_checks = _gate_evidence_pair(gate, "host_checks")
    functional_baseline_failures = _gate_evidence_pair(gate, "baseline_failures")
    host_gate = gate["collections"].get("functional", {}).get("host_checks") or {}
    baseline_failure_gate = (
        gate["collections"].get("functional", {}).get("baseline_failures") or {}
    )
    if (
        validate(
            manifest_path,
            gate["target_soc"],
            paths_by_kind,
            functional_errors=functional_errors,
            functional_host_checks=functional_host_checks,
            functional_baseline_failures=functional_baseline_failures,
            reviews=review_paths(gate),
        )
        != gate
        or gate["decision"] != "pass"
    ):
        raise ValueError(
            "postprocess gate is stale or has unresolved performance issues"
        )
    extra = [str(p) for pair in paths_by_kind.values() for p in pair]
    if functional_errors:
        extra.extend(str(p) for p in functional_errors)
    if functional_host_checks:
        extra.extend(str(p) for p in functional_host_checks)
        extra.extend(
            item["path"] for side in host_gate.values() for item in side["raw_evidence"]
        )
    if functional_baseline_failures:
        extra.extend(str(p) for p in functional_baseline_failures)
        extra.extend(
            item["path"]
            for side in baseline_failure_gate.values()
            for item in side["raw_evidence"]
        )
    for item in gate["collections"].values():
        extra.extend(summary_dependency_paths(item["summary"]))
    return list(dict.fromkeys(extra))


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--target-soc", required=True)
    for kind in ("functional", "performance"):
        parser.add_argument(
            f"--baseline-{kind}", type=Path, required=kind == "performance"
        )
        parser.add_argument(
            f"--candidate-{kind}", type=Path, required=kind == "performance"
        )
        parser.add_argument(f"--{kind}-review", type=Path)
    for prefix in ("errors", "host-checks", "baseline-failures"):
        parser.add_argument(f"--baseline-functional-{prefix}", type=Path)
        parser.add_argument(f"--candidate-functional-{prefix}", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    return parser.parse_args()


def _paired_evidence(
    args: argparse.Namespace, prefix: str, description: str
) -> tuple[Path, Path] | None:
    baseline = getattr(args, f"baseline_functional_{prefix}")
    candidate = getattr(args, f"candidate_functional_{prefix}")
    if bool(baseline) != bool(candidate):
        raise ValueError(
            f"both before/after {description} evidence paths are required together"
        )
    return (baseline.resolve(), candidate.resolve()) if baseline else None


def main() -> int:
    args = _parse_args()
    if args.baseline_functional is None and args.candidate_functional is None:
        args.baseline_functional = args.baseline_performance
        args.candidate_functional = args.candidate_performance
    elif not (args.baseline_functional and args.candidate_functional):
        raise ValueError(
            "supply both functional timing files or reuse the performance pair"
        )
    functional_errors = _paired_evidence(args, "errors", "functional error")
    functional_host_checks = _paired_evidence(
        args, "host_checks", "host-only assertion"
    )
    functional_baseline_failures = _paired_evidence(
        args, "baseline_failures", "baseline-failure"
    )
    reviews = {
        k: getattr(args, f"{k}_review")
        for k in ("functional", "performance")
        if getattr(args, f"{k}_review")
    }
    result = validate(
        args.manifest.resolve(),
        args.target_soc,
        {
            kind: (
                getattr(args, f"baseline_{kind}").resolve(),
                getattr(args, f"candidate_{kind}").resolve(),
            )
            for kind in ("functional", "performance")
        },
        functional_errors=functional_errors,
        functional_host_checks=functional_host_checks,
        functional_baseline_failures=functional_baseline_failures,
        reviews=reviews,
    )
    atomic_json(args.out.resolve(), result)
    emit(json.dumps({"decision": result["decision"], "gate": str(args.out.resolve())}))
    return 0 if result["decision"] == "pass" else 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, KeyError, TypeError, OSError) as error:
        raise SystemExit(str(error)) from error
