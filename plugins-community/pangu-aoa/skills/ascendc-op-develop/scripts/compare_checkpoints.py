# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Report the first difference between two structured checkpoint traces."""

import argparse
import json
import logging
import math
import sys
from pathlib import Path


def finite_float(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"Non-finite number {text!r}")
    return value


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key {key!r}")
        result[key] = value
    return result


def _add_trace_line(trace, line, path, line_number):
    try:
        row = json.loads(
            line,
            parse_float=finite_float,
            parse_constant=finite_float,
            object_pairs_hook=unique_keys,
        )
        if not isinstance(row, dict) or set(row) != {
            "checkpoint",
            "observations",
        }:
            raise ValueError("Expected checkpoint and observations")
        name, observations = row["checkpoint"], row["observations"]
        if (
            not isinstance(name, str)
            or not name.strip()
            or not isinstance(observations, dict)
        ):
            raise ValueError(
                "Expected a nonempty checkpoint name and an observations object"
            )
        if name in trace:
            raise ValueError(f"Duplicate checkpoint {name!r}")
        trace[name] = observations
    except ValueError as error:
        raise ValueError(f"{path}:{line_number}: {error}") from error


def read_trace(path):
    trace = {}
    with path.open(encoding="utf-8-sig") as stream:
        for line_number, line in enumerate(stream, 1):
            if line.strip():
                _add_trace_line(trace, line, path, line_number)
    return trace


def first_difference(expected, observed, abs_tol, rel_tol, path=()):
    if type(expected) is not type(observed):
        return {
            "kind": "type_mismatch",
            "path": path,
            "expected": expected,
            "actual": observed,
        }
    if isinstance(expected, (dict, list)):
        reference = (
            expected if isinstance(expected, dict) else dict(enumerate(expected))
        )
        actual = observed if isinstance(observed, dict) else dict(enumerate(observed))
        for key, value in reference.items():
            child_path = (*path, key)
            if key not in actual:
                return {"kind": "missing_value", "path": child_path, "expected": value}
            difference = first_difference(
                value, actual[key], abs_tol, rel_tol, child_path
            )
            if difference is not None:
                return difference
        for key, value in actual.items():
            if key not in reference:
                return {
                    "kind": "unexpected_value",
                    "path": (*path, key),
                    "actual": value,
                }
        return None
    if isinstance(expected, float):
        if math.isclose(expected, observed, abs_tol=abs_tol, rel_tol=rel_tol):
            return None
    elif expected == observed:
        return None
    return {
        "kind": "value_mismatch",
        "path": path,
        "expected": expected,
        "actual": observed,
    }


def compare(expected, observed, abs_tol, rel_tol):
    matched = 0
    for name, reference in expected.items():
        if name not in observed:
            difference = {"kind": "missing_checkpoint"}
        else:
            difference = first_difference(reference, observed[name], abs_tol, rel_tol)
        if difference is not None:
            return {
                "match": False,
                "matched_checkpoints": matched,
                "difference": {"checkpoint": name, **difference},
            }
        matched += 1
    for name in observed:
        if name not in expected:
            return {
                "match": False,
                "matched_checkpoints": matched,
                "difference": {"checkpoint": name, "kind": "unexpected_checkpoint"},
            }
    return {"match": True, "matched_checkpoints": matched}


def tolerance(text):
    try:
        value = finite_float(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error
    if value < 0:
        raise argparse.ArgumentTypeError("Tolerance must be nonnegative")
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("expected", type=Path)
    parser.add_argument("observed", type=Path)
    parser.add_argument("--abs-tol", type=tolerance, default=0)
    parser.add_argument("--rel-tol", type=tolerance, default=0)
    args = parser.parse_args()
    try:
        expected = read_trace(args.expected)
        if not expected:
            raise ValueError(f"{args.expected}: reference trace is empty")
        result = compare(
            expected, read_trace(args.observed), args.abs_tol, args.rel_tol
        )
    except (OSError, ValueError) as error:
        logging.info("%s", json.dumps({"error": str(error)}, indent=2))
        return 2
    logging.info("%s", json.dumps(result, indent=2))
    return 0 if result["match"] else 1


if __name__ == "__main__":
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(message)s")
    raise SystemExit(main())
