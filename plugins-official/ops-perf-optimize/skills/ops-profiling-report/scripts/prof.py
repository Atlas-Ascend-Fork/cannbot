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

"""Query existing Ascend profiling data and tools. SVG output is opt-in."""

import argparse
import csv
import json
import logging
import sqlite3
import subprocess
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import prof_status
import prof_tools


def _address(value):
    address = int(value, 16 if value.lower().startswith("0x") else 10)
    if not 0 <= address < (1 << 64):
        raise argparse.ArgumentTypeError("expected an unsigned 64-bit address")
    return address


def nonnegative(value):
    n = int(value)
    if n < 0:
        raise argparse.ArgumentTypeError("expected a non-negative integer")
    return n


INPUT_ERRORS = (
    OSError,
    ValueError,
    csv.Error,
    sqlite3.Error,
    RecursionError,
    OverflowError,
)


def _default_view(args, has_blocks, timing, by_launch):
    if args.manifest is not None:
        view = "evidence" if args.command == "compare" else "samples"
    elif args.address is not None:
        view = "pc"
    elif args.pair is not None:
        view = "markers"
    elif has_blocks:
        view = "blocks"
    elif timing:
        view = "intervals"
    elif args.svg:
        view = "blocks"
    elif by_launch or args.capture is not None:
        view = "launches"
    elif args.core is not None:
        view = "hotspots"
    else:
        view = "evidence" if args.command == "compare" else "inventory"
    return view


def _validate_view(args, view, by_launch):
    table_supported = args.manifest is not None or view in (
        "activity",
        "pc",
        "markers",
        "sim-coverage",
    )
    if args.table and (args.deep or not table_supported):
        raise ValueError(
            "--table supports manifest, activity, pc, markers or sim-coverage without --deep"
        )
    if args.address is not None and view != "pc":
        raise ValueError("--address selects a PC in --view pc")
    if args.pair is not None and view != "markers":
        raise ValueError("--pair selects two IDs in --view markers")
    if args.manifest is not None:
        if len(args.path) != 1 or view not in ("samples", "evidence"):
            raise ValueError("--manifest takes one root and a samples or evidence view")
        if by_launch or any(
            v is not None for v in (args.label, args.member, args.capture)
        ):
            raise ValueError(
                "manifest rows supply labels and locations; pass paths directly for launch selectors"
            )


def _validate_inputs(args, view):
    if args.capture is not None and view not in (
        "launches",
        "samples",
        "blocks",
        "activity",
        "pc",
        "markers",
        "sim-coverage",
    ):
        raise ValueError(
            "--capture selects a capture for launches, samples, blocks, activity, pc, markers or sim-coverage"
        )
    if args.member is not None and view in ("launches", "intervals", "markers"):
        raise ValueError("pass a CSV or trace path directly for this view")
    if args.core is not None and view not in ("hotspots", "markers", "sim-coverage"):
        raise ValueError("--core selects a core in hotspots, markers or sim-coverage")
    if args.trace and len(args.trace) != len(args.path):
        raise ValueError("supply one --trace per block input, in input order")
    if args.svg and view not in ("blocks", "intervals"):
        raise ValueError("--svg renders blocks or intervals")
    if args.title and not args.svg:
        raise ValueError("--title names an SVG; specify --svg FILE")
    if args.label and len(args.label) not in (1, len(args.path)):
        raise ValueError("supply a shared --label or one label per input")


def _choose_view(args):
    if not 0 < args.limit < sys.maxsize:
        raise ValueError("--limit must be a positive, representable list size")
    block_options = (args.columns, args.where, args.group_by, args.stats, args.sort)
    has_blocks = any(v is not None for v in block_options) or args.trace
    time_options = (args.kind, args.channel, args.window, args.after)
    timing = any(v is not None for v in time_options) or args.partial
    by_launch = args.name is not None or args.occurrence is not None
    view = args.view or _default_view(args, has_blocks, timing, by_launch)

    # Do not return an unfiltered result if a selector cannot apply.
    _validate_view(args, view, by_launch)
    if has_blocks and view != "blocks":
        raise ValueError("column filters, grouping and --trace apply to --view blocks")
    if timing and not args.trace and view != "intervals":
        raise ValueError("specify --view intervals or a --trace for time queries")
    if by_launch and view not in ("launches", "samples"):
        raise ValueError("--name and --occurrence select launches or samples")
    _validate_inputs(args, view)
    return view


def _path(path):
    path = path.expanduser().resolve(strict=True)
    if not (path.is_dir() or path.is_file()):
        raise ValueError(f"expected a regular file or directory: {path}")
    return path


def _intervals(path, args, limit):
    import prof_intervals

    return prof_intervals.query(
        path,
        kind=args.kind,
        channel=args.channel,
        window=args.window,
        after=args.after,
        partial=args.partial,
        limit=limit,
    )


def _single(path, args, view, limit):
    if view == "inventory":
        return _inventory(path, args)
    if view == "markers":
        import prof_markers

        return prof_markers.query(path, pair=args.pair, core=args.core, limit=limit)
    if view == "sim-coverage":
        import prof_sim_coverage

        return prof_sim_coverage.query(
            path, member=args.member, core=args.core, limit=limit
        )
    if view == "activity":
        import prof_activity

        return dict(
            view=view,
            path=str(path),
            **prof_activity.summarize(path, member=args.member),
        )
    if view == "blocks":
        import prof_blocks

        return prof_blocks.query(
            path,
            member=args.member,
            columns=args.columns,
            where=args.where,
            group_by=args.group_by,
            stats=args.stats,
            sort=args.sort,
            limit=limit,
        )
    if view == "intervals":
        return _intervals(path, args, limit)
    if view == "launches":
        import prof_launches

        return prof_launches.query(
            path,
            name=args.name,
            occurrence=args.occurrence,
            capture=args.capture,
            limit=limit,
        )
    if view == "hotspots":
        import prof_hotspots

        return prof_hotspots.query(
            path, member=args.member, core=args.core, limit=limit
        )
    import prof_metrics

    return prof_metrics.query(
        path, view=view, member=args.member, address=args.address, limit=limit
    )


def _inventory(path, args):
    import prof_index

    return prof_index.inspect_path(
        path, deep=args.deep, limit=args.limit, member=args.member
    )


def _one(path, label, trace, view, args, panels):
    path = _path(path)
    if (
        view in ("blocks", "activity", "pc", "markers", "sim-coverage")
        and args.capture is not None
    ):
        root = path if path.is_dir() else path.parent
        target = _path(root / args.capture)
        if not target.is_relative_to(root):
            raise ValueError("--capture must be within the supplied root")
        path = target
    # Parse once. A plot may include more rows than the text preview.
    size = max(args.limit, 4096) if args.svg else args.limit
    data = _single(path, args, view, size)
    if view in ("pc", "markers", "sim-coverage"):
        data["performance_eligible"] = False
    if args.label:
        data["label"] = label
    if args.deep and view != "inventory":
        data["inventory"] = _inventory(path, args)
    if trace:
        try:
            data["timeline"] = _intervals(_path(trace), args, size)
        except INPUT_ERRORS as exc:
            data["timeline"] = {
                "status": "failed",
                "path": str(trace),
                "reason": str(exc),
            }
        if data["timeline"].get("status") not in ("available", "ok"):
            data["status"] = "partial"
    if args.svg:
        panel = {"label": label, view: data}
        if trace:
            panel["intervals"] = data["timeline"]
        panels.append(panel)
    return data


def _preview_blocks(data, limit, brief):
    rows = data.get("rows", [])
    if len(rows) > limit:
        data.update(rows=rows[:limit], truncated=True)
    if "groups" in data:
        data["groups"] = data["groups"][:limit]
    for counts in data.get("distribution", {}).values():
        if len(counts.get("blocks", [])) > limit:
            counts["blocks"] = counts["blocks"][:limit]
            counts["truncated"] = True
        if brief:
            counts.pop("blocks", None)
    if brief and data.get("selected_columns"):
        data.pop("columns", None)
        data.pop("rows", None)
        data["rows_omitted"] = True


def _preview_pipelines(data, limit, brief):
    for key in ("pipelines", "clocks", "overlaps"):
        if len(data.get(key, [])) > limit:
            data[key] = data[key][:limit]
            data["truncated"] = True
    for row in data["pipelines"]:
        if len(row.get("intervals", [])) > limit:
            row.update(intervals=row["intervals"][:limit], truncated=True)
        if brief:
            row.pop("intervals", None)
            row.pop("samples", None)


def _preview(data, limit, brief):
    """Limit the JSON view after rendering. Never truncate inputs to statistics."""
    if brief and data.get("view") == "activity":
        import prof_activity

        prof_activity.compact(data)
    if data.get("view") == "blocks":
        _preview_blocks(data, limit, brief)
    if brief and data.get("samples") and "manifest" not in data:
        fields = (
            "id",
            "label",
            "name",
            "pid",
            "device",
            "duration_us",
            "line",
            "source",
            "member",
            "duplicate_of",
            "conflict",
        )
        data["samples"] = [{k: r[k] for k in fields if k in r} for r in data["samples"]]
    if "pipelines" in data:
        _preview_pipelines(data, limit, brief)
    if "timeline" in data:
        _preview(data["timeline"], limit, brief)
    if brief and "pmu" in data:
        for value in data["pmu"].get("pipes", {}).values():
            value.pop("sources", None)
    for item in data.get("runs", []):
        _preview(item, limit, brief)


def _presentation(view):
    if view == "pc":
        import prof_pc_display

        return prof_pc_display
    if view == "sim-coverage":
        import prof_sim_coverage

        return prof_sim_coverage
    if view == "markers":
        import prof_markers

        return prof_markers
    return None


def _render(data):
    module = _presentation(data.get("view"))
    if not module:
        import prof_table

        return prof_table.render(data)
    if "runs" not in data:
        return module.table(data)
    rows = []
    for run in data["runs"]:
        name = json.dumps(run.get("label"), ensure_ascii=False)
        detail = (
            module.table(run)
            if run.get("view")
            else json.dumps(run, ensure_ascii=False)
        )
        rows.append(f"[{name}]\n{detail}")
    return "\n".join(rows)


def inspect(args):
    data = _inspect(args)
    if (args.table or args.brief) and (module := _presentation(data.get("view"))):
        if args.table:
            return data
        if "runs" not in data:
            return module.compact(data)
        data["runs"] = [
            module.compact(item) if item.get("view") else item for item in data["runs"]
        ]
        return data
    if args.brief or args.svg or args.table:
        _preview(data, args.limit, args.brief or args.table)
    return data


def _inspect_batch(args, paths, view):
    if args.manifest is not None:
        import prof_compare

        data = prof_compare.batch(
            _path(paths[0]),
            _path(args.manifest),
            view=view,
            limit=args.limit,
            brief=args.brief or args.table,
        )
    elif view == "samples":
        import prof_samples

        data = prof_samples.query(
            paths,
            labels=args.label,
            name=args.name,
            capture=args.capture,
            occurrence=args.occurrence,
            member=args.member,
            limit=args.limit,
        )
    else:
        import prof_compare

        data = prof_compare.query(
            paths, labels=args.label, member=args.member, limit=args.limit
        )
    if args.deep:
        data["inventory"] = []
        for path in paths:
            try:
                data["inventory"].append(_inventory(_path(path), args))
            except INPUT_ERRORS as exc:
                data["inventory"].append(
                    {"path": str(path), "status": "failed", "reason": str(exc)}
                )
    return data


def _combine_runs(runs, view):
    if len(runs) == 1:
        return runs[0]
    statuses = {run["status"] for run in runs}
    if statuses <= {"available", "ok"}:
        status = "ok"
    elif statuses == {"failed"}:
        status = "failed"
    else:
        status = "partial"
    return {"view": view, "status": status, "runs": runs}


def _inspect(args):
    view = _choose_view(args)
    paths = [p.expanduser() for p in args.path]
    if view in ("samples", "evidence"):
        return _inspect_batch(args, paths, view)
    panels, runs = [], []
    for i, path in enumerate(paths):
        label = args.label[i % len(args.label)] if args.label else str(path)
        try:
            item = _one(
                path, label, args.trace[i] if args.trace else None, view, args, panels
            )
        except INPUT_ERRORS as exc:
            if len(paths) == 1:
                raise
            item = {"status": "failed", "reason": str(exc), "path": str(path)}
            if args.svg:
                panels.append({"label": label, view: item})
        if len(paths) > 1:
            item.update(label=label)
            item.setdefault("path", str(path))
        runs.append(item)
    result = _combine_runs(runs, view)
    if args.svg:
        import prof_svg

        try:
            result["svg"] = str(prof_svg.write(args.svg, panels, title=args.title))
        except INPUT_ERRORS as exc:
            result["svg_error"] = str(exc)
            if result.get("status") != "failed":
                result["status"] = "partial"
    return result


def _view_options(query):
    query.add_argument(
        "--table",
        action="store_true",
        help="Compact text for --manifest or --view activity, pc, markers, sim-coverage",
    )
    query.add_argument(
        "--brief",
        action="store_true",
        help="Compact JSON for groups, evidence, samples, intervals and PC previews. "
        "PC rows keep addresses and counters, omitting register details.",
    )
    query.add_argument(
        "path",
        type=Path,
        nargs="+",
        help="Existing files, archives or collection roots. "
        "Pass multiple PC reports as separate paths for independent results in input order.",
    )
    query.add_argument(
        "--view",
        choices=(
            "inventory",
            "launches",
            "pc",
            "markers",
            "sim-coverage",
            "pipes",
            "hotspots",
            "blocks",
            "activity",
            "samples",
            "intervals",
            "evidence",
        ),
        help="inspect defaults to inventory (samples with --manifest), compare to evidence. "
        "pc: msopprof visualize_data.bin or npu-compute summary.db, .npu-rep "
        "(PcSampling, SourceCounter or both) or PcSampling CSV. "
        "markers: timestamp CSV. sim-coverage: NPUSim input events. "
        "activity: Cube/SIMT/SIMD populations. blocks accepts filters and grouping.",
    )


def _selector_options(query):
    query.add_argument(
        "--manifest",
        type=Path,
        metavar="CSV",
        help="Existing case index (path or path_under_raw, optional case, purpose, tool, "
        "flags, warmup, replay, log). Inspect device samples or compare samples, "
        "block activity and trace coverage.",
    )
    query.add_argument(
        "--label", action="append", help="A common case label, or repeat once per input"
    )
    query.add_argument(
        "--deep", action="store_true", help="Include schema, units and row coverage"
    )
    query.add_argument("--member", help="Choose a leaf or file from the inventory")
    query.add_argument(
        "--limit",
        type=int,
        default=20,
        help="At most N rows per list (default 20). For pc, limit hotspots and "
        "instructions separately per input, keeping report totals.",
    )
    query.add_argument(
        "--name", help="Search launch names; partial matches are candidates only"
    )
    query.add_argument("--capture", help="Restrict to a capture path")
    query.add_argument(
        "--occurrence", type=nonnegative, help="Zero-based within the launch group"
    )
    query.add_argument(
        "--core",
        type=nonnegative,
        help="Core number for hotspots, markers or sim-coverage",
    )
    query.add_argument(
        "--address",
        type=_address,
        help="PC in decimal or 0x hex. Filter displayed rows, retaining report totals.",
    )
    query.add_argument(
        "--pair",
        nargs=2,
        metavar=("START_ID", "END_ID"),
        help="Cycle intervals between marker IDs within one execution on one core",
    )


def _block_options(query):
    blocks = query.add_argument_group("Per-block metrics")
    blocks.add_argument(
        "--columns", help="Comma-separated names; qualify as Table.column if ambiguous"
    )
    blocks.add_argument(
        "--where",
        action="append",
        help="Repeat filters, e.g. 'aic_cube_total_instr_number>0'",
    )
    blocks.add_argument(
        "--group-by", help="Column names or conditions, e.g. 'aiv_simt_instructions>0'"
    )
    blocks.add_argument(
        "--stats", help="Comma-separated count,sum,min,max,mean,median,std,pXX"
    )
    blocks.add_argument(
        "--sort", help="Comma-separated fields, --sort=-FIELD for descending order"
    )


def _time_options(query):
    time = query.add_argument_group("Time intervals")
    time.add_argument(
        "--kind",
        choices=("msopprof", "msprof", "npusim"),
        help="Override trace format detection",
    )
    time.add_argument("--channel", help="A trace channel or BIU group")
    time.add_argument(
        "--window",
        nargs=2,
        metavar=("START", "END"),
        help="Window in the original time units",
    )
    time.add_argument(
        "--after", help="Show activity after the last interval of this pipeline"
    )
    time.add_argument(
        "--partial",
        action="store_true",
        help="Inspect usable fragments with coverage notes",
    )


def _plot_options(query):
    plot = query.add_argument_group("Optional plot")
    plot.add_argument("--svg", type=Path, help="New SVG for blocks or intervals")
    plot.add_argument("--title", help="SVG title")
    plot.add_argument(
        "--trace",
        type=Path,
        action="append",
        help="Pair each block input with a trace (repeat in order)",
    )


def _options(query):
    _view_options(query)
    _selector_options(query)
    _block_options(query)
    _time_options(query)
    _plot_options(query)
    query.set_defaults(handler=inspect)


def parser():
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = cli.add_subparsers(dest="command", required=True)
    prof_tools.add_parser(commands)
    for name, desc in (
        ("inspect", "Query existing data without launching an application"),
        ("compare", "Juxtapose measurements, counters and trace evidence"),
    ):
        _options(commands.add_parser(name, help=desc, allow_abbrev=False))
    prof_status.add_parser(commands)
    return cli


class _ResultHandler(logging.StreamHandler):
    """Surface write errors to the CLI instead of silently dropping a result."""

    def handleError(self, record):
        error = sys.exc_info()[1]
        if error is not None:
            raise error


def _emit_result(output):
    # Keep CLI data independent of application log levels and root handlers.
    handler = _ResultHandler(sys.stdout)
    record = logging.LogRecord("prof", logging.INFO, __file__, 0, output, (), None)
    try:
        handler.handle(record)
    except UnicodeEncodeError:
        # Binary reports can contain isolated UTF-16 surrogates.
        record.msg = output.encode("ascii", errors="backslashreplace").decode("ascii")
        handler.handle(record)


def main(argv=None, *, cli=None):
    if cli is None:
        cli = parser()
    args = cli.parse_args(argv)
    try:
        result = args.handler(args)
        if getattr(args, "table", False) and result.get("status") != "failed":
            output = _render(result)
        else:
            output = json.dumps(
                result,
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":") if getattr(args, "brief", False) else None,
            )
    except (
        OSError,
        RecursionError,
        OverflowError,
        ValueError,
        csv.Error,
        sqlite3.Error,
        subprocess.SubprocessError,
    ) as error:
        output = json.dumps(
            {"status": "failed", "reason": str(error)}, ensure_ascii=False
        )
        _emit_result(output)
        return 2
    _emit_result(output)
    return (
        2
        if result.get("status") in ("failed", "invalid_query") or "svg_error" in result
        else 0
    )


if __name__ == "__main__":
    cli = parser()
    cli.exit(main(cli=cli))
