#!/usr/bin/env python3
# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""CPU-only cost estimation for fixed Ascend workloads."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from estimation.backends import estimate, validate
from estimation.plan import attach, feedback, freeze_service_requests, select_template
from estimation.records import (
    cached_estimate,
    canonical,
    normalize,
    read_json,
    unknown,
    write_json,
)
from estimation.sources import (
    GITHUB_API,
    GITCODE_API,
    ORIGIN,
    PYPI,
    Toolchain,
    message,
    windows_linux,
)
from estimation.physical_handoff import import_physical
from estimation.plan_semantics import (
    OP_TIMING_NOT_SEPARATE,
    DuplicatePlanKey,
    load_semantic_plan,
    plan_diagnostics,
)
from estimation.schedule_feedback import (
    load_schedule_plan,
    read_validation,
    timing_basis,
    validation_feedback,
)


def from_json(data):
    try:
        value = json.loads(data)
    except json.JSONDecodeError:
        value = [json.loads(line) for line in data.splitlines() if line.strip()]
    return value if isinstance(value, list) else [value]


def requests(path):
    data = (
        sys.stdin.buffer.read().decode("utf-8-sig")
        if path == "-"
        else Path(path).read_text(encoding="utf-8-sig")
    )
    return from_json(data)


def emit_json(text, *, file=None):
    stream = sys.stdout if file is None else file
    stream.writelines((text, "\n"))


def prepare_windows_batch(valid, chain):
    if os.name == "nt":
        needs_vector = any(
            row["work"]["kind"] == "vector" or row["work"].get("fallback_instructions")
            for _, row in valid
        )
        local_vector = chain.vector() if needs_vector else None
        kinds = {"physical", "matmul", "move", "vf_stream"}
        if needs_vector and not local_vector:
            kinds.add("vector")
        op_rows = [row for _, row in valid if row["work"]["kind"] in kinds]
        if op_rows:
            args = (
                ["--offline"]
                if chain.offline
                else ["--refresh"]
                if chain.refresh
                else []
            )
            fallback = (
                ["--no-fallback"] if local_vector or not chain.allow_fallback else []
            )
            try:
                response = windows_linux(
                    [*args, "batch", *fallback, "-"], canonical(op_rows), 360
                )
                report = json.loads(response.stdout)
                chain.remote_results = {
                    item["request_id"]: item for item in report["results"]
                }
                chain.notes.extend(report["notes"])
            except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
                chain.notes.append(f"WSL OpModel: {message(error)}")
                chain.remote_results = dict.fromkeys(
                    [row["request_id"] for row in op_rows],
                    {"status": "unknown", "reason": message(error)},
                )


def batch_summary(results, chain):
    # Detect mixed implementations in comparisons within one model family.
    grouped = {}
    for row in results:
        if row["status"] == "ok" and row.get("comparison"):
            tool = row["tool"]
            grouped.setdefault(
                (
                    row["comparison"],
                    row["scope"],
                    row.get("engine"),
                    row["hardware"]["variant"],
                ),
                set(),
            ).add(json.dumps(tool, sort_keys=True))
    rejected = [
        "/".join(str(value) for value in group)
        for group, values in grouped.items()
        if len(values) > 1
    ]
    return {
        "version": 3,
        "results": results,
        "notes": chain.notes,
        "mixed_comparisons": rejected,
        "comparison_status": "reestimate_affected_candidates"
        if rejected
        else "consistent",
    }


def batch(rows, chain):
    results, identities, valid = [], set(), []
    for row in rows:
        try:
            row = normalize(row)
            if row["request_id"] in identities:
                raise ValueError("duplicate request_id")
            identities.add(row["request_id"])
            validate(row)
        except (ValueError, TypeError, KeyError, AttributeError, SyntaxError) as error:
            results.append(
                unknown(row if isinstance(row, dict) else {}, error, "invalid")
            )
            continue
        valid.append((len(results), row))
        results.append(None)

    def cached(req, tool, run):
        return cached_estimate(req, tool, chain.root, run)

    prepare_windows_batch(valid, chain)

    for index, row in valid:
        try:
            result = estimate(chain, row, cached)
        except Exception as error:
            result = unknown(row, message(error))
        results[index] = result

    return batch_summary(results, chain)


def probe_windows(chain, op, answers, diagnostics):
    args = ["--offline"] if chain.offline else []
    if chain.refresh:
        args.append("--refresh")
    try:
        result = windows_linux([*args, "doctor", *sorted(op)], timeout=330)
        remote = json.loads(result.stdout)
        answers.update(remote["capabilities"])
        diagnostics.update(remote.get("diagnostics", {}))
        chain.notes.extend(remote["notes"])
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        chain.notes.append(f"WSL OpModel: {message(error)}")
        for capability in op:
            chain.failure(capability, "probe_failed", chain.notes[-1])
            answers[capability] = None


def doctor(chain, capabilities):
    answers, diagnostics = {}, {}

    def check(capability):
        try:
            source = (
                chain.vector() if capability == "vector" else chain.opmodel(capability)
            )
            answers[capability] = source[1] if source else None
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            chain.failure(capability, "probe_failed", message(error))
            answers[capability] = None

    if "vector" in capabilities:
        check("vector")
    op = set(capabilities) & {"physical", "vf_stream"}
    if os.name == "nt" and "vector" in capabilities and not answers["vector"]:
        op.add("vector")
    if os.name == "nt" and op:
        probe_windows(chain, op, answers, diagnostics)

    else:
        for capability in sorted(op):
            check(capability)
    for capability, identity in answers.items():
        if capability not in diagnostics:
            diagnostics[capability] = chain.diagnostic(capability, identity)
    return {
        "version": 3,
        "capabilities": answers,
        "diagnostics": diagnostics,
        "offline": chain.offline,
        "notes": chain.notes,
        "selection": chain.state(),
        "sources": [ORIGIN, GITCODE_API, GITHUB_API, PYPI],
        "limitations": [
            "CPU offline estimation only",
            "formula backend requires paired standalone upstream source",
            "a local service cannot determine an invocation timeline",
        ],
    }


def add_batch_options(cmds):
    check = cmds.add_parser(
        "doctor", help="Discover tools and report available estimator interfaces."
    )
    check.add_argument(
        "capability",
        nargs="*",
        metavar="CAPABILITY",
        help="vector, physical, or vf_stream (default: all)",
    )
    run = cmds.add_parser(
        "batch", help="Estimate fixed requests from JSON array or JSONL."
    )
    run.add_argument("input", help="Input file or - for stdin")
    run.add_argument("--out", type=Path)
    run.add_argument(
        "--plan",
        type=Path,
        help="Bind priced services to the revision's physical tiling before cache lookup.",
    )
    run.add_argument(
        "--no-fallback",
        action="store_true",
        help="Report unavailable preferred source directly.",
    )


def add_plan_options(cmds):
    bind = cmds.add_parser(
        "bind", help="Attach local service costs by plan, work and event identity."
    )
    bind.add_argument("plan", type=Path)
    bind.add_argument("requests", type=Path)
    bind.add_argument("results", type=Path)
    bind.add_argument("--out", type=Path, required=True)
    bind.add_argument(
        "--use-window",
        metavar="REQUEST_ID",
        help="Use a complete verified plan-scope trace for the template clock.",
    )
    report = cmds.add_parser(
        "feedback",
        help="Summarize fixed plan evidence and changes from an earlier revision.",
    )
    report.add_argument("plan", type=Path)
    report.add_argument("analysis", nargs="?", help=argparse.SUPPRESS)
    report.add_argument("--template", help="Select a template in a bundle.")
    report.add_argument("--previous", type=Path)
    report.add_argument(
        "--validation",
        type=Path,
        help="Current shared validation report for a contract plan.",
    )
    schedule = cmds.add_parser(
        "schedule-feedback",
        help="Check shared validation results and review the declared time basis.",
    )
    schedule.add_argument("plan", type=Path)
    schedule.add_argument("validation", type=Path)
    schedule.add_argument("--template", help="Select a template in a bundle.")
    schedule.add_argument("--out", type=Path)


def add_validation_options(cmds):
    verify = cmds.add_parser(
        "check-plan",
        help="Check the semantic IDs and physical transfer coverage of a v3 plan.",
    )
    verify.add_argument("plan", type=Path)
    verify.add_argument(
        "--strict", action="store_true", help="Require the current producer fields."
    )
    verify.add_argument(
        "--require-tiling",
        action="store_true",
        help="Require declared complete tiling and resolvable references. Physical feasibility is not checked.",
    )
    source = cmds.add_parser(
        "import-physical",
        help="Bind services from an archived OpModel physical result.",
    )
    source.add_argument("plan", type=Path)
    source.add_argument("result", type=Path)
    source.add_argument(
        "manifest", type=Path, help="Expected model_version and artifact_sha256 map."
    )
    source.add_argument("--template")
    source.add_argument("--out", type=Path, required=True)


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--offline",
        action="store_true",
        help="Use existing tools and snapshots without network access.",
    )
    mode.add_argument(
        "--refresh",
        action="store_true",
        help="Check upstream notices and available compatible tools.",
    )
    parser.add_argument(
        "--cache",
        type=Path,
        default=Path.home() / ".cache/ascend-mega-kernel-design",
        help="Optional independent cache directory for verification.",
    )
    cmds = parser.add_subparsers(dest="command", required=True)
    add_batch_options(cmds)

    add_plan_options(cmds)

    add_validation_options(cmds)

    args = parser.parse_args()
    return parser, args


def run_batch(chain, args):
    chain.allow_fallback = not args.no_fallback
    rows = requests(args.input)
    if args.plan:
        rows = freeze_service_requests(load_semantic_plan(args.plan), rows)
    value = batch(rows, chain)
    if args.out:
        write_json(args.out, value)
        value = {
            "output": str(args.out),
            "counts": {
                state: sum(r["status"] == state for r in value["results"])
                for state in ("ok", "unknown", "invalid")
            },
            "notes": value["notes"],
            "mixed_comparisons": value["mixed_comparisons"],
        }
    return value


def bind_plan(args):
    results = read_json(args.results)
    if results.get("mixed_comparisons"):
        raise ValueError(
            "comparison must be re-estimated with one cost basis before binding"
        )
    if (args.out / "plan.json").resolve() == args.plan.resolve():
        raise ValueError(
            "choose a separate output directory to preserve the input plan"
        )
    plan, costs = attach(
        load_semantic_plan(args.plan),
        [normalize(row) for row in requests(str(args.requests))],
        results["results"],
        args.use_window,
    )
    write_json(args.out / "plan.json", plan)
    write_json(args.out / "costs.json", costs)
    value = {"costs": len(costs["costs"]), "output": str(args.out)}
    return value


def import_results(args):
    if (args.out / "plan.json").resolve() == args.plan.resolve():
        raise ValueError(
            "choose a separate output directory to preserve the input plan"
        )
    manifest = read_json(args.manifest)
    plan, evidence = import_physical(
        load_semantic_plan(args.plan),
        args.result,
        manifest["model_version"],
        manifest["artifact_sha256"],
        args.template,
    )
    write_json(args.out / "plan.json", plan)
    write_json(args.out / "evidence-index.json", evidence)
    value = {
        key: evidence[key]
        for key in ("mapped", "trace_events", "covered_cores", "unmapped_plan")
    }
    value["output"] = str(args.out)
    return value


def check_plan(args):
    try:
        plan = load_semantic_plan(args.plan)
    except DuplicatePlanKey as error:
        diagnostics = [
            {
                "level": "error",
                "code": "DUPLICATE_JSON_KEY",
                "path": "$",
                "message": str(error),
            }
        ]
    else:
        diagnostics = plan_diagnostics(
            plan,
            strict=args.strict or args.require_tiling,
            require_tiling=args.require_tiling,
        )
    ok = all(row["level"] != "error" for row in diagnostics)
    conditional = any(
        row.get("code") == OP_TIMING_NOT_SEPARATE
        or (row.get("level") == "warning" and row.get("code", "").startswith("TILING_"))
        for row in diagnostics
    )
    status = "invalid" if not ok else "conditional" if conditional else "ok"
    emit_json(
        json.dumps(
            {
                "status": status,
                "diagnostics": diagnostics,
                "tiling_check": "declarations_and_references_only",
                "physical_feasibility": "not_checked",
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if ok else 1


def report_feedback(args):
    plan, source_digest = load_schedule_plan(args.plan)
    current = select_template(plan, args.template)
    if not args.validation and "schedule_contract" in current:
        raise ValueError(
            "contract plan requires the current swimlane.py validate report"
        )
    legality = None
    if args.validation:
        legality = validation_feedback(
            plan, load_semantic_plan(args.validation), source_digest, current["id"]
        )
        if legality["status"] == "invalid":
            emit_json(json.dumps({"schedule_validation": legality}, ensure_ascii=False))
            return 2
    value = feedback(
        current,
        previous=load_semantic_plan(args.previous) if args.previous else None,
    )
    value["input_sha256"] = source_digest
    if legality:
        value["schedule_validation"] = legality
    else:
        value["timing_basis"] = timing_basis(current)
    if args.analysis:
        # Archived render output is not bound to the input bytes.
        value["analysis_ignored"] = "Use swimlane.py query PLAN summary"
    emit_json(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False))
    return 0


def schedule_feedback(args):
    value = read_validation(args.plan, args.validation, args.template)
    if args.out:
        if args.out.resolve() in {args.plan.resolve(), args.validation.resolve()}:
            raise ValueError("choose a different feedback output path")
        write_json(args.out, value)
    emit_json(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False))
    return 2 if value["status"] == "invalid" else 0


def main():
    parser, args = parse_args()

    chain = Toolchain(
        args.cache.resolve(), args.offline, args.refresh, args.command == "doctor"
    )
    if args.command == "doctor":
        choices = args.capability or ["vector", "physical", "vf_stream"]
        if set(choices) - {"vector", "physical", "vf_stream"}:
            parser.error("expected vector, physical or vf_stream")
        value = doctor(chain, choices)
    elif args.command == "batch":
        value = run_batch(chain, args)

    elif args.command == "bind":
        value = bind_plan(args)

    elif args.command == "feedback":
        return report_feedback(args)

    elif args.command == "schedule-feedback":
        return schedule_feedback(args)

    elif args.command == "check-plan":
        return check_plan(args)

    else:
        value = import_results(args)

    emit_json(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
            sys.stderr.reconfigure(encoding="utf-8")
        sys.exit(main())
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
    ) as error:
        emit_json(
            json.dumps(
                {"status": "error", "reason": message(error)}, ensure_ascii=False
            ),
            file=sys.stderr,
        )
        sys.exit(1)
