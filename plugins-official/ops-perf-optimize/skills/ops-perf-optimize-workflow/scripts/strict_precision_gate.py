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

"""Compare frozen NPU output captures against the original run's CPU reference."""

import argparse
import ast
import json
import re
from pathlib import Path

import numpy as np

from cli_output import atomic_json, emit
from prepare_case_sets import (
    case_id,
    identity,
    inventory_csv,
    level as case_level,
    read_csv,
)
from strict_precision import LIMIT_KEYS, SMALL_VALUE, compare, resolve_limits
from validate_postprocess_performance import functional_case_kinds
from workflow_state import file_sha


def _dtypes(raw):
    if not raw:
        return ()
    # TTK CSV stores tuples; a single name also occurs in handwritten inventories.
    try:
        names = ast.literal_eval(raw)
    except (ValueError, SyntaxError):
        names = raw
    if isinstance(names, str):
        names = [names]
    return tuple(str(name).lower() for name in names)


def _slot_type(array, declared):
    actual = array.dtype.name
    if declared == "bfloat16" and array.dtype == np.dtype("V2"):
        return
    if actual == declared:
        return
    # A lossless FP32 carrier is common when exporting torch BF16 to NumPy.
    if (
        declared in SMALL_VALUE
        and array.dtype.kind == "f"
        and array.dtype.itemsize >= 4
    ):
        return
    raise ValueError(f"output dtype {actual} conflicts with declaration {declared}")


def _device_rows(rows, timed, full, selected, targets, family, collection):
    parents = []
    if full is not None:
        _, all_rows = read_csv(inventory_csv(Path(full["path"])))
        parents = [
            (idx, row) for idx, row in enumerate(all_rows) if case_level(row) == "L0"
        ]
    for i, row in enumerate(rows):
        label = case_id(row, i, collection)
        if label not in timed:
            continue
        # On an inventory without explicit IDs a subset's row offsets differ
        # from the full CSV. The frozen selection carries the original offset.
        if parents:
            original_index, original_row = parents[selected[i]["source_row"] - 2]
            if row != original_row:
                raise ValueError(
                    "functional acceptance selection differs from frozen full inventory"
                )
            label = case_id(original_row, original_index, full)
        for target in targets:
            yield (target, family, label), row


def _cases(manifest, scope, soc):
    config = manifest["configuration"]
    targets = config["target_socs"]
    if soc is not None and soc not in targets:
        raise ValueError(f"unknown target SoC: {soc}")
    targets = [soc] if soc is not None else targets
    collections = manifest["collections"]
    names = (
        ("functional_acceptance",)
        if scope == "round"
        else ("functional_full", "performance_full")
    )
    cases = {}
    for name in names:
        family = name.split("_")[0]
        collection = collections.get(name) or (
            collections.get("generalization_full") if family == "performance" else None
        )
        if not collection:
            raise ValueError(f"missing frozen collection: {name}")
        path = Path(collection["path"])
        if identity(path)["sha256"] != collection["sha256"]:
            raise ValueError(f"frozen collection changed: {name}")
        _, rows = read_csv(inventory_csv(path))
        timed, _ = functional_case_kinds(collection)
        selected = collection.get("selection", {}).get("selected", [])
        full = (
            collections["functional_full"]
            if name == "functional_acceptance" and selected
            else None
        )
        for key, row in _device_rows(
            rows, timed, full, selected, targets, family, collection
        ):
            if key in cases:
                raise ValueError(f"duplicate case in frozen inventory: {key}")
            cases[key] = row
    return cases


class Capture:
    def __init__(self, path):
        self.path = Path(path).resolve(strict=True)
        doc = json.loads(self.path.read_text(encoding="utf-8"))
        self.commit = doc["implementation"]
        if not isinstance(self.commit, str) or not re.fullmatch(
            r"[a-f0-9]{40}|[a-f0-9]{64}", self.commit
        ):
            raise ValueError("implementation must be a full git commit")
        self.dependencies = {str(self.path)}
        self.rows = {}
        for row in doc["cases"]:
            key = (row["soc"], row["inventory"], row["case_id"])
            if key in self.rows:
                raise ValueError(f"duplicate captured case: {key}")
            self.rows[key] = row

    def file(self, value):
        if not isinstance(value, str) or not value:
            raise ValueError("capture needs a file path")
        path = (self.path.parent / value).resolve(strict=True)
        if not path.is_file():
            raise ValueError(f"expected a capture file: {path}")
        self.dependencies.add(str(path))
        return path

    def case(self, key, declaration):
        if key not in self.rows:
            raise ValueError(f"missing captured case: {key}")
        row = self.rows[key]
        runtime = self.file(row["runtime"])
        if runtime.stat().st_size == 0:
            raise ValueError(f"runtime evidence is empty: {key}")
        if not isinstance(row["inputs"], list):
            raise ValueError(f"expected ordered input file list: {key}")
        inputs = [self.file(name) for name in row["inputs"]]
        expected_inputs = declaration.get("input_dtypes")
        if expected_inputs and len(inputs) != len(_dtypes(expected_inputs)):
            raise ValueError(f"captured inputs differ from frozen declaration: {key}")
        dtypes = _dtypes(declaration.get("output_dtypes"))
        slots = row["outputs"]
        if not isinstance(slots, list) or not slots:
            raise ValueError(f"missing captured outputs: {key}")
        if dtypes and tuple(s["dtype"] for s in slots) != dtypes:
            raise ValueError(f"captured outputs differ from frozen declaration: {key}")
        return inputs, slots

    def array(self, slot, field):
        path = self.file(slot[field])
        value = np.load(path, allow_pickle=False, mmap_mode="r")
        if not isinstance(value, np.ndarray):
            value.close()
            raise ValueError(f"expected one NPY array: {path}")
        return value


def _check_baseline_slot(capture, slot, declaration, key):
    if declaration.get("output_dtypes") and slot["dtype"] not in SMALL_VALUE:
        capture.file(slot["actual"])
        return
    actual = capture.array(slot, "actual")
    _slot_type(actual, slot["dtype"])
    if slot["dtype"] in SMALL_VALUE:
        golden = capture.array(slot, "golden")
        if actual.shape != golden.shape or capture.file(slot["actual"]).samefile(
            capture.file(slot["golden"])
        ):
            raise ValueError(
                f"baseline and CPU golden need independent, same-shaped outputs: {key}"
            )


def baseline_dependencies(manifest_path, capture_path):
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    capture = Capture(capture_path)
    from validate_execution_identity import _baseline_anchor

    anchor = _baseline_anchor(Path(manifest_path).parent)
    original = (
        anchor["commit"]
        if anchor
        else (manifest["inputs"]["code"].get("git") or {}).get("head_commit")
    )
    if capture.commit != original:
        raise ValueError(
            "strict precision reference differs from original baseline commit"
        )
    for key, declaration in _cases(manifest, "final", None).items():
        _, slots = capture.case(key, declaration)
        for slot in slots:
            _check_baseline_slot(capture, slot, declaration, key)
    return sorted(capture.dependencies)


def _comparison_arrays(original, candidate, base, new, key, idx):
    actual = candidate.array(new, "actual")
    _slot_type(actual, base["dtype"])
    golden = original.array(base, "golden")
    ref = original.array(base, "actual")
    path = candidate.file(new["actual"])
    if path.samefile(original.file(base["golden"])) or (
        candidate.commit != original.commit
        and path.samefile(original.file(base["actual"]))
    ):
        raise ValueError(f"expected independent candidate capture: {key}, output {idx}")
    return actual, golden, ref


def evaluate(
    manifest_path,
    baseline_path,
    candidate_path,
    scope,
    target_soc=None,
    *,
    diagnose=False,
):
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    config = manifest["configuration"]
    if not config.get("strict_precision_mode") or scope not in {"round", "final"}:
        raise ValueError(
            "strict precision requires enabled mode and round or final scope"
        )
    original, candidate = Capture(baseline_path), Capture(candidate_path)
    level = config["strict_precision_level"]
    custom = config.get("strict_precision_limits")
    limits = dict(zip(LIMIT_KEYS, resolve_limits(level, custom)))
    results = []
    for key, declaration in _cases(manifest, scope, target_soc).items():
        base_inputs, base_slots = original.case(key, declaration)
        new_inputs, new_slots = candidate.case(key, declaration)
        if [file_sha(p) for p in base_inputs] != [file_sha(p) for p in new_inputs]:
            raise ValueError(f"inputs differ from frozen baseline: {key}")
        if [s["dtype"] for s in base_slots] != [s["dtype"] for s in new_slots]:
            raise ValueError(f"candidate output slots differ: {key}")
        for idx, (base, new) in enumerate(zip(base_slots, new_slots)):
            dtype = base["dtype"]
            row = {"soc": key[0], "inventory": key[1], "case_id": key[2], "slot": idx}
            if dtype not in SMALL_VALUE:
                candidate.file(new["actual"])
                results.append(
                    {**row, "dtype": dtype, "standard": "original", "applicable": False}
                )
                continue
            arrays = _comparison_arrays(original, candidate, base, new, key, idx)
            result = compare(*arrays, dtype, level, custom, diagnose=diagnose)
            results.append({**row, **result})
    report = {
        "implementation": candidate.commit,
        "baseline": original.commit,
        "level": level,
        "strict_precision_limits": limits,
        "passed": all(r.get("passed", True) for r in results),
        "results": results,
    }
    return report, sorted(candidate.dependencies | original.dependencies)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--scope", choices=("round", "final"), required=True)
    parser.add_argument("--soc")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    baseline = args.manifest.parent / "baseline" / "strict-baseline.json"
    try:
        state_path = args.manifest.parent / "workflow-state.json"
        if state_path.is_file():
            from strict_precision_state import (
                checked_strict_baseline,
                _check_strict_settings,
            )

            state = json.loads(state_path.read_text())
            _check_strict_settings(state, json.loads(args.manifest.read_text()))
            baseline = checked_strict_baseline(state, args.manifest.resolve())
        else:
            baseline_dependencies(args.manifest, baseline)
        report, _ = evaluate(
            args.manifest, baseline, args.candidate, args.scope, args.soc, diagnose=True
        )
        if args.out:
            atomic_json(args.out, report)
        emit(json.dumps(report, allow_nan=False))
        return 0 if report["passed"] else 1
    except (OSError, KeyError, ValueError, TypeError) as exc:
        emit(json.dumps({"error": str(exc)}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
