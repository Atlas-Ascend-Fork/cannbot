#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Validate the independent DSL blackbox suites before any installed vendor is available."""

import argparse
import os
from pathlib import Path

from dsl_check_precision import check_precision
from dsl_common import check_report, digest, gate_cli, hashes, read_cases, require
from dsl_rejection_controls import load_controls, verify_pairs
from dsl_shape_coverage import coverage

SUITE = (
    "blackbox_l0.csv",
    "blackbox_l1.csv",
    "blackbox_l2_neg.csv",
    "negative-factors.csv",
    "golden.py",
)


def generation_hashes(root):
    return hashes(
        root,
        [
            root / "spec/spec.yaml",
            root / "blackbox/resource-estimates.csv",
            *(root / "blackbox" / n for n in SUITE),
        ],
    )


def memory_limit(cgroup=Path("/sys/fs/cgroup")):
    """Bound one case by both physical RAM and the container's hard limit."""
    limits = [os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")]
    for name in ("memory.max", "memory/memory.limit_in_bytes"):
        path = cgroup / name
        if path.is_file():
            value = path.read_text().strip()
            if value != "max":
                limits.append(int(value))
    return min(limits)


def check_resources(path, case_ids):
    """The case generator knows which intermediate tensors the reference builds."""
    rows = read_cases(path)
    require(
        rows.keys() == case_ids, "resource estimates must cover every executable case"
    )
    limit = memory_limit()
    peaks = {}
    for name, row in rows.items():
        value = row.get("host_peak_bytes") or ""
        require(
            value.isdecimal() and int(value) > 0, f"{name}: invalid host_peak_bytes"
        )
        peaks[name] = int(value)
    largest = max(peaks, key=peaks.get)
    peak = peaks.get(largest)
    require(
        peak < limit,
        f"{largest}: estimated host peak {peak} >= {limit} bytes; "
        "isolate oversized cases before freezing and replace their coverage",
    )
    return {"largest_case": largest, "host_peak_bytes": peak}


def validate_encoded_case(tc):
    """Run the vendor-independent part of TestcaseAclnn.validate only."""
    from ttk.core_modules.common.testcase.api_base import ApiTestcaseBase

    name = tc.testcase_name
    require(
        tc.output_tensor_indexes,
        f"{name}: specify output_tensor_indexes before installation",
    )
    # The ACLNN override looks up scalar lists from the installed Host. Use
    # the same tensor/output normalization without looking up that signature.
    for owner, step, args in (
        (ApiTestcaseBase, "_expand_compressed_fields", (tc,)),
        (tc, "_check_tensor_parm", ()),
        (tc, "_parse_tensor_dtypes", ()),
        (tc, "_parse_scalar_dtypes", ()),
    ):
        getattr(owner, step)(*args)
    require(tc.is_valid, f"{name}: invalid encoded case: {tc.fail_reason}")
    require(
        len(set(tc.output_tensor_indexes)) == len(tc.output_tensor_indexes),
        f"{name}: duplicate output slot",
    )
    require(
        set(tc.output_inplace_indexes or ()) <= set(tc.output_tensor_indexes),
        f"{name}: invalid in-place slot",
    )


def _validate_tensor_slot(tc, name, item, slot, actual):
    key = item["name"]
    shape = tc.tensor_view_shapes[slot]
    if shape is None:
        require(item.get("optional"), f"{name}: missing {key}")
        return
    dtype = tc.tensor_dtypes[slot]
    is_list = item.get("role") == "tensor_list"
    shapes = shape if is_list else [shape]
    dtypes = dtype if is_list else [dtype]
    require(len(shapes) == len(dtypes), f"{name}: mismatched slots for {key}")
    observed = set()
    for dims, kind in zip(shapes, dtypes):
        if dims is None:
            continue
        if "rank_range" in item:
            low, high = item["rank_range"]
            require(low <= len(dims) <= high, f"{name}: invalid rank for {key}")
        if "dtype_set" in item:
            require(kind in item["dtype_set"], f"{name}: invalid dtype for {key}")
        observed.add(kind)
    if observed:
        actual[key] = observed


def _matches_combination(actual, combo):
    for side in actual:
        for key, kinds in actual[side].items():
            if not (key in combo[side] and kinds == {combo[side][key]}):
                return False
    return True


def validate_positive_signature(tc, spec):
    """Match a complete tensor signature, never independent dtype sets per slot."""
    name = tc.testcase_name
    outputs = tuple(tc.output_tensor_indexes)
    pure = set(outputs) - set(tc.output_inplace_indexes or ())
    inputs = [i for i in range(len(tc.tensor_view_shapes)) if i not in pure]
    actual = {}
    for side, slots in (("inputs", inputs), ("outputs", outputs)):
        declarations = []
        for item in spec[side]:
            if item.get("role", "tensor") in ("tensor", "tensor_list", "state"):
                declarations.append(item)
        require(len(slots) == len(declarations), f"{name}: wrong {side} tensor count")
        actual[side] = {}
        for item, slot in zip(declarations, slots):
            _validate_tensor_slot(tc, name, item, slot, actual[side])

    combos = spec["dtype_policy"]["supported_combinations"]
    require(
        any(_matches_combination(actual, combo) for combo in combos),
        f"{name}: no matching supported dtype combination",
    )


def validate_generated_case(tc, spec, negative):
    validate_encoded_case(tc)
    if not negative:
        validate_positive_signature(tc, spec)


def generated_inputs(root, operator):
    folder = root / "blackbox"
    positive = [folder / "blackbox_l0.csv", folder / "blackbox_l1.csv"]
    negative = folder / "blackbox_l2_neg.csv"
    factors = folder / "negative-factors.csv"
    plugin = folder / "golden.py"
    require(
        digest(plugin) == digest(root / "golden.py"), "Golden changed during generation"
    )
    controls = load_controls(positive)
    invalid = read_cases(negative)
    require(
        not controls.keys() & invalid.keys(),
        "duplicate case across positive and negative suites",
    )
    resources = check_resources(
        folder / "resource-estimates.csv", controls.keys() | invalid.keys()
    )
    for suite in (controls, invalid):
        for name, row in suite.items():
            require(
                row.get("api_name") == "aclnn" + operator, f"{name}: wrong ACLNN API"
            )
    verify_pairs(invalid, controls, read_cases(factors))
    return {
        "operator": operator,
        "sha256": generation_hashes(root),
        "coverage": {
            "l0": coverage(positive[0]),
            "l1": coverage(positive[1]),
            "negative_pairs": len(invalid),
            "resources": resources,
        },
    }


def validate(root, operator, check):
    folder = root / "blackbox"
    report = folder / "generation.json"
    if not check:
        report.unlink(missing_ok=True)
    inputs = generated_inputs(root, operator)
    options = argparse.Namespace(
        repo=root / "ops-test-kit",
        operator=operator,
        plugin=folder / "golden.py",
        spec=root / "spec/spec.yaml",
        cases=[folder / "blackbox_l0.csv", folder / "blackbox_l1.csv"],
        negative_cases=folder / "blackbox_l2_neg.csv",
    )
    settings = check_precision(options, validate_case=validate_generated_case)
    require(
        inputs == generated_inputs(root, operator),
        "inputs changed during generation checks",
    )
    inputs["settings"] = settings
    return check_report(report, inputs, check, "stale generation report")


if __name__ == "__main__":
    gate_cli(validate, __doc__, vendor=False, flag="check")
