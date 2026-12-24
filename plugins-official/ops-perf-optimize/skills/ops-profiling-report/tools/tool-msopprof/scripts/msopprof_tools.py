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

"""Inspect msopprof capabilities, CSV and visualize_data.bin, or prepare a timing report."""

import argparse
import csv
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from prof_launches import basic_location, basic_scope, basic_view, capture_path
from prof_msop_blocks import iter_blocks
from report_common import (
    measurements as measurements,
    add_brief_option,
    check_report_output,
    kernel_overview,
    receipt,
    write_report_files,
)


def find_tool(requested=None):
    candidates = [requested] if requested else []
    if not requested:
        homes = [os.environ.get(key) for key in ("ASCEND_HOME_PATH", "ASCEND_HOME")]
        for name, directory in (("msopprof", "msopprof"), ("msprof", "profiler")):
            candidates.append(name)
            candidates.extend(
                Path(h) / "tools" / directory / "bin" / name for h in homes if h
            )
    for name in candidates:
        found = shutil.which(str(name))
        if found:
            path = Path(found).resolve()
            return [str(path), "op"] if Path(name).name == "msprof" else [str(path)]
    raise ValueError(
        "msopprof / msprof op unavailable in the selected CANN environment"
    )


def capabilities(prefix):
    def query(option, timeout):
        return subprocess.run(
            [*prefix, option],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
        )

    help_run = query("--help", 30)
    help_text = help_run.stdout + help_run.stderr
    if help_run.returncode:
        raise ValueError("msopprof --help failed: " + help_text)
    try:
        run = query("--version", 3)
        version = {"returncode": run.returncode, "text": run.stdout + run.stderr}
    except (OSError, subprocess.TimeoutExpired) as error:
        version = {"returncode": None, "text": str(error)}
    return {
        "provider": "msopprof",
        "command_prefix": prefix,
        "tool": receipt(prefix[0]),
        "environment": {
            key: os.environ.get(key)
            for key in (
                "ASCEND_HOME_PATH",
                "ASCEND_HOME",
                "ASCEND_OPP_PATH",
                "ASCEND_RT_VISIBLE_DEVICES",
            )
        },
        "npu_smi": shutil.which("npu-smi"),
        "options": sorted(set(re.findall(r"--[a-z][a-z0-9-]*", help_text))),
        "version": version,
        "help": help_text,
    }


def build_command(
    prefix,
    runner,
    output,
    *,
    metrics=None,
    preset=None,
    warmup=3,
    replay_mode="kernel",
    launch_count=1,
    kernel_name=None,
    supported=None,
    extra_options=None,
):
    if not runner or not all(isinstance(v, str) and v for v in runner):
        raise ValueError("application argv required")
    if type(warmup) is not int or warmup < 0:
        raise ValueError("--warm-up must be a nonnegative integer")
    if type(launch_count) is not int or launch_count < 1:
        raise ValueError("--launch-count must be a positive integer")
    options = {
        "--output": str(Path(output).resolve()),
        "--warm-up": warmup,
        "--replay-mode": replay_mode,
        "--launch-count": launch_count,
    }
    if preset:
        options["--set"] = preset.lower()
    if metrics:
        options["--aic-metrics"] = metrics
    if kernel_name:
        options["--kernel-name"] = kernel_name
    for option in extra_options or []:
        if (
            not isinstance(option, str)
            or not option.startswith("--")
            or "=" not in option
        ):
            raise ValueError("extra options use --name=value argv entries")
        key, value = option.split("=", 1)
        if key in options:
            raise ValueError(f"duplicate profiler option: {key}")
        options[key] = value
    if "--set" in options and "--aic-metrics" in options:
        raise ValueError("--set and --aic-metrics are mutually exclusive")
    if "--set" in options and replay_mode == "range":
        raise ValueError("--set and --replay-mode=range are mutually exclusive")
    if supported is not None:
        missing = [key for key in options if key not in supported]
        if missing:
            extra = (
                "; choose supported --aic-metrics explicitly; no automatic --set expansion"
                if "--set" in missing
                else ""
            )
            raise ValueError("installed msopprof lacks " + ", ".join(missing) + extra)
    return [*prefix, *(f"{key}={value}" for key, value in options.items()), *runner]


def number(value, integer=False):
    if value is None or str(value).strip().upper() in ("", "NA", "N/A", "NONE"):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(result) or (integer and not result.is_integer()):
        return None
    return int(result) if integer else result


def analysis_blocks(log):
    header = re.compile(
        r"^\[INFO\]\s+Start analyze kernel on device: device(\d+), "
        r"kernel: (.+?), name is: .+$",
        re.MULTILINE,
    )
    blocks = list(header.finditer(log))
    for index, block in enumerate(blocks):
        end = blocks[index + 1].start() if index + 1 < len(blocks) else len(log)
        start = block.end()
        pairs = re.findall(
            r"^\s*(Op Name|Device Id|Pid|Task Duration\(us\)|Block Dim):[^\S\n]*(.*?)\s*$",
            log[start:end],
            re.MULTILINE,
        )
        yield block[2], int(block[1]), pairs


def visualize_blocks(path, selected=None):
    """Read msopprof's Linux BinaryBlockHeader. Stream only the requested payloads."""
    found = False
    with path.open("rb") as stream:
        for block, chunks in iter_blocks(stream):
            if selected is None:
                print(json.dumps(block))
            elif block["type"] == selected:
                for chunk in chunks:
                    sys.stdout.buffer.write(chunk)
                sys.stdout.buffer.write(b"\n")
            else:
                continue
            found = True
    if not found:
        raise ValueError("no matching visualize_data.bin blocks")


def instruction_lines(stream):
    """Some simulator builds quote the final detail object without escaping its JSON quotes."""
    for line in stream:
        prefix, start, rest = line.rstrip("\r\n").partition(',"{"')
        if start and not rest.startswith('"') and rest.endswith('}"'):
            detail = '{"' + rest[:-1]
            json.loads(detail)
            yield prefix + ',"' + detail.replace('"', '""') + '"\n'
        else:
            yield line


def inspect_collection(
    root, op_names=None, device=None, basic_info=None, include_data=False
):
    root = Path(root).resolve(strict=True)
    paths = [root] if root.is_file() else sorted(root.rglob("*.csv"))
    chosen = Path(basic_info).resolve(strict=True) if basic_info else None
    if chosen and chosen not in paths:
        raise ValueError("selected BasicInfo file is outside this collection")
    files, records, warnings = [], [], []
    names = {}
    metrics_only = not (chosen or op_names or device is not None)
    for path in paths:
        source = receipt(path)
        is_basic = path.name.startswith("OpBasicInfo")
        metrics_only = metrics_only and not is_basic
        fields, rows = [], []
        count = 0
        malformed = False
        try:
            with path.open(newline="", encoding="utf-8-sig") as stream:
                reader = csv.DictReader(
                    instruction_lines(stream) if "_instr_exe" in path.name else stream
                )
                fields = reader.fieldnames or []
                if not fields or len(fields) != len(set(fields)):
                    raise ValueError(f"empty or duplicate CSV header: {path}")
                for row in reader:
                    count += 1
                    if None in row or None in row.values():
                        malformed = True
                    if is_basic or include_data:
                        rows.append(row)
            if malformed:
                raise ValueError(f"CSV column count mismatch: {path}")
            if is_basic and not {"Op Name", "Task Duration(us)"}.issubset(fields):
                raise ValueError(f"missing Op Name / Task Duration(us): {path}")
        except (ValueError, csv.Error) as error:
            selected = (
                path == chosen
                or root.is_file()
                or (is_basic and chosen is None and not op_names)
            )
            if is_basic and chosen is None and op_names:
                selected = (
                    fields.count("Op Name") != 1
                    or not rows
                    or any(
                        not row.get("Op Name") or row["Op Name"] in op_names
                        for row in rows
                    )
                )
            if selected:
                raise ValueError(str(error)) from error
            warnings.append({"path": str(path), "reason": str(error)})
            files.append({**source, "inspection_error": str(error)})
            continue
        files.append(
            {
                **source,
                "fields": fields,
                "row_count": count,
                **({"rows": rows} if include_data else {}),
            }
        )
        if not is_basic or (chosen and path != chosen):
            continue
        for index, row in enumerate(rows, 2):
            if op_names and row["Op Name"] not in op_names:
                if len(names) < 20:
                    names.setdefault(row["Op Name"], [str(path), index])
                continue
            current_device = number(row.get("Device Id"), True)
            if device is not None and current_device != device:
                continue
            records.append(
                {
                    "source": source,
                    "line": index,
                    "op_name": row["Op Name"],
                    "op_type": row.get("Op Type"),
                    "duration_us": number(row["Task Duration(us)"]),
                    "device_id": current_device,
                    "pid": number(row.get("Pid"), True),
                    "block_dim": number(row.get("Block Dim"), True),
                    "mix_block_dim": number(row.get("Mix Block Dim"), True),
                    "current_frequency_mhz": number(row.get("Current Freq")),
                    "rated_frequency_mhz": number(row.get("Rated Freq")),
                    "raw": row,
                }
            )
    missing = sorted(set(op_names or []) - {row["op_name"] for row in records})
    parsed = (
        records
        and not missing
        or metrics_only
        and any(f.get("row_count") for f in files)
    )
    return {
        "schema_version": 1,
        "provider": "msopprof",
        "collection_root": str(root),
        "status": "parsed" if parsed else "incomplete",
        "records": records,
        "csv_files": files,
        "missing_op_names": missing,
        **({"name_candidates": names} if missing and names else {}),
        "warnings": warnings,
        "aggregation": "none; each kernel/launch remains a separate record",
    }


def select_offline(data, occurrence=None, capture=None, line=None, *, op_names=None):
    """Apply selectors after the raw CSV read, without mutating its records array."""
    root = data["collection_root"]
    records = data["records"]
    if capture is not None:
        folder = capture_path(root, capture)
        records = [r for r in records if basic_scope(r)[0] == folder]
    if line is not None:
        records = [r for r in records if r["line"] == line]
    # Filtering a valid input can remove one of several explicitly requested names.
    # A precise selector cannot silently return a different launch. A broader
    # capture remains useful, with its missing names and partial status intact.
    missing = sorted(set(op_names or []) - {r["op_name"] for r in records})
    if missing and (occurrence is not None or line is not None):
        raise ValueError(
            f"Exact Op Name required, missing {missing}. "
            f"Candidates (CSV and line): {data.get('name_candidates', {})}"
        )
    if line is not None and len(records) != 1:
        raise ValueError("selected CSV line does not match the requested launch")
    if missing or (capture is not None and not records):
        data = {**data, "status": "incomplete", "missing_op_names": missing}
        if capture is not None and not records:
            data["warnings"] = [
                *data["warnings"],
                {
                    "path": str(folder),
                    "reason": "No matching launch in this capture. Use inspect --launches to list candidates.",
                },
            ]
    if occurrence is not None:
        if line is not None:
            raise ValueError("Choose a CSV line or an occurrence")
        view = basic_view({**data, "records": records}, occurrence=occurrence)
        if "selected" not in view:
            raise ValueError(
                "No unique launch. "
                + " ".join(view["issues"])
                + f" Candidates: {view['launches'][:4]}"
            )
        item = view["selected"]
        records = [
            r
            for r in records
            if r["source"]["path"] == item["source"] and r["line"] == item["line"]
        ]
    return {**data, "records": records}


def offline_records(
    root,
    *,
    op_names=None,
    device=None,
    basic_info=None,
    line=None,
    occurrence=None,
    capture=None,
    include_data=False,
):
    """Record every filter needed to repeat selection from the input CSVs."""
    if line is not None and not basic_info and not Path(root).is_file():
        raise ValueError("--line needs a single CSV or --basic-info")
    data = inspect_collection(root, op_names, device, basic_info, include_data)
    selected = select_offline(data, occurrence, capture, line, op_names=op_names)
    filters = {
        "op_names": list(op_names) if op_names else None,
        "device": device,
        "basic_info": str(Path(basic_info).resolve()) if basic_info else None,
        "capture": str(capture) if capture is not None else None,
        "occurrence": occurrence,
        "line": line,
    }
    selector = {key: value for key, value in filters.items() if value is not None}
    if selector or len(selected["records"]) == 1:
        selected["selector"] = selector
        selected["selection"] = selection_view(selected)
    return selected


def selection_view(data):
    records = data["records"]
    available = sum(
        f.get("row_count", 0)
        for f in data["csv_files"]
        if Path(f["path"]).name.startswith("OpBasicInfo")
    )
    if data.get("device_evidence"):
        records = [data["selected_record"]]
        selector = data["identity"]
    else:
        selector = data.get("selector", {})
    locations = [basic_location(r) for r in records[:20]]
    if "occurrence" in selector and len(locations) == 1:
        locations[0]["occurrence"] = selector["occurrence"]
    return {
        "available": available,
        "selected": len(records),
        "locations": locations,
        "truncated": len(records) > len(locations),
    }


def overview(data):
    result = kernel_overview(data)
    captures = {}
    for row in data["records"]:
        captures.setdefault(str(basic_scope(row)[0]), []).append(row)
    if len(captures) > 1:
        result["kernels"] = [
            {**group, "capture": capture}
            for capture, rows in captures.items()
            for group in kernel_overview({**data, "records": rows})["kernels"]
        ]
    for key in ("selector", "name_candidates", "selection", "selection_note"):
        if key in data:
            result[key] = data[key]
    return result


def build_report(
    root,
    case_id,
    op_names,
    out,
    identity=None,
    protocol=None,
    basic_info=None,
    device=None,
    conditions=None,
    publish=True,
    line=None,
    occurrence=None,
    capture=None,
):
    root, out = Path(root).resolve(), Path(out).resolve()
    if out == root or out.is_relative_to(root):
        raise ValueError("write reports outside immutable collection files")
    data = offline_records(
        root,
        op_names=op_names,
        device=device,
        basic_info=basic_info,
        line=line,
        occurrence=occurrence,
        capture=capture,
    )
    result = report_from_data(data, case_id, identity, protocol, conditions)
    if (
        not result.get("diagnostic_only")
        and isinstance(identity, dict)
        and {"occurrence", "report_op_name"} & identity.keys()
    ):
        result["selection_note"] = (
            "Offline --identity is metadata. Use --occurrence and --op-name "
            "or --basic-info and --line to select rows."
        )
    if publish:
        write_report(result, out)
    return result


def report_from_data(data, case_id, identity, protocol, conditions, binding=None):
    records = data["records"]
    result = {
        **data,
        "case_id": case_id,
        "identity": identity or {},
        "conditions": conditions or {},
        "performance_eligible": False,
        "status": (
            "diagnostic_valid"
            if records
            and not data["missing_op_names"]
            and all(
                (row["duration_us"] is not None and row["duration_us"] > 0)
                for row in records
            )
            else "incomplete"
        ),
        "protocol": protocol
        or {
            "profiler": "msopprof",
            "metric": "Task Duration(us)",
            "statistic": "tool_reported_kernel_duration",
        },
    }
    result["measurements"] = measurements(records, binding)
    result["evidence"] = [
        {key: item[key] for key in ("path", "sha256")} for item in data["csv_files"]
    ]
    result["limitations"] = [item["reason"] for item in data["warnings"]]
    if not records and data["status"] == "parsed" and not data["warnings"]:
        files = data["csv_files"]
        sim = all(
            re.search(r"_(instr|code)_exe(_\d+)?\.csv$", f["path"]) for f in files
        )
        result.update(
            diagnostic_only=True,
            status="diagnostic_valid",
            source="Simulation" if sim else "CSV",
            protocol={"profiler": "msopprof", "purpose": "metrics"},
            observations=[
                f"{Path(f['path']).name} · {f['row_count']} 行" for f in files
            ],
        )
    if len(records) == 1:
        info = records[0]
        result.update(
            summary=info["source"],
            op_info=info["raw"],
            timing={
                "duration_us": info["duration_us"],
                "metric": "Task Duration(us)",
                "current_frequency_mhz": info["current_frequency_mhz"],
                "rated_frequency_mhz": info["rated_frequency_mhz"],
            },
        )
    return result


def write_report(result, out):
    out = Path(out).resolve()
    check_report_output(result, out)
    lines = [
        "# msopprof 专项报告",
        "",
        f"用例 `{result['case_id']}`",
        "",
        "| kernel | device | pid | Task Duration (us) | current/rated MHz | source |",
        "|---|---:|---:|---:|---:|---|",
    ]
    if result.get("diagnostic_only"):
        lines = lines[:4] + [f"- {item}" for item in result["observations"]]
    if "selection" in result:
        sel = result["selection"]
        info = [
            f"选中 {sel['selected']} 条，输入有 {sel['available']} 条 BasicInfo 记录。"
        ]
        if sel["selected"] == 1:
            item = sel["locations"][0]
            index = (
                f"组内序号 {item['occurrence']}（从 0 起），"
                if "occurrence" in item
                else ""
            )
            info.append(
                f"{index}耗时 {item['duration_us']} µs，原件 `{item['source']}:{item['line']}`。"
            )
        if result.get("missing_op_names"):
            info.append(f"未命中完整 Op Name `{result['missing_op_names']}`。")
        if result.get("name_candidates"):
            info.append(f"精确名称候选及位置 `{result['name_candidates']}`")
        lines[4:4] = [*info, ""]
    if "selection_note" in result:
        lines[4:4] = [result["selection_note"], ""]
    for row in result["records"]:
        name = row["op_name"].replace("|", "\\|").replace("\n", " ")
        if row == result.get("selected_record"):
            name = f"**{name}（选中）**"
        lines.append(
            f"| {name} | {row['device_id']} | {row['pid']} | {row['duration_us']} | "
            f"{row['current_frequency_mhz']}/{row['rated_frequency_mhz']} | "
            f"{row['source']['path']}:{row['line']} |"
        )
    report_path = str(out / "profile-report.json")
    write_report_files(out, {**result, "report": report_path}, lines)
    result["report"] = report_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    env = sub.add_parser("env", help="query CLI only, never launch a target")
    env.add_argument("--tool")
    command = sub.add_parser(
        "command", help="emit argv without running the application"
    )
    command.add_argument("--tool")
    command.add_argument(
        "--probe", action="store_true", help="check options against installed --help"
    )
    command.add_argument("--output", required=True)
    command.add_argument("--set", dest="preset")
    command.add_argument("--aic-metrics", dest="metrics")
    command.add_argument("--warm-up", type=int, default=3)
    command.add_argument("--replay-mode", default="kernel")
    command.add_argument("--launch-count", type=int, default=1)
    command.add_argument("--kernel-name")
    command.add_argument(
        "--option",
        action="append",
        help="extra profiler argv, e.g. --option=--mstx=true",
    )
    command.add_argument("runner", nargs=argparse.REMAINDER)
    blocks = sub.add_parser(
        "blocks", help="list visualize_data.bin blocks or stream a type"
    )
    blocks.add_argument("path", type=Path)
    blocks.add_argument(
        "--type", type=int, help="decimal type, emit unpadded data to stdout"
    )
    inspect = sub.add_parser("inspect", help="index CSV files or read metric rows")
    report = sub.add_parser("report", help="extract a timing report from existing data")
    for action in (inspect, report):
        action.add_argument("root", type=Path)
        action.add_argument("--op-name", action="append")
        action.add_argument("--device", type=int)
        action.add_argument(
            "--capture", help="Exact capture directory, absolute or relative to root"
        )
        action.add_argument(
            "--occurrence",
            type=int,
            help="Zero-based ordinal within a single launch group",
        )
        action.add_argument("--basic-info", type=Path)
        action.add_argument("--out", type=Path, required=action is report)
    inspect.add_argument(
        "--launches", action="store_true", help="List local ordinals with evidence"
    )
    inspect.add_argument("--name", help="Search candidates by name or runtime symbol")
    inspect.add_argument(
        "--limit", type=int, default=20, help="Maximum launch search results"
    )
    report.add_argument(
        "--reuse",
        action="store_true",
        help="Reuse equivalent reports without overwriting",
    )
    inspect.add_argument(
        "--include-data", action="store_true", help="include original metric CSV rows"
    )
    report.add_argument("--case-id", help="Case label for an unbound diagnostic report")
    report.add_argument(
        "--line", type=int, help="select one raw CSV record in a diagnostic report"
    )
    report.add_argument("--protocol", type=Path)
    report.add_argument(
        "--identity",
        type=Path,
        help="Metadata only; use --op-name/--occurrence to select",
    )
    report.add_argument(
        "--plan", type=Path, help="Frozen plan for a device-bound report"
    )
    report.add_argument(
        "--attempt", type=Path, help="Validated attempt belonging to --plan"
    )
    report.add_argument(
        "--conditions", type=Path, help="recorded warmup/L2/ownership evidence"
    )
    add_brief_option(inspect, report)
    args = parser.parse_args()
    try:
        if args.action == "blocks":
            visualize_blocks(args.path, args.type)
            return 0
        if args.action == "env":
            result = capabilities(find_tool(args.tool))
        elif args.action == "command":
            prefix = find_tool(args.tool) if args.probe else [args.tool or "msopprof"]
            if not args.probe and Path(prefix[0]).name == "msprof":
                prefix.append("op")
            available = capabilities(prefix)["options"] if args.probe else None
            runner = args.runner[1:] if args.runner[:1] == ["--"] else args.runner
            result = {
                "argv": build_command(
                    prefix,
                    runner,
                    args.output,
                    metrics=args.metrics,
                    preset=args.preset,
                    warmup=args.warm_up,
                    replay_mode=args.replay_mode,
                    launch_count=args.launch_count,
                    kernel_name=args.kernel_name,
                    supported=available,
                    extra_options=args.option,
                )
            }
        elif args.action == "report":
            from report_common import report_reuse

            with report_reuse(args.reuse, args) as reuse:
                conditions = (
                    json.loads(args.conditions.read_text()) if args.conditions else None
                )
                if args.plan or args.attempt:
                    if not (args.plan and args.attempt):
                        raise ValueError(
                            "--plan and --attempt must be provided together"
                        )
                    unbound = (
                        args.case_id,
                        args.protocol,
                        args.identity,
                        args.device,
                        args.basic_info,
                        args.op_name,
                        args.line,
                        args.occurrence,
                        args.capture,
                    )
                    if any(value is not None for value in unbound):
                        raise ValueError(
                            "bound reports take identity, selection and protocol from the plan"
                        )
                    import report_contract

                    adapter = report_contract.backend({"provider": "msopprof"})
                    attempt = json.loads(args.attempt.read_text())
                    if args.root.resolve() != adapter.output_path(attempt):
                        raise ValueError("report root differs from the bound capture")
                    result = adapter.build_bound_report(
                        args.plan, args.attempt, args.out, conditions
                    )
                else:
                    if not args.case_id:
                        raise ValueError(
                            "--case-id is required for an unbound diagnostic report"
                        )
                    protocol = (
                        json.loads(args.protocol.read_text()) if args.protocol else None
                    )
                    if protocol and "protocol" in protocol:
                        protocol = protocol["protocol"]
                    result = build_report(
                        args.root,
                        args.case_id,
                        args.op_name,
                        args.out,
                        protocol=protocol,
                        identity=(
                            json.loads(args.identity.read_text())
                            if args.identity
                            else None
                        ),
                        conditions=conditions,
                        basic_info=args.basic_info,
                        device=args.device,
                        line=args.line,
                        occurrence=args.occurrence,
                        capture=args.capture,
                    )
        else:
            if args.launches or args.name:
                data = inspect_collection(
                    args.root,
                    args.op_name,
                    args.device,
                    args.basic_info,
                )
                if args.capture is not None:
                    data = select_offline(
                        data, capture=args.capture, op_names=args.op_name
                    )
                result = basic_view(
                    data,
                    name=args.name,
                    occurrence=args.occurrence,
                    capture=args.capture,
                    limit=args.limit,
                )
            elif args.occurrence is not None or args.capture is not None:
                result = offline_records(
                    args.root,
                    op_names=args.op_name,
                    device=args.device,
                    basic_info=args.basic_info,
                    occurrence=args.occurrence,
                    capture=args.capture,
                    include_data=args.include_data,
                )
            else:
                result = inspect_collection(
                    args.root,
                    args.op_name,
                    args.device,
                    args.basic_info,
                    args.include_data,
                )
        if args.action == "inspect" and args.out:
            with args.out.open("x") as stream:
                json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
        brief = getattr(args, "brief", False)
        if brief and "records" in result:
            result = overview(result)
        if args.action == "report" and args.reuse:
            result["publication"] = reuse
        print(
            json.dumps(
                result,
                ensure_ascii=False,
                indent=None if brief else 2,
                allow_nan=False,
            )
        )
        return 0
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(
            json.dumps({"status": "failed", "reason": str(error)}, ensure_ascii=False),
            file=sys.stderr if args.action == "blocks" else sys.stdout,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
