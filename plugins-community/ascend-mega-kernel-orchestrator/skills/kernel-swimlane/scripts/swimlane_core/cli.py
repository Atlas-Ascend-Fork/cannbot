# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Calculate, validate, query or render an execution plan offline."""

import argparse
import hashlib
import sys
from pathlib import Path

from .plan import atomic_write, dumped, expand, parse_plan, read_plan
from .report import build, check_delivery_paths
from .validation_error import ScheduleError
from .validate import CheckedTemplate, check_input, report


def emit_output(data):
    sys.stdout.writelines([data])


def error_output(data):
    sys.stderr.writelines([data])


def validation(source):
    digest = None
    try:
        raw = source.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        checked = check_input(parse_plan(raw.decode("utf-8-sig")), expand)
    except (
        ValueError,
        OSError,
        TypeError,
        AttributeError,
        IndexError,
    ) as exc:
        failure = CheckedTemplate()
        failure.emit(
            "PLAN_INPUT", "error", str(exc), repair="Supply a readable JSON plan."
        )
        checked = [failure]
    return report(checked, digest)


def materialize(raw):
    from swimlane_core.schedule import resolve

    if not isinstance(raw, dict) or raw.get("version") != 3:
        raise ValueError("resolve requires a v3 plan or template bundle")
    if "templates" in raw:
        if not isinstance(raw["templates"], list):
            raise ValueError("expected an array of templates")
        result = dict(raw, templates=[resolve(t) for t in raw["templates"]])
    else:
        result = resolve(raw)
    # Resolve supplies timestamps, but it cannot waive any scheduling contract.
    for item in check_input(result, expand):
        if item.status == "invalid":
            first = next(d for d in item.diagnostics if d["severity"] == "error")
            raise ValueError(f"{first['code']}: {first['message']}")
    return result


def write_output(path, data, sources):
    if path is None:
        emit_output(data)
        return
    if path.is_symlink() or path.resolve() in {p.resolve() for p in sources}:
        raise ValueError("output must be distinct from the inputs")
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, data)


def publish(plan, output, delivery=True):
    raw = plan.read_bytes() if delivery else read_plan(plan)
    files, warnings = build(raw, delivery=delivery)
    root = output.resolve()
    source = plan.resolve()
    if delivery:
        check_delivery_paths(root, files)
    for rel, data in files.items():
        dest = (root / rel).resolve()
        same_input = delivery and dest == source
        if same_input and rel.name == "plan.json" and data.encode() == raw:
            continue
        if dest != root / rel or not dest.is_relative_to(root) or dest == source:
            raise ValueError(f"output path conflict: {rel}")
    for rel, data in files.items():
        dest = root / rel
        if dest != source:
            dest.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(dest, data)
    return {
        "entry": str(root / ("DESIGN.html" if delivery else "index.html")),
        "files": len(files),
        "warning_count": len(warnings),
        "warnings": warnings[:5],
    }


def compare_plans(before, after):
    from .facts import compare

    models = []
    for source in (before, after):
        raw = read_plan(source)
        if not isinstance(raw, dict) or raw.get("version") != 3 or "templates" in raw:
            raise ValueError("compare requires a single v3 template per input")
        (item,) = check_input(raw, expand)
        if item.status == "invalid":
            raise ValueError(
                next(d["message"] for d in item.diagnostics if d["severity"] == "error")
            )
        models.append(item.model)
    return compare(*models)


def parse_args(argv, legacy, query):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name, help_text in (
        ("resolve", "Materialize explicit rules as a fixed v3 execution plan."),
        ("validate", "Check a plan and report coverage and contract violations."),
        ("render", "Write an offline DESIGN.html and per-template attachments."),
    ):
        cmd = commands.add_parser(name, help=help_text, description=help_text)
        cmd.add_argument("plan", type=Path, help="JSON execution plan or bundle")
        cmd.add_argument(
            "--out",
            type=Path,
            required=name == "render",
            help="report directory"
            if name == "render"
            else "JSON file (default stdout)",
        )
        if legacy and name == "render":
            cmd.add_argument("--delivery", action="store_true")
    query.add_arguments(
        commands.add_parser("query", help="Read selected facts from a fixed plan.")
    )
    if legacy:
        cmp = commands.add_parser("compare")
        cmp.add_argument("before", type=Path)
        cmp.add_argument("after", type=Path)
        cmp.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    return args


def resolve_plan(args):
    plan = materialize(read_plan(args.plan))
    write_output(args.out, dumped(plan), [args.plan])
    if args.out:
        emit_output(
            dumped(
                {
                    "out": str(args.out),
                    "templates": len(plan.get("templates", [plan])),
                }
            )
        )


def validate_input(args):
    result = validation(args.plan)
    write_output(args.out, dumped(result), [args.plan])
    if args.out:
        emit_output(dumped({"status": result["status"], "out": str(args.out)}))
    return 2 if result["status"] == "invalid" else 0


def main(argv=None, *, legacy=False):
    from swimlane_core import query

    args = parse_args(argv, legacy, query)

    try:
        if args.action == "query":
            emit_output(dumped(query.run(args)))
        elif args.action == "render":
            emit_output(
                dumped(publish(args.plan, args.out, not legacy or args.delivery))
            )
        elif args.action == "compare":
            write_output(
                args.out,
                dumped(compare_plans(args.before, args.after)),
                [args.before, args.after],
            )
        elif args.action == "resolve":
            resolve_plan(args)

        elif args.action == "validate":
            return validate_input(args)

        return 0
    except ScheduleError as exc:
        error_output(dumped({"error": str(exc), "command": args.action, **exc.details}))
        return 2
    except (
        ValueError,
        OSError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        OverflowError,
        RecursionError,
    ) as exc:
        error_output(dumped({"error": str(exc), "command": args.action}))
        return 2
