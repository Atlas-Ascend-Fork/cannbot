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

"""Network msprof CLI and op_summary reader; no application instrumentation."""

import argparse
import csv
from collections import Counter, defaultdict
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from report_common import (
    measurements as common_measurements,
    add_brief_option,
    check_receipt,
    check_report_output,
    kernel_family,
    kernel_overview,
    positive,
    receipt,
    require,
    write_report_files,
    selection_lines,
)

OPTIONS = ["--task-time=l0", "--ai-core=off", "--ascendcl=off", "--sys-lp=off"]


def find_tool(requested=None):
    candidates = [requested or "msprof"]
    if not requested:
        for key in ("ASCEND_HOME_PATH", "ASCEND_HOME"):
            if os.environ.get(key):
                candidates.append(Path(os.environ[key]) / "tools/profiler/bin/msprof")
    for candidate in candidates:
        found = shutil.which(str(candidate))
        if found:
            return str(Path(found).resolve())
    raise ValueError("network msprof unavailable in the selected CANN environment")


def capabilities(tool):
    run = subprocess.run([tool, "--help"], capture_output=True, text=True, timeout=30)
    help_text = run.stdout + run.stderr
    require(run.returncode == 0, "msprof --help failed: " + help_text)
    # Accept compact option lists too, without confusing [--options] in usage with a flag.
    flags = re.findall(r"(?m)^[ \t]*((?:--[a-z][a-z0-9-]*[ \t]*)+)", help_text)
    return {
        "tool": receipt(tool),
        "help": help_text,
        "options": sorted(set(" ".join(flags).split())),
    }


def build_command(tool, runner, output, options=None, supported=None):
    require(
        isinstance(runner, list)
        and runner
        and all(isinstance(v, str) and v for v in runner),
        "application argv required",
    )
    options = OPTIONS if options is None else options
    require(isinstance(options, list), "options must be --name=value argv entries")
    names = {"--output"}
    for option in options:
        require(
            isinstance(option, str) and re.fullmatch(r"--[a-z][a-z0-9-]*=.+", option),
            "options must be --name=value argv entries",
        )
        name = option.split("=", 1)[0]
        require(
            name not in names and name not in ("--application", "--environment"),
            "duplicate or launch-overriding msprof option: " + name,
        )
        names.add(name)
    if supported is not None:
        require(names.issubset(supported), "installed msprof lacks selected options")
    # Positional argv avoids re-parsing shell quoting in --application.
    return [tool, "--output=" + str(Path(output).resolve()), *options, *runner]


def summary_record(row, line, path, profile, process, pid, source, seen):
    require(
        None not in row and all(v is not None for v in row.values()),
        f"CSV column count mismatch: {path}:{line}",
    )
    start = row["Task Start Time(us)"].strip()
    try:
        timestamp = Decimal(start)
    except ArithmeticError as error:
        raise ValueError(f"invalid task timestamp: {path}:{line}") from error
    require(timestamp.is_finite(), f"invalid task timestamp: {path}:{line}")
    device, task, stream = (
        int(row[key]) for key in ("Device_id", "Task ID", "Stream ID")
    )
    require(
        (profile / f"device_{device}").is_dir(),
        f"Device_id does not match capture device directory: {device}",
    )
    key = (pid, device, stream, task, timestamp)
    require(key not in seen, "duplicate device task in op_summary exports")
    seen.add(key)
    duration = row["Task Duration(us)"].strip()
    return {
        "source": source,
        "line": line,
        "process": process,
        "pid": pid,
        "op_name": row["Op Name"],
        "op_type": row.get("OP Type"),
        "task_type": row.get("Task Type"),
        "device_id": device,
        "stream_id": stream,
        "task_id": task,
        "start_us": start,
        "duration_us": None if duration in ("N/A", "NA", "") else float(duration),
        "raw": row,
    }


def launch_order(row):
    return Decimal(row["start_us"]), row["source"]["path"], row["line"]


def _capture_process(path):
    profile = next((p for p in path.parents if (p / "host/info.json").is_file()), None)
    require(profile is not None, f"missing host/info.json for {path}")
    process = receipt(profile / "host/info.json")
    metadata = json.loads(Path(process["path"]).read_text())
    require(
        isinstance(metadata, dict),
        f"expected an object in {profile / 'host/info.json'}",
    )
    pid = str(metadata.get("pid", ""))
    require(
        pid.isdecimal() and int(pid) > 0,
        "missing real process ID in host/info.json",
    )
    return profile, process, int(pid)


def inspect_collection(root, *, bound=False):
    root = Path(root).resolve(strict=True)
    files = [root] if root.is_file() else sorted(root.rglob("op_summary*.csv"))
    records, evidence, seen = [], {}, defaultdict(set)
    required = {
        "Device_id",
        "Task ID",
        "Stream ID",
        "Op Name",
        "Task Start Time(us)",
        "Task Duration(us)",
    }
    for path in files:
        source = receipt(path)
        profile, process, pid = _capture_process(path)
        evidence[source["path"]], evidence[process["path"]] = source, process
        # Different captures can repeat a PID and even the same task metadata.
        # A bound attempt still shares a single duplicate check across all files.
        tasks = seen[None if bound else process["path"]]
        with path.open(newline="", encoding="utf-8-sig") as stream:
            reader = csv.DictReader(stream)
            fields = reader.fieldnames or []
            require(
                required.issubset(fields) and len(fields) == len(set(fields)),
                f"missing or duplicate op_summary fields: {path}",
            )
            for line, row in enumerate(reader, 2):
                records.append(
                    summary_record(
                        row, line, path, profile, process, pid, source, tasks
                    )
                )
    records.sort(key=launch_order)
    return {
        "provider": "msprof",
        "collection_root": str(root),
        "records": records,
        "evidence": list(evidence.values()),
        "status": "parsed" if records else "incomplete",
    }


def task_table(source):
    return source.with_name(source.name.replace("op_summary", "task_time", 1))


def summary_key(row):
    return row["device_id"], row["stream_id"], row["task_id"], Decimal(row["start_us"])


def timeline_rows(path, required=()):
    keys = ("Device_id", "stream_id", "task_id", "task_start(us)")
    with path.open(newline="", encoding="utf-8-sig") as stream:
        reader = csv.DictReader(stream)
        fields = reader.fieldnames or []
        require(
            len(set(fields)) == len(fields)
            and set((*keys, "kernel_name", *required)).issubset(fields),
            f"missing or duplicate task_time fields: {path}",
        )
        for line, task in enumerate(reader, 2):
            device, stream_id, task_id, start = (task[k] for k in keys)
            try:
                key = int(device), int(stream_id), int(task_id), Decimal(start)
            except (TypeError, ValueError, ArithmeticError) as error:
                if required:
                    raise ValueError(
                        f"invalid task_time identity: {path}:{line}"
                    ) from error
                continue
            yield key, task, line


def inventory_task(task, key, op, source, line):
    kind = task["kernel_type"]
    normalized = "".join(ch for ch in kind.upper() if ch.isalnum())
    if any(
        tag in normalized
        for tag in ("PLACEHOLDER", "MEMCPY", "MEMSET", "EVENTRECORD", "EVENTWAIT")
    ):
        return None
    named = task["kernel_name"].strip() not in ("", "NA", "N/A")
    known = op or kernel_family(kind) != "unknown" or normalized.startswith("KERNEL")
    if not named and not known:
        return None
    return dict(
        type=kind,
        family=kernel_family(kind),
        runtime=task["kernel_name"],
        op=op["op_name"] if op else None,
        task_id=key[2],
        stream=key[1],
        start_us=str(key[3]),
        reference_us=task["task_time(us)"],
        source=str(source),
        line=line,
    )


def launch_inventory(root, device):
    summary = inspect_collection(root, bound=True)
    index = {summary_key(r): r for r in summary["records"] if r["device_id"] == device}
    files = list(root.rglob("task_time*.csv"))
    require(len(files) == 1, f"expected one runner task_time export, found {files}")
    rows = []
    for key, task, line in timeline_rows(files[0], ("kernel_type", "task_time(us)")):
        if key[0] != device:
            continue
        row = inventory_task(task, key, index.pop(key, None), files[0], line)
        if row is not None:
            rows.append(row)
    # An unmatched summary row is still evidence and must remain visible to the agent.
    for r in index.values():
        rows.append(
            dict(
                type=r["task_type"] or "unknown",
                family=kernel_family(r["task_type"]),
                runtime=None,
                op=r["op_name"],
                task_id=r["task_id"],
                stream=r["stream_id"],
                start_us=r["start_us"],
                reference_us=r["duration_us"],
                source=r["source"]["path"],
                line=r["line"],
            )
        )
    return sorted(rows, key=lambda row: Decimal(row["start_us"]))


def matched_tasks(timeline, wanted, *, include_type=False):
    hits = {}
    try:
        for key, task, line in timeline_rows(timeline):
            if key not in wanted:
                continue
            match = (task["kernel_name"], line)
            if include_type:
                match += (task.get("kernel_type"),)
            hits[key] = match if key not in hits else None
    except (OSError, csv.Error, ValueError, ArithmeticError):
        return {}
    return hits


def capture_path(record):
    """host/info.json identifies a capture even if other directories reuse its PID."""
    return str(Path(record["process"]["path"]).parent.parent)


def relative(path, root):
    return str(path.relative_to(root)) if path.is_relative_to(root) else str(path)


def runtime_aliases(records, receipts=None):
    """Only match task_time and op_summary from the same export and exact time."""
    by_file = defaultdict(dict)
    for r in records:
        by_file[Path(r["source"]["path"])][summary_key(r)] = r
    for source, wanted in by_file.items():
        timeline = task_table(source)
        if not timeline.is_file() or timeline == source:
            continue
        if receipts is not None:
            original = receipts.get(str(timeline))
            if original is None:
                continue
            check_receipt(original)
        hits = matched_tasks(timeline, wanted, include_type=True)
        for key, hit in hits.items():
            if hit and hit[0] and hit[0] not in ("N/A", "NA"):
                yield wanted[key], hit[0], timeline, hit[1], hit[2]


def location(row):
    return {
        "name": row["op_name"],
        "capture": capture_path(row),
        "pid": row["pid"],
        "device": row["device_id"],
        "stream": row["stream_id"],
        "task": row["task_id"],
        "start_us": row["start_us"],
        "duration_us": row["duration_us"],
        "source": row["source"]["path"],
        "line": row["line"],
    }


def selection_view(records, chosen):
    return {
        "available": len(records),
        "selected": len(chosen),
        "locations": [location(r) for r in chosen[:20]],
        "truncated": len(chosen) > 20,
    }


def overview(data, receipts=None):
    """Group each capture separately, including captured processes with reused PIDs."""
    result = kernel_overview({**data, "records": []})
    result["launches"] = len(data["records"])
    if data.get("invocation"):
        chosen = data["invocation"]["records"]
        result["selection_summary"] = selection_summary(chosen)
        result["selection"] = selection_view(data["records"], chosen)
    captures = defaultdict(list)
    for r in data["records"]:
        captures[capture_path(r)].append(r)
    root = Path(data["collection_root"])
    for capture, records in captures.items():
        groups = {}
        for group in kernel_overview({**data, "records": records})["kernels"]:
            group["capture"] = capture
            groups[group["device"], group["pid"], group["name"]] = group
            result["kernels"].append(group)
        for row, symbol, timeline, line, _ in runtime_aliases(records, receipts):
            key = row["device_id"], row["pid"], row["op_name"]
            group = groups.get(key)
            if group is None:
                raise KeyError(key)
            names = group.setdefault("runtime_names", {})
            hint = names.setdefault(
                symbol, {"launches": 0, "first": [relative(timeline, root), line]}
            )
            hint["launches"] += 1
    return result


def resolved_capture(data, capture):
    require(
        isinstance(capture, str) and capture.strip(), "expected a capture directory"
    )
    root = Path(data["collection_root"])
    return str(((root.parent if root.is_file() else root) / capture).resolve())


def _launch_rows(data, name, capture, limit):
    root = Path(data["collection_root"])
    if capture is not None:
        capture = resolved_capture(data, str(capture))
    rows = sorted(
        (r for r in data["records"] if capture is None or capture_path(r) == capture),
        key=launch_order,
    )
    exact = name is None or any(r["op_name"] == name for r in rows)
    if name is not None and exact:
        rows = [r for r in rows if r["op_name"] == name]
    aliases = {
        (r["source"]["path"], r["line"]): (symbol, relative(path, root), line, kind)
        for r, symbol, path, line, kind in runtime_aliases(rows)
    }
    issues = []
    if not exact:
        issues.append(f"No exact Op Name {name!r}. Check the full names in launches.")
    if capture is not None and not rows:
        choices = sorted({capture_path(r) for r in data["records"]})
        issues.append(
            f"No launches in {capture!r}. Available captures: {choices[:limit]}"
        )
    return rows, aliases, exact, issues


def _matches_launch_name(name, row, alias):
    needle = name.casefold()
    runtime = alias[0] if alias else ""
    return needle in row["op_name"].casefold() or needle in runtime.casefold()


def _collect_launches(rows, aliases, name, exact, occurrence, limit):
    # Ingested shards may be unordered. Keep all names interleaved by exact
    # start time while assigning zero-based occurrences separately per group.
    groups = defaultdict(list)
    for row in rows:
        groups[row["process"]["path"], row["device_id"], row["op_name"]].append(
            Decimal(row["start_us"])
        )
    launches = []
    matched = 0
    tied = False
    seen = Counter()
    for row in rows:
        group = row["process"]["path"], row["device_id"], row["op_name"]
        times = groups[group]
        i = seen[group]
        seen[group] += 1
        alias = aliases.get((row["source"]["path"], row["line"]))
        if not exact and not _matches_launch_name(name, row, alias):
            continue
        if occurrence is not None and (
            occurrence >= len(times) or times[i] != times[occurrence]
        ):
            continue
        tie = (i > 0 and times[i] == times[i - 1]) or (
            i + 1 < len(times) and times[i] == times[i + 1]
        )
        tied |= tie
        matched += 1
        if matched > limit:
            continue
        item = location(row)
        item.update(
            occurrence=None if tie else i,
            order=None if tie else "start_us",
            group_size=len(times),
        )
        if alias:
            item.update(
                runtime=alias[0], via=[alias[1], alias[2]], runtime_type=alias[3]
            )
        launches.append(item)
    multiple = occurrence is not None and exact and len(groups) > 1
    return launches, matched, tied, multiple


def launch_view(data, *, name=None, occurrence=None, capture=None, limit=20):
    """Show capture-local occurrences. Fuzzy searches and ties only list candidates."""
    require(type(limit) is int and limit > 0, "limit must be positive")
    require(
        occurrence is None or (type(occurrence) is int and occurrence >= 0),
        "occurrence must be a nonnegative integer",
    )
    rows, aliases, exact, issues = _launch_rows(data, name, capture, limit)
    launches, matched, tied, multiple = _collect_launches(
        rows, aliases, name, exact, occurrence, limit
    )
    if tied:
        issues.append(
            "Equal start times in the same capture, device and name. See CSV lines."
        )
    if not matched and occurrence is not None:
        issues.append(
            f"No local occurrence {occurrence}. Omit occurrence to list candidates."
        )
    if multiple:
        issues.append(
            "Multiple launch groups. Narrow by capture, exact Op Name or CSV path."
        )
    ambiguous = tied or multiple or not exact
    status = "no_match" if not matched else "ambiguous" if ambiguous else "ok"
    result = {
        "provider": "msprof",
        "status": status,
        "total": len(data["records"]),
        "matched": matched,
        "truncated": matched > limit,
        "launches": launches,
        "issues": issues,
        "occurrence_scope": "capture, device, exact Op Name, ordered by start_us",
    }
    if matched == 1 and not ambiguous:
        row = launches[0]
        result["selected"] = row
        if positive(row["duration_us"]):
            target = {k: row[k] for k in ("name", "capture", "device", "occurrence")}
            result["identity"] = {"kernels": [target]}
        else:
            result["status"] = "partial"
            issues.append("Selected raw row lacks a positive Task Duration(us).")
    return result


def _select_target(data, by_name, target):
    matches = by_name.get(target["name"], [])
    if "capture" in target:
        path = resolved_capture(data, target["capture"])
        matches = [r for r in matches if capture_path(r) == path]
    if "device" in target:
        device = target["device"]
        require(
            type(device) is int and device >= 0,
            "device must be a nonnegative integer",
        )
        matches = [r for r in matches if r["device_id"] == device]
    if not matches:
        choices = [n for n in by_name if target["name"].casefold() in n.casefold()]
        raise ValueError(
            f"target ambiguous/missing: {target}. Exact names: {(choices or list(by_name))[:8]}. "
            "Use inspect --launches to see captures, devices and local occurrences."
        )
    if "occurrence" in target:
        index = target["occurrence"]
        require(
            type(index) is int and 0 <= index < len(matches),
            f"kernel occurrence out of range: {index}, available 0..{len(matches) - 1}",
        )
        if "capture" in target or "device" in target:
            require(
                len({(r["process"]["path"], r["device_id"]) for r in matches}) == 1,
                "multiple sources for local occurrence; include capture and device",
            )
            start = Decimal(matches[index]["start_us"])
            require(
                sum(Decimal(r["start_us"]) == start for r in matches) == 1,
                "ambiguous local occurrence: equal start times; inspect --launches for CSV lines",
            )
        matches = [matches[index]]
    require(
        len(matches) == 1,
        f"target ambiguous/missing: {len(matches)} matches for {target['name']!r}; "
        "select each occurrence explicitly or use inspect --launches to narrow by capture",
    )
    return matches[0]


def select_records(data, identity, *, offline=False):
    require(isinstance(identity, dict), "identity must be a JSON object")
    targets = identity.get("kernels")
    if targets == "all":
        records = data["records"]
        require(
            records
            and all(positive(row["duration_us"]) for row in records)
            and (
                offline
                or len({(r["process"]["path"], r["device_id"]) for r in records}) == 1
            ),
            "timed launches required; bound selection needs one process and device",
        )
        return records
    require(
        isinstance(targets, list) and targets,
        "describe the target invocation with a nonempty kernels list",
    )
    by_name = defaultdict(list)
    for row in data["records"]:
        by_name[row["op_name"]].append(row)
    selected, used = [], set()
    allowed = {"name", "occurrence"}
    if offline:
        allowed.update(("capture", "device"))
    for target in targets:
        require(
            isinstance(target, dict)
            and set(target) <= allowed
            and isinstance(target.get("name"), str)
            and target["name"].strip(),
            "each kernel needs an exact op_summary name and optional occurrence; "
            "capture and device are offline selectors",
        )
        record = _select_target(data, by_name, target)
        key = (record["source"]["path"], record["line"])
        require(key not in used, "same launch selected more than once")
        used.add(key)
        require(
            positive(record["duration_us"]), "Task Duration must be finite and positive"
        )
        selected.append(record)
    return selected


def selection_summary(records):
    """Summarize only the chosen launches, never infer an invocation boundary."""
    groups = defaultdict(list)
    for row in records:
        capture = capture_path(row)
        groups[capture, row["pid"], row["device_id"]].append(row)
    return {
        "launches": len(records),
        "duration_us": invocation(records)["duration_us"],
        "capture_count": len({key[0] for key in groups}),
        "pids": sorted({key[1] for key in groups}),
        "devices": sorted({key[2] for key in groups}),
        "groups": [
            {
                "capture": capture,
                "pid": pid,
                "device_id": device,
                "launches": len(rows),
                "duration_us": invocation(rows)["duration_us"],
            }
            for (capture, pid, device), rows in groups.items()
        ],
    }


def invocation(records):
    return {
        "duration_us": float(
            sum(Decimal(r["raw"]["Task Duration(us)"]) for r in records)
        ),
        "statistic": "sum_of_target_kernel_durations",
        "records": records,
    }


def measurements(records, binding=None):
    return common_measurements(records, binding, task_ids=True)


def build_report(root, case_id, identity=None, protocol=None, conditions=None):
    data = inspect_collection(root)
    report = report_from_data(data, case_id, identity, protocol, conditions)
    sources = {Path(row["source"]["path"]) for row in data["records"]}
    report["evidence"].extend(
        receipt(path)
        for path in sorted({task_table(p) for p in sources} - sources)
        if path.is_file()
    )
    return report


def report_from_data(
    data, case_id, identity=None, protocol=None, conditions=None, binding=None
):
    result = {
        **data,
        "case_id": case_id,
        "identity": identity or {},
        "protocol": protocol or {},
        "conditions": conditions or {},
        "performance_eligible": False,
        "status": "diagnostic_valid"
        if data["records"] and all(positive(r["duration_us"]) for r in data["records"])
        else "incomplete",
        "measurements": measurements(data["records"], binding),
        "limitations": [],
    }
    if identity:
        chosen = select_records(data, identity, offline=binding is None)
        result["invocation"] = invocation(chosen)
        result["selection_summary"] = selection_summary(chosen)
        result["selection"] = selection_view(data["records"], chosen)
    return result


def write_report(report, out):
    out = Path(out).resolve()
    check_report_output(report, out)
    lines = ["# msprof 专项报告", "", f"case: {report['case_id']}", ""]
    chosen = set()
    if report.get("invocation"):
        selected = report["invocation"]["records"]
        chosen = {(r["source"]["path"], r["line"]) for r in selected}
        lines += [
            f"已选 {len(chosen)} 条，共 {len(report['records'])} 条。",
            "",
            *selection_lines(selection_summary(selected)),
        ]
    lines += [
        "| kernel | device | PID | stream/task | duration (µs) | source | 选中 |",
        "|---|---:|---:|---|---:|---|---|",
    ]
    for r in report["records"]:
        name = r["op_name"].replace("|", "\\|").replace("\n", " ")
        mark = "✓" if (r["source"]["path"], r["line"]) in chosen else ""
        lines.append(
            f"| {name} | {r['device_id']} | {r['pid']} | {r['stream_id']}/{r['task_id']} | "
            f"{r['duration_us']} | {r['source']['path']}:{r['line']} | {mark} |"
        )
    report_path = str(out / "profile-report.json")
    write_report_files(out, {**report, "report": report_path}, lines)
    report["report"] = report_path


def offline_identity(value, picks):
    """Normalize equivalent CLI forms before selecting or checking a report."""
    if picks:
        return {
            "kernels": [
                {
                    "capture": capture,
                    "device": int(device),
                    "name": name,
                    "occurrence": int(index),
                }
                for capture, device, name, index in picks
            ]
        }
    if value is None:
        return None
    identity = json.loads(
        value if value.lstrip().startswith("{") else Path(value).read_bytes()
    )
    require(
        isinstance(identity, dict), "--identity expects a JSON object or its file path"
    )
    return identity


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    env = sub.add_parser("env")
    env.add_argument("--tool")
    command = sub.add_parser("command")
    command.add_argument("--tool", default="msprof")
    command.add_argument("--output", required=True)
    command.add_argument(
        "--option",
        action="append",
        help="replace defaults with explicit --name=value entries",
    )
    command.add_argument("runner", nargs=argparse.REMAINDER)
    inspect = sub.add_parser("inspect")
    inspect.add_argument("root", type=Path)
    inspect.add_argument("--out", type=Path)
    inspect.add_argument(
        "--launches",
        action="store_true",
        help="read-only launch view, with local occurrence and raw line",
    )
    inspect.add_argument("--name", help="exact Op Name or substring to find candidates")
    inspect.add_argument(
        "--capture",
        help="capture folder containing host/info.json, absolute or relative to root",
    )
    inspect.add_argument(
        "--occurrence",
        type=int,
        help="zero-based within a capture, device and exact name",
    )
    inspect.add_argument(
        "--limit", type=int, help="maximum launches to display (default 20)"
    )
    report = sub.add_parser("report")
    report.add_argument("root", type=Path)
    report.add_argument("--case-id")
    selector = report.add_mutually_exclusive_group()
    selector.add_argument(
        "--identity",
        help="JSON file or inline object with kernels=all or a list of targets",
    )
    selector.add_argument(
        "--pick",
        nargs=4,
        action="append",
        metavar=("CAPTURE", "DEVICE", "OP_NAME", "OCCURRENCE"),
        help="Select one local launch without JSON. Repeat to sum multiple launches.",
    )
    report.add_argument(
        "--reuse", action="store_true", help="reuse an equivalent prior publication"
    )
    report.add_argument("--plan", type=Path)
    report.add_argument("--attempt", type=Path)
    report.add_argument("--conditions", type=Path)
    report.add_argument("--out", type=Path, required=True)
    add_brief_option(inspect, report)
    args = parser.parse_args()
    try:
        if args.action == "env":
            result = capabilities(find_tool(args.tool))
        elif args.action == "command":
            runner = args.runner[1:] if args.runner[:1] == ["--"] else args.runner
            result = {
                "argv": build_command(args.tool, runner, args.output, args.option)
            }
        elif args.action == "inspect":
            result = inspect_collection(args.root)
            if args.launches or any(
                x is not None
                for x in (args.name, args.capture, args.occurrence, args.limit)
            ):
                result = launch_view(
                    result,
                    name=args.name,
                    capture=args.capture,
                    occurrence=args.occurrence,
                    limit=20 if args.limit is None else args.limit,
                )
            if args.out:
                with args.out.open("x") as stream:
                    json.dump(result, stream, indent=2, allow_nan=False)
        else:
            from report_common import report_reuse

            with report_reuse(args.reuse, args) as reuse:
                conditions = (
                    json.loads(args.conditions.read_text()) if args.conditions else None
                )
                if args.plan or args.attempt:
                    require(
                        args.plan
                        and args.attempt
                        and args.identity is None
                        and args.pick is None
                        and not args.case_id,
                        "bound reports take case and identity from --plan and --attempt together",
                    )
                    import report_contract

                    adapter = report_contract.backend({"provider": "msprof"})
                    require(
                        args.root.resolve()
                        == adapter.output_path(json.loads(args.attempt.read_text())),
                        "report root differs from bound capture",
                    )
                    result = adapter.build_bound_report(
                        args.plan, args.attempt, args.out, conditions
                    )
                else:
                    require(args.case_id, "--case-id required for an unbound report")
                    identity = offline_identity(args.identity, args.pick)
                    result = build_report(
                        args.root, args.case_id, identity, conditions=conditions
                    )
                    write_report(result, args.out)
        brief = getattr(args, "brief", False)
        if brief and "records" in result:
            if args.action == "report":
                import report_contract

                result = report_contract.backend(result).overview(result)
            else:
                result = overview(result)
        if args.action == "report" and args.reuse:
            result["publication"] = reuse
        print(
            json.dumps(
                result, ensure_ascii=False, indent=None if brief else 2, allow_nan=False
            )
        )
        return 0
    except (
        OSError,
        ValueError,
        KeyError,
        ArithmeticError,
        subprocess.TimeoutExpired,
    ) as error:
        print(
            json.dumps({"status": "failed", "reason": str(error)}, ensure_ascii=False)
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
