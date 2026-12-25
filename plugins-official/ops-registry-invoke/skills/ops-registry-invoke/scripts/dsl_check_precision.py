#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Resolve effective ACLNN comparator settings against a per-dtype operator spec."""

import argparse
import json
import os
import sys
from pathlib import Path

import yaml
from dsl_common import GATE_ERRORS, emit, read_cases, require


def _output_semantics(spec, tolerance):
    semantics = tolerance.get("output_semantics")
    names = {item["name"] for item in spec["outputs"]}
    require(
        names and isinstance(semantics, dict) and semantics.keys() == names,
        "output_semantics must cover every output exactly",
    )
    for name, kind in semantics.items():
        require(
            isinstance(kind, str)
            and kind
            in {
                "copy",
                "select",
                "cast",
                "index",
                "predicate",
                "quantize",
                "exact",
                "compute",
                "accumulate",
                "dequantize",
            },
            f"{name}: invalid output_semantics",
        )
    return names, semantics


def golden_settings(spec):
    """AscendC 950 gen-golden declarations. TTK resolves each CLI pass separately."""
    tolerance = spec["numerical_tolerance"]
    names, semantics = _output_semantics(spec, tolerance)
    require(
        not tolerance.get("per_output"),
        "validate per-output overrides independently before freezing",
    )
    cross = spec.get("cross_check", tolerance.get("cross_check", {}))
    require(isinstance(cross, dict), "cross_check must specify a level")
    if "cross_check" in tolerance:
        require(
            cross == tolerance["cross_check"], "conflicting cross_check declarations"
        )
    level = cross.get("level", "L1")
    require(level in ("L0", "L1", "L2"), "invalid cross_check level")
    settings = {}
    for row in spec["dtype_policy"]["supported_combinations"]:
        require(row["outputs"].keys() == names, "incomplete dtype combination")
        for name, dtype in row["outputs"].items():
            if dtype in ("float16", "bfloat16", "float32"):
                rule = dict(standard="cross_check", level=level)
            elif semantics[name] == "quantize" and dtype in ("int4", "int8", "uint8"):
                rule = dict(standard="quant")
            elif (
                dtype.startswith(("int", "uint"))
                or dtype == "bool"
                or semantics[name]
                in ("copy", "select", "cast", "index", "predicate", "exact")
            ):
                rule = dict(standard="binary_equal")
            else:
                rule = dict(standard="mix_tolerance")
            require(
                settings.setdefault(dtype, rule) == rule,
                f"{dtype}: conflicting TestSpec rules",
            )
    require(
        settings and settings.keys() == tolerance["per_dtype"].keys(),
        "per_dtype must match all output dtypes",
    )
    return settings


def resolve_golden(args, declared):
    from ttk.core_modules.common.plugin.resolver import SpecResolver

    resolver = SpecResolver(
        "aclnn" + args.operator, "aclnn", str(args.plugin.resolve())
    )
    verify_golden(resolver, declared)


def verify_golden(resolver, declared):
    require(
        callable(resolver.resolve_golden()), "TestSpec must provide a callable Golden"
    )
    require(
        resolver.resolve_compare() is None and resolver.resolve_pre_compare() is None,
        "custom compare or pre_compare bypasses native TTK comparison",
    )
    require(
        resolver.resolve_tolerance() == declared,
        f"expected TestSpec tolerance {declared}",
    )
    if any(rule["standard"] == "cross_check" for rule in declared.values()):
        require(resolver.resolve_third_party(), "cross_check requires third_party")


def effective_rules(declared, dtypes, relative=(), absolute=()):
    """Use the selected TTK checkout's dtype routing, thresholds and level presets."""
    from ttk.core_modules.common.comparison.resolve import resolve_tolerance
    from ttk.utilities.dtypes import dtype_to_name, resolve_numpy_dtypes

    dtypes = resolve_numpy_dtypes(dtypes)
    require(
        dtypes and all(d is not None and dtype_to_name(d) in declared for d in dtypes),
        "unknown or undeclared output dtype",
    )
    rules = [{} for _ in dtypes]
    for mode in ("mixed", "cross_check"):
        standards = resolve_tolerance(declared, relative, absolute, dtypes, mode)
        require(len(standards) == len(rules), "missing TTK outputs")
        for dtype, rule, standard in zip(dtypes, rules, standards):
            rule[mode] = {"mixed": "mix_tolerance", "bin": "binary_equal"}.get(
                standard.token, standard.token
            )
            if standard.token == "cross_check":
                rule["level"] = standard.params["level"]
            if standard.token in ("mixed", "mix_tolerance"):
                rule["limits"] = {
                    k: standard.params[k]
                    for k in ("rtol", "atol", "required_matched_ratio")
                }
            emit(f"{dtype_to_name(dtype)} {mode} {standard.token} {standard.params}")
    return rules


def _check_case_row(tc, api, pending, settings, rows):
    name = tc.testcase_name
    require(
        tc.is_valid and tc.api_name == api and name in pending,
        f"invalid TTK case: {name}",
    )
    pending.remove(name)
    require(name not in settings, f"duplicate case across suites: {name}")
    row = rows[name]
    require(
        not (row.get("absolute_precision") or "").strip()
        and not (row.get("precision_tolerances") or "").strip(),
        f"{name}: leave CSV tolerance overrides empty",
    )
    return name


def _set_case_rules(settings, name, declared, tc):
    settings[name] = effective_rules(
        declared,
        tc.flat_output_dtypes,
        tc.flat_precision_tolerances,
        tc.flat_absolute_precision,
    )
    shapes = tc.flat_output_view_shapes
    require(len(shapes) == len(settings[name]), f"{name}: missing output shapes")
    for rule, shape in zip(settings[name], shapes):
        if shape is not None and 0 in shape:
            rule["empty"] = True


def check_precision(args, *, validate_case=None):
    """Resolve comparison settings before publication or against the installed API."""

    repo = args.repo.resolve()
    for path in (repo / "ttk/__main__.py", args.plugin):
        require(path.is_file(), f"missing input: {path}")
    if validate_case is None:
        vendor = args.vendor.resolve()
        require(
            (vendor / "op_api/lib/libcust_opapi.so").is_file(), "missing Host library"
        )
        os.environ["ASCEND_CUSTOM_OPP_PATH"] = str(vendor)
    sys.path.insert(0, str(repo))
    from ttk.core_modules.aclnn.testcase import TestcaseAclnn
    from ttk.core_modules.common.testcase.factory import UniversalTestcaseFactory
    from ttk.core_modules.common.testcase.reader.csv_reader import read_csv_rows

    api = "aclnn" + args.operator
    spec = yaml.safe_load(args.spec.read_text(encoding="utf-8"))
    declared = golden_settings(spec)
    resolve_golden(args, declared)
    settings = {}
    suites = [(p, False) for p in args.cases]
    if args.negative_cases:
        suites.append((args.negative_cases, True))
    for path, negative in suites:
        rows = read_cases(path)
        pending = set(rows)
        with path.open(encoding="utf-8-sig", newline="") as file:
            table = read_csv_rows(file)
        factory = UniversalTestcaseFactory(
            table, TestcaseAclnn, skip_validate=validate_case is not None
        )
        for tc in factory.get():
            if validate_case:
                validate_case(tc, spec, negative)
            name = _check_case_row(tc, api, pending, settings, rows)
            if negative:
                # The negative row must reach the Host. It need not have a
                # valid positive dtype combination or numerical comparator.
                continue
            _set_case_rules(settings, name, declared, tc)
        require(not pending, f"{path}: missing TTK cases: {sorted(pending)}")
    return settings


def _check_declarations(args, parser):
    declared = golden_settings(yaml.safe_load(args.spec.read_text(encoding="utf-8")))
    if not args.policy_only:
        if not args.repo:
            parser.error("supply --repo for TTK checks")
        sys.path.insert(0, str(args.repo.resolve()))
        effective_rules(declared, tuple(declared))
    if args.golden_only:
        if not args.operator or not args.plugin:
            parser.error("--golden-only requires --operator and --plugin")
        resolve_golden(args, declared)
    emit(yaml.safe_dump(declared))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path, nargs="*")
    mode = parser.add_mutually_exclusive_group()
    for flag in ("--policy-only", "--spec-only", "--golden-only"):
        mode.add_argument(flag, action="store_true")
    parser.add_argument("--spec", type=Path, required=True)
    parser.add_argument("--operator")
    for name in ("repo", "vendor", "plugin", "negative-cases", "settings"):
        parser.add_argument("--" + name, type=Path)
    args = parser.parse_args()
    try:
        if args.policy_only or args.spec_only or args.golden_only:
            _check_declarations(args, parser)
        else:
            if not all(
                (args.operator, args.repo, args.plugin, args.vendor, args.cases)
            ):
                parser.error("supply cases, --operator, --repo, --vendor and --plugin")
            settings = check_precision(args)
            if args.settings:
                args.settings.write_text(
                    json.dumps(settings, sort_keys=True) + "\n", encoding="utf-8"
                )
    except GATE_ERRORS as exc:
        parser.error(str(exc))
    emit("precision PASS")


if __name__ == "__main__":
    main()
