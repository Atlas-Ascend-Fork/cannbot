#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Expand the reviewed DSL branch catalog into isolated workflow tasks."""

import argparse
import json
import re
from pathlib import Path

import yaml
from dsl_common import emit


def branch_keys(catalog):
    matches = re.findall(r"^branch-keys:[ \t]*(.*)$", catalog, re.MULTILINE)
    if len(matches) != 1:
        raise ValueError("BranchCatalog.md needs exactly one branch-keys: line")
    keys = [key.strip() for key in matches[0].split(",")]
    key_re = r"[A-Za-z0-9][A-Za-z0-9_-]*"
    valid_keys = all(re.fullmatch(key_re, k) for k in keys)
    if len(set(keys)) != len(keys) or not valid_keys:
        raise ValueError(f"expected unique path-safe branch keys, got {keys!r}")
    return keys


def task(task_id, title, goal, approach, acceptance, scope, previous=None):
    return {
        "id": task_id,
        "task_type": "normal",
        "title": title,
        "executor": "general-executor",
        "verifier": "general-verifier",
        "depends_on": [previous] if previous else [],
        "goal": [goal],
        "approach": approach,
        "acceptance": acceptance,
        "out_of_scope": [scope],
        "max_retries": 2,
        "on_exhaust": "exit",
    }


PRECISION_GUIDE = (
    "Follow AscendC 950 gen-golden and batch-gate in $SKILLS/ops-registry-invoke/workflows/op-develop.yaml. "
    "Honor intermediate dtypes declared by math_semantics, including partial reductions. "
    "Use TTK mixed first, then cross_check only failed positive IDs. "
    "On failure use ascendc-precision-debug to locate the first divergent intermediate. "
    "Check NaN positions and infinity signs independently of finite-value tolerances."
)


def design_task(key):
    dest = f"design/branches/DESIGN-BRANCH-{key}.md"
    return task(
        f"branch-{key}-design",
        f"Design the DSL implementation for {key}",
        f"Write only {dest} for the {key} row of design/BranchCatalog.md. {PRECISION_GUIDE}",
        [
            "Read spec/spec.yaml and design/{DESIGN,API,ACLNN-CONTRACT,BranchRoute,BranchCatalog,WhiteboxPlan}.md.",
            f"In {dest} write basis-refs: followed by the exact "
            f"comma-separated REF IDs for {key} from WhiteboxPlan.md basis-cases. Explain branch differences, "
            "API availability, no-launch exceptions and the risk or probe for each unresolved mechanism. "
            "Read the linked passages before relying on them. Never edit the shared table.",
            "Cite shared evidence from DESIGN.md and ACLNN-CONTRACT.md. Focus on the rules and IDs of this branch. "
            "For no-launch paths, show the entry predicate, output metadata, applicable guards and control case. "
            "Mark kernel-only items inapplicable with the reason instead of designing a dummy kernel.",
            "Use cannbot-dsl-best-practice. Prove the branch covers its assigned input classes, "
            "including the transitions in BranchRoute.md, without inheriting template limits. "
            "Describe actual dispatch, indexing, block partition, runtime core-count query "
            "(DSL-E06), memory budget, synchronization and tail handling.",
        ],
        [
            f'Run "$PY" "$SKILLS/ops-registry-invoke/scripts/dsl_basis.py" branch '
            f'--work-dir "$WORK_DIR" --skills "$SKILLS" --branch {key}. '
            "Require exit 0. Verify applicability to the actual branch, "
            "including any unverified APIs.",
            f"{dest} matches the branch condition in BranchCatalog and the algorithm in DESIGN.md.",
            "For each compute stage, match its execution unit to the USE rows in API.md for this input range. "
            "Check intermediate precision, handoff layout and synchronization when units cooperate.",
            "For applicable long reductions, demonstrate that the accumulation order meets the "
            "pointwise and aggregate bounds on the rounding-sensitive inputs in WhiteboxPlan.md. "
            "Specify necessary error control under the frozen order and record any refinement.",
            f"The design preserves host-params from ACLNN-CONTRACT.md and maps every "
            f"WhiteboxPlan.md case ID of {key} to its path.",
        ],
        f"Do not write outside {dest}. No prototype or package changes.",
    )


def _whitebox_cases_task(key, tests, design, scope):
    return task(
        f"branch-{key}-whitebox-gen",
        f"Prepare independent whitebox cases for {key}",
        f"Create {tests}/cases.csv and {tests}/golden.py. {PRECISION_GUIDE}",
        [
            f"Read {design}, design/WhiteboxPlan.md and spec/spec.yaml. Use cannbot-dsl-test-generator.",
            f"Read the basis-cases mapping for {key}. Exercise each assigned REF risk in its own planned case IDs. "
            "Keep the reference independent of the implementation.",
            "Check shape and dtype. Use the installed TTK resolver, native comparison and "
            "independent third_party from the frozen spec. No private tolerances or pre_compare.",
            "Apply cannbot-dsl-test-generator/references/golden.md and references/cases.md. "
            "Before freezing, replay the same inputs through independent high and working "
            "precision references. Check value ranges after casting and long-axis state growth. "
            "Separate intentional NaN/Inf propagation from ordinary inputs. "
            "Preserve reduction and invariance limits.",
        ],
        [
            f"Match {tests}/cases.csv to all planned typical and boundary IDs for {key} in order.",
            "Verify the input recipes at the actual dimensions. Reject unintended overflow or "
            "underflow and verify every specified special-value control.",
            f"Run {tests}/golden.py independently on CPU without kernel imports. For paired "
            "inputs verify the specified threshold or pointwise contract for exact invariance. "
            "Report rounding-sensitive experiments separately.",
        ],
        scope,
    )


def _whitebox_proto_setup(design, probes, root):
    return [
        f"Read {design}, design/API.md, design/ACLNN-CONTRACT.md, spec/spec.yaml and the "
        "installed template. Keep the public <stem> entry stable.",
        f"Use only {probes}/probe_<name>.py for exploratory scripts, never shared temporary directories. "
        "Avoid standard library names such as bisect.py. Guard execution with if __name__ == '__main__'. "
        "Keep imports free of side effects and run each probe directly, without spawning other probes.",
        f'From $WORK_DIR run each probe with PYTHONSAFEPATH=1 timeout -k 10s 180s "$PY" '
        f"-u {probes}/probe_<name>.py. "
        "Do not add the probe directory to PYTHONPATH. Save command, version, shape, duration and exit code. "
        "On timeout investigate static unrolling. "
        "After interruption check for surviving processes before retrying.",
        f"Resolve basis-refs against DESIGN.md and API.md. Reuse review evidence and test "
        f"the actual selected JIT operations. Save results under {root}/proto/. "
        "Defer AOT-only checks to publication.",
        'Before computational smoke run "$PY" "$SKILLS/ops-registry-invoke/scripts/'
        f'dsl_check_entry.py" --operator <Op> {root}/proto/<stem>_proto.py '
        "design/ACLNN-CONTRACT.md. Require exit 0.",
        "Use module-level stateless Owner().method(...) without __init__ or __new__. "
        "Specialize inside @host. Keep data-dependent dispatch inside the kernel "
        "for matching signatures.",
        "Derive dimensions, loops and tails at runtime. Query launch capacity on device. "
        "Keep every legal input routable after merge.",
        "Expand starred arguments. Check every cbd.compile binding against the corresponding "
        "@host AST for slot count, order and kinds. "
        "Exercise each binding with the recorded interpreter.",
        "Start small per path. Check a second shape for repeated specialization. "
        "Compare recurring compiler issues with accepted sibling prototypes if available, "
        "without waiting or reusing results.",
    ]


def _whitebox_proto_runs(tests):
    return [
        f"In {tests}/run.py import torch_npu before importlib loads --module FILE. "
        "Use the public entry on real NPU tensors and synchronize. "
        "Keep replay read-only and independent of private symbols.",
        "Default to full CSV. Run --basic here on each distinct path. "
        "Reserve full execution for whitebox-100pct except when debugging.",
        "After import, resolve the loaded module.__file__ and require it equals the "
        "resolved --module path. Print exactly one MODULE_PATH <absolute path> and one "
        "MODULE_SHA256 <hex digest of that file> on separate lines, then the device. "
        "Save and reuse the exact generated inputs for arbitration, including custom "
        "random values. Flush each case start and elapsed time. Keep per-ID mixed results "
        "and rerun only numeric failures on the same inputs with TTK cross_check and "
        "$WORK_DIR/ttk.conf.yaml. Log both verdicts and the provider. Print CASE_PASS "
        "<case_id> exactly once after final success. Exit nonzero for errors, skips or "
        "incomplete coverage.",
        "Measure each planned property on synchronized outputs. Log bounds and errors. "
        "Separate independent reference rounding drift from device aggregate error. "
        "Fail any violation.",
        "For empty tensors trace the selected guard and reachable helpers against a "
        "nonempty control. Distinguish launch suppression from a launched kernel "
        "skipping data access.",
    ]


def _whitebox_proto_task(key, root, tests, probes, design, scope, cases):
    return task(
        f"branch-{key}-proto-bringup",
        f"Bring up {key} in JIT mode on the NPU",
        f"Write {root}/proto/<stem>_proto.py and {tests}/run.py. "
        f"Verify basic cases on the target NPU. {PRECISION_GUIDE}",
        _whitebox_proto_setup(design, probes, root) + _whitebox_proto_runs(tests),
        [
            "Require one @opkit.aclnn entry without torch_npu imports. Computational paths "
            "require matching @aot.export, @cbd.kernel, stateless @cbd.host, build_program "
            "with TensorSpec/Dim, runtime launch capacity and get_block_num().",
            "Independently rerun $SKILLS/ops-registry-invoke/scripts/dsl_check_entry.py on the "
            "--basic computational module. Require exit 0. Trace every runtime provider to its "
            "own compile binding and verify host-params.",
            "Trace the selected prototype operations to the execution units in the branch design. "
            "Check JIT handoffs on the target. An exclusion guard never proves an excluded unit. "
            "Keep AOT-only proof for publication.",
            "For documented no-launch paths verify the actual NPU entry, output metadata and "
            "absence of device work. Guarded launches still need computational checks. "
            "All paths require merged publication and replay.",
            f"Check that probes in {probes}/ are isolated, have no import-time launches, "
            "and finished within their timeouts. "
            "Check API probe logs and synchronized --basic results for the requested --module "
            "FILE. Reject unresolved JIT requirements, publication or device substitution.",
        ],
        scope + " Keep the cases, oracle and tolerances frozen.",
        cases["id"],
    )


def _whitebox_verify_task(key, root, tests, scope, proto):
    return task(
        f"branch-{key}-whitebox-100pct",
        f"Verify all whitebox cases for {key}",
        f"Run {tests}/run.py on the prototype with the recorded interpreter. "
        f"Write {tests}/REPORT.md. {PRECISION_GUIDE}",
        [
            f"From the work directory run the entire suite with --module {root}/proto/<stem>_proto.py. "
            f"Save stdout and stderr to {tests}/full.log. Require exit 0. "
            "Fix only implementation defects and rerun on failure.",
            f"In {tests}/REPORT.md write one line per JIT or JIT+AOT reference only: "
            "REF-01 JIT_PASS <unit from DESIGN.md> <all mapped case IDs separated by spaces> "
            "<observed path and result>. Compilation alone cannot pass. "
            f'Run "$PY" "$SKILLS/ops-registry-invoke/scripts/dsl_basis.py" jit --branch {key} '
            '--record --work-dir "$WORK_DIR" --skills "$SKILLS". '
            f"This writes {root}/evidence/implementation-evidence.json only.",
        ],
        [
            f'Run "$PY" "$SKILLS/ops-registry-invoke/scripts/dsl_basis.py" jit --branch {key} '
            '--work-dir "$WORK_DIR" --skills "$SKILLS" without --record. '
            "Require exit 0. Trace each JIT_PASS unit to the actual operations and measured "
            "cases. A Vector result cannot establish Cube behavior.",
            f"{tests}/REPORT.md and raw log prove all planned IDs of {key} passed against the independent "
            "golden on the NPU, N/N with N > 0. No skips, missing IDs or modified tolerances. "
            "Check exact CASE_PASS lines against case_id in cases.csv and verify unique "
            "MODULE_PATH and MODULE_SHA256 records from the actual imported module.",
            "Provide a reproducible command accepting --module FILE to replay the same frozen CSV on a merged module. "
            "A failure or zero executed cases must exit nonzero.",
            "Match the executed shapes and dtypes to the assigned branch classes and boundary IDs. "
            "Verify the log covers all numerical properties in the plan on actual device outputs. "
            "Separate aggregate bounds from per-element tolerances.",
        ],
        scope + " Keep the cases, oracle and tolerances frozen.",
        proto["id"],
    )


def _whitebox_prefix_tasks(key, root, tests, scope, ids, chain):
    proto = chain[-1]
    count = len(ids)
    percentages = [20, 50] if count > 100 else ([20] if count > 20 else [])
    if percentages:
        proto["approach"].append(
            "Also accept --limit N to run exactly the first N CSV rows."
        )
        proto["acceptance"].append(
            "Check --limit N restricts execution without changing any CSV."
        )
    for pct in percentages:
        limit = (count * pct + 99) // 100
        chain.append(
            task(
                f"branch-{key}-whitebox-{pct}pct",
                f"Verify the first {limit} planned cases for {key}",
                f"Run the cumulative {pct}% prefix on the target NPU. {PRECISION_GUIDE}",
                [
                    f'Run "$PY" {tests}/run.py --module {root}/proto/<stem>_proto.py --limit {limit}. '
                    f"Save output to {tests}/{pct}pct.log. Correct only prototype faults and repeat this prefix."
                ],
                [
                    f"Exit zero. Require exactly the first {limit} planned CASE_PASS IDs, no skips, "
                    "measured errors and the current module SHA256. Confirm earlier cases did not regress."
                ],
                scope + " Keep cases, runner, oracle and tolerances frozen.",
                chain[-1]["id"],
            )
        )


def whitebox_tasks(key, ids=None):
    root = f"branches/{key}"
    tests = f"{root}/whitebox"
    probes = f"{root}/proto/probes"
    scope = (
        f"Only write under $WORK_DIR/{root}/. Other branches and $WORK_DIR/op/ are read-only. "
        "JIT only, no AOT build or ACLNN Host implementation."
    )
    design = f"design/branches/DESIGN-BRANCH-{key}.md"
    cases = _whitebox_cases_task(key, tests, design, scope)
    proto = _whitebox_proto_task(key, root, tests, probes, design, scope, cases)
    verify = _whitebox_verify_task(key, root, tests, scope, proto)
    chain = [cases, proto]
    if ids is not None:
        _whitebox_prefix_tasks(key, root, tests, scope, ids, chain)
        verify["depends_on"] = [chain[-1]["id"]]
    return [*chain, verify]


def read_plan(text, keys):
    lines = re.findall(r"^case-ids:[ \t]*(.*)$", text, re.MULTILINE)
    if len(lines) != 1:
        raise ValueError("expected one case-ids JSON object in WhiteboxPlan.md")

    def unique_object(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError("duplicate case-ids branch")
        return dict(pairs)

    entries = json.loads(lines[0], object_pairs_hook=unique_object)
    if not isinstance(entries, dict) or list(entries) != keys:
        raise ValueError("case-ids must follow BranchCatalog order")
    seen = set()
    for key, ids in entries.items():
        if not isinstance(ids, list) or not ids:
            raise ValueError(f"empty case list for {key}")
        for value in ids:
            is_valid_str = (
                isinstance(value, str) and bool(value) and value == value.strip()
            )
            if not is_valid_str or value in seen:
                raise ValueError(f"invalid or duplicate case ID for {key}")
            seen.add(value)
    return entries


def build_graph(stage, catalog, plan=None):
    keys = branch_keys(catalog)
    if stage == "design":
        return {"nodes": [design_task(key) for key in keys]}
    ids = read_plan(plan, keys) if plan is not None else {}
    return {
        "nodes": [node for key in keys for node in whitebox_tasks(key, ids.get(key))]
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("design", "whitebox"))
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument(
        "--check",
        action="store_true",
        help="check the existing subgraph without writing",
    )
    args = parser.parse_args()
    src = args.work_dir / "design/BranchCatalog.md"
    dest = args.work_dir / ".workflow" / f"{args.stage}-sub-graph.yaml"
    plan = src.with_name("WhiteboxPlan.md")
    graph = build_graph(
        args.stage,
        src.read_text(encoding="utf-8"),
        plan.read_text(encoding="utf-8") if args.stage == "whitebox" else None,
    )
    rendered = yaml.safe_dump(graph, sort_keys=False, allow_unicode=True)
    if args.check:
        if not dest.is_file() or dest.read_text(encoding="utf-8") != rendered:
            parser.error(f"{dest} differs from the catalog expansion; regenerate it")
    else:
        dest.write_text(rendered, encoding="utf-8")
    emit(f"{dest}: {len(graph['nodes'])} tasks")


if __name__ == "__main__":
    main()
