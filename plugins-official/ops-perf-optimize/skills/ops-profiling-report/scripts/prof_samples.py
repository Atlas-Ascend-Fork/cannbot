# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Describe device duration samples without interpreting them as independent trials."""

import csv
import hashlib
import json
import re
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

import prof_launches
import report_contract
from prof_archive import Archive
from prof_stats import summarize

_ERRORS = (
    OSError,
    ValueError,
    TypeError,
    KeyError,
    ArithmeticError,
    csv.Error,
    RecursionError,
    AttributeError,
)
_METRICS = (
    "PipeUtilization",
    "ArithmeticUtilization",
    "Memory",
    "MemoryUB",
    "MemoryL0",
    "ResourceConflictRatio",
    "L2Cache",
    "Roofline",
    "trace",
)


def _number(value, integer=False):
    if isinstance(value, bool):
        return None
    return report_contract.backend({"provider": "msopprof"}).tools.number(
        value, integer
    )


def _conditions(keys, protocol=None, supplied=None):
    protocol = protocol or {}
    supplied = supplied or {}
    evidence = {**protocol, **supplied}
    return {
        "observed": sorted(keys),
        "warmup": evidence.get("warmup"),
        "replay_mode": evidence.get("replay_mode"),
        "cache": evidence.get("cache", evidence.get("cache_control")),
        "set": evidence.get("set"),
        "metric": evidence.get("aic_metrics"),
    }


def _warmup(root, capture, pid):
    """Use only a log naming this PID inside the requested input tree."""
    if pid is None:
        return None
    for path in (
        capture.parent / "log",
        capture.parent / "run.log",
        capture.parent.parent / (capture.parent.name + ".log"),
    ):
        if not path.is_relative_to(root) or not path.is_file() or path.is_symlink():
            continue
        try:
            with path.open("rb") as f:
                data = f.read(128 * 1024).decode(errors="replace")
        except OSError:
            continue
        hits = set(re.findall(rf"\[{pid}\][^\n]*Warm Up enabled\. times:(\d+)", data))
        if len(hits) == 1:
            return int(hits.pop())
    return None


def _observed(files):
    observed = set()
    for metric in _METRICS:
        pattern = metric + r"(?:_\d+)?\.(?:csv|json)(?:\.gz)?"
        if any(re.fullmatch(pattern, f) for f in files):
            observed.add(metric)
    return observed


def _row(provider, record, location, conditions):
    fields = (
        "capture",
        "source",
        "line",
        "name",
        "pid",
        "device",
        "occurrence",
        "stream",
        "task",
        "start_us",
        "runtime",
        "runtime_type",
        "member",
    )
    info = {k: location.get(k) for k in fields if k in location}
    raw = record.get("raw") or {}
    return dict(
        provider=provider,
        **info,
        op_type=location.get("runtime_type")
        or record.get("op_type")
        or raw.get("Op Type"),
        duration_us=_number(record.get("duration_us")),
        current_frequency_mhz=_number(
            record.get("current_frequency_mhz", raw.get("Current Freq"))
        ),
        rated_frequency_mhz=_number(
            record.get("rated_frequency_mhz", raw.get("Rated Freq"))
        ),
        block_dim=_number(record.get("block_dim", raw.get("Block Num")), True),
        mix_block_dim=_number(
            record.get(
                "mix_block_dim", raw.get("Mix Block Num", raw.get("Mix Block Dim"))
            ),
            True,
        ),
        conditions=conditions,
    )


def _report_locations(tools, records, issues):
    # A saved report is untrusted. Never follow paths to adjacent task_time files.
    locations = [tools.location(r) for r in sorted(records, key=tools.launch_order)]
    groups = defaultdict(list)
    for loc in locations:
        groups[loc["capture"], loc["device"], loc["name"]].append(loc)
    for group in groups.values():
        times = [Decimal(row["start_us"]) for row in group]
        for i, loc in enumerate(group):
            same_previous = i > 0 and times[i - 1] == times[i]
            same_next = i + 1 < len(group) and times[i] == times[i + 1]
            if same_previous or same_next:
                loc["occurrence"] = None
                issues.append("ambiguous report occurrence")
            else:
                loc["occurrence"] = i
    return locations


def _source_metrics(source, files):
    available = files.get(source.parent, ())
    siblings = [
        f for f in available if f.startswith("OpBasicInfo") and f.endswith(".csv")
    ]
    if len(siblings) > 1:
        suffix = source.stem.removeprefix("OpBasicInfo")
        available = [f for f in available if suffix and Path(f).stem.endswith(suffix)]
    return _observed(available)


def _ms_conditions(root, provider, loc, files, protocol, supplied):
    observed = _source_metrics(Path(loc["source"]), files)
    if protocol and protocol.get("aic_metrics") not in (None, "BasicInfo"):
        observed.add(str(protocol["aic_metrics"]))
    if protocol and protocol.get("set"):
        observed.add("set=" + str(protocol["set"]))
    conditions = _conditions(observed, protocol, supplied)
    conditions["coverage"] = (
        "pmu_or_trace"
        if observed
        else "basic_info"
        if provider == "msopprof"
        else "task_summary"
    )
    if provider == "msopprof" and conditions["warmup"] is None and files:
        conditions["warmup"] = _warmup(root, Path(loc["capture"]), loc["pid"])
    return conditions


def _ms_rows(root, provider, records, files, issues, protocol=None, supplied=None):
    if not records:
        return
    tools = report_contract.backend({"provider": provider}).tools
    data = {"collection_root": str(root), "records": records}
    select = prof_launches.basic_view if provider == "msopprof" else tools.launch_view
    if root.is_file() and root.suffix == ".json" and provider == "msprof":
        locations = _report_locations(tools, records, issues)
    else:
        view = select(data, limit=len(records))
        issues.extend(view["issues"])
        locations = view["launches"]
    index = {(r["source"]["path"], r["line"]): r for r in records}
    for loc in locations:
        record = index[loc["source"], loc["line"]]
        conditions = _ms_conditions(root, provider, loc, files, protocol, supplied)
        row = _row(provider, record, loc, conditions)
        if "csv_rows" in record:
            row["csv_rows"] = record["csv_rows"]
        yield row


def _compute_rows(archive, leaf, filename, issues):
    packed = archive.kind == "npu-rep"
    source = archive.path if packed else leaf.directory / filename
    capture = archive.path if packed else leaf.directory
    for line, value in enumerate(leaf.read(filename).splitlines(), 1):
        if not value.strip():
            continue
        try:
            raw = json.loads(value)
        except (ValueError, RecursionError) as exc:
            issues.append(f"{leaf.path}/{filename}:{line}: {exc}")
            continue
        if not isinstance(raw, dict) or raw.get("category") != "OpInfoSummary":
            continue
        record = {
            "raw": raw,
            "duration_us": raw.get("Task Duration(us)"),
            "block_dim": raw.get("Block Dim"),
        }
        loc = {
            "capture": str(capture),
            "source": str(source),
            "line": line,
            "name": raw["Op Name"],
            "pid": _number(raw.get("Pid"), True),
            "device": _number(raw.get("Device Id"), True),
            "occurrence": _number(raw.get("launch_index"), True),
        }
        if packed:
            loc["member"] = filename if leaf.path == "." else f"{leaf.path}/{filename}"
        conditions = _conditions(_observed(leaf.files), supplied=raw)
        conditions["coverage"] = "op_info_summary"
        yield _row("npu-compute", record, loc, conditions)


def _reported(path, issues):
    """Only list selected rows stored in the report. Do not follow its file references."""
    if path.stat().st_size > 64 * 1024 * 1024:
        raise ValueError("large report: inspect original data directly")
    obj = json.loads(path.read_bytes())
    if not isinstance(obj, dict) or obj.get("provider") not in ("msopprof", "msprof"):
        raise ValueError("expected msprof or msopprof specialist report")
    if not isinstance(obj.get("records"), list) or not isinstance(
        obj.get("invocation", {}), dict
    ):
        raise TypeError("expected specialist report with records")
    rows = (obj.get("invocation") or {}).get("records")
    if not rows:
        rows = (
            [obj["selected_record"]] if obj.get("selected_record") else obj["records"]
        )
    if not all(isinstance(r, dict) for r in obj["records"]) or not isinstance(
        rows, list
    ):
        raise ValueError("malformed report rows")
    # Retain numbering from the complete inventory, even for selected reports.
    wanted = {(r["source"]["path"], r["line"]) for r in rows}
    for row in _ms_rows(
        path,
        obj["provider"],
        obj["records"],
        {},
        issues,
        obj.get("protocol"),
        obj.get("conditions"),
    ):
        if (row["source"], row["line"]) in wanted:
            selector = (
                obj.get("identity")
                if obj.get("device_evidence")
                else obj.get("selector")
            )
            single_basic = len(wanted) == 1 and obj["provider"] == "msopprof"
            if single_basic and selector and "occurrence" in selector:
                row["occurrence"] = selector["occurrence"]
            yield dict(row, report=str(path), verified=False)


def _csv_records(path, provider):
    tools = report_contract.backend({"provider": provider}).tools
    parsed = tools.inspect_collection(path)["records"]
    if provider == "msopprof":
        for record in parsed:
            record["csv_rows"] = len(parsed)
    return parsed


def _collect_leaf(archive, leaf, member, by_provider, issues):
    for f in leaf.files:
        local = f if leaf.path == "." else leaf.path + "/" + f
        if member and member not in (leaf.path, local):
            continue
        if f.lower() == "summary.jsonl":
            try:
                yield from _compute_rows(archive, leaf, f, issues)
            except _ERRORS as e:
                issues.append(f"{leaf.path}/{f}: {e}")
        if not leaf.directory or not f.endswith(".csv"):
            continue
        if f.startswith("OpBasicInfo"):
            provider = "msopprof"
        elif f.startswith("op_summary"):
            provider = "msprof"
        else:
            continue
        path = leaf.directory / f
        try:
            parsed = _csv_records(path, provider)
            by_provider[provider].extend(parsed)
        except _ERRORS as e:
            issues.append(f"{path}: {e}")


def _collect(root, member, issues):
    if root.is_file() and root.suffix == ".json" and member is None:
        yield from _reported(root, issues)
        return
    by_provider = defaultdict(list)
    indicators = {}
    with Archive(root) as archive:
        issues.extend(archive.issues)
        for leaf in archive.leaves:
            if leaf.directory:
                indicators[leaf.directory] = leaf.files
            yield from _collect_leaf(archive, leaf, member, by_provider, issues)
    for provider, rows in by_provider.items():
        yield from _ms_rows(root, provider, rows, indicators, issues)


def _group(row):
    # No case identity is implied by a common Op Name, PID, or launch geometry.
    fields = (
        "label",
        "provider",
        "device",
        "name",
        "op_type",
        "current_frequency_mhz",
        "rated_frequency_mhz",
        "block_dim",
        "mix_block_dim",
        "conditions",
    )
    group = {key: row.get(key) for key in fields}
    if not row["label"]:
        group.update(capture=row["capture"], sample=row["id"])
    return group


def _matching_rows(root, member, capture, name, occurrence, candidates, issues):
    scope = prof_launches.capture_path(root, capture)
    matched = False
    for row in _collect(root, member, issues):
        if not isinstance(row.get("name"), str) or not row["name"]:
            issues.append(f"{root}: missing name")
            continue
        if scope is not None and str(scope) != row["capture"]:
            continue
        candidates.add(row["name"])
        if name is not None and row["name"] != name:
            continue
        if occurrence is not None and row.get("occurrence") != occurrence:
            continue
        matched = True
        yield row
    if not matched:
        issues.append(f"{root}: no matching device records")


def _mark_duplicate(row, tasks, issues):
    task = (
        row["capture"],
        row["device"],
        row["stream"],
        row["task"],
        Decimal(row["start_us"]),
    )
    previous = tasks.setdefault(task, row)
    if row is previous:
        return
    issues.append(f"{row['id']}: duplicate task of {previous['id']}")
    row["duplicate_of"] = previous["id"]
    if any(previous[k] != row[k] for k in ("name", "duration_us", "pid")):
        previous["conflict"] = row["conflict"] = True


def _distinct_locations(rows, index, label, seen, tasks, issues):
    for row in rows:
        key = row["source"], row.get("member"), row["line"]
        if key in seen:
            issues.append(f"repeated location {seen[key]}: {key}")
            continue
        row["label"] = label
        row["input_index"] = index
        row["id"] = hashlib.sha256(json.dumps(key).encode()).hexdigest()[:16]
        seen[key] = row["id"]
        if row["provider"] == "msprof":
            _mark_duplicate(row, tasks, issues)
        if not row["duration_us"] or row["duration_us"] < 0:
            issues.append(f"{row['id']}: no positive duration")
        yield row


def _summary(group, limit):
    valid = []
    for row in group:
        duration = row["duration_us"]
        if row.get("duplicate_of") or row.get("conflict"):
            continue
        if duration and duration > 0:
            valid.append(duration)
    return dict(
        **_group(group[0]),
        sample_ids=[r["id"] for r in group[:limit]],
        sample_count=len(group),
        capture_count=len({r["capture"] for r in group}),
        stats_us=summarize(valid),
    )


def query(
    paths,
    *,
    labels=None,
    name=None,
    capture=None,
    occurrence=None,
    member=None,
    limit=20,
):
    """Read raw durations, separated by explicit workload labels and known conditions."""
    invalid_inputs = not paths or limit < 1
    if invalid_inputs or (occurrence is not None and occurrence < 0):
        raise ValueError("provide paths, positive limit and nonnegative occurrence")
    if labels and len(labels) not in (1, len(paths)):
        raise ValueError("use one shared label or one label per input path")
    issues = []
    samples = []
    candidates = set()
    seen = {}
    groups = defaultdict(list)
    tasks = {}
    for i, path in enumerate(paths):
        try:
            root = Path(path).resolve(strict=True)
            label = labels[i if len(labels) > 1 else 0] if labels else None
            rows = _matching_rows(
                root, member, capture, name, occurrence, candidates, issues
            )
            for row in _distinct_locations(rows, i, label, seen, tasks, issues):
                samples.append(row)
                groups[json.dumps(_group(row), sort_keys=True)].append(row)
        except _ERRORS as e:
            issues.append(f"{path}: {e}")
    return _result(samples, groups, candidates, issues, limit)


def _result(samples, groups, candidates, issues, limit):
    summaries = [_summary(group, limit) for group in groups.values()]
    return {
        "view": "samples",
        "status": "partial"
        if issues and samples
        else ("ok" if samples else "no_match"),
        "sample_count": len(samples),
        "samples": samples[:limit],
        "group_count": len(summaries),
        "groups": summaries[:limit],
        "truncated": len(samples) > limit or len(summaries) > limit,
        "issues": issues[:limit],
        "issue_count": len(issues),
        "candidate_names": sorted(candidates)[:limit] if not samples else [],
        "performance_eligible": False,
        "method": "Task Duration(us) per launch. std: sample (n-1); quantiles: linear at p*(n-1).",
        "scope": (
            "Only explicit case labels pool records with matching observed settings. "
            "Null means unknown, not evidence of comparability. No outliers removed."
        ),
    }
