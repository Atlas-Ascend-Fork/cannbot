# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Join explicit CSV workload labels to offline sample locations. Never run manifest text."""

import csv
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

import prof_samples
from prof_stats import summarize as stats

_FIELDS = ("purpose", "tool", "flags", "warmup", "replay")


def _resolve(root, value, raw):
    base = root / "raw" if raw and (root / "raw").is_dir() else root
    path = (base / value).resolve(strict=True)
    if not path.is_relative_to(root) or not (path.is_dir() or path.is_file()):
        raise ValueError(f"expected a file or directory under {root}: {value}")
    return path


def _resolve_log(root, row, line, issues):
    log = row.get("log") or row.get("log_under_raw")
    if not log:
        return None
    try:
        log = _resolve(root, log, not row.get("log"))
        if not log.is_file():
            raise ValueError("not a log file")
        return log
    except (OSError, RuntimeError, ValueError) as exc:
        issues.append(f"line {line}: log: {exc}")
        return None


def read(root, manifest):
    """Resolve data/log columns relative to root, retaining physical CSV line numbers."""
    root = Path(root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("manifest root must be a directory")
    source = Path(manifest)
    if not source.is_file() or source.stat().st_size > 4 * 1024 * 1024:
        raise ValueError("expected a CSV manifest up to 4 MiB")
    entries, issues = [], []
    with source.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        header = reader.fieldnames or []
        if len(set(header)) != len(header) or not {
            "path",
            "path_under_raw",
        }.intersection(header):
            raise ValueError(
                "expected unique CSV columns including path or path_under_raw"
            )
        for row in reader:
            line = reader.line_num
            if None in row or None in row.values():
                issues.append(f"line {line}: CSV column count mismatch")
                continue
            row = {k: v.strip() or None for k, v in row.items()}
            path = row.get("path") or row.get("path_under_raw")
            if not path:
                issues.append(f"line {line}: missing path")
                continue
            try:
                path = _resolve(root, path, not row.get("path"))
            except (OSError, RuntimeError, ValueError) as exc:
                issues.append(f"line {line}: {exc}")
                continue
            log = _resolve_log(root, row, line, issues)
            entries.append(
                {
                    "root": root,
                    "path": path,
                    "line": line,
                    "log": log,
                    "label": row.get("label") or row.get("case") or row.get("case_id"),
                    **{k: row.get(k) for k in _FIELDS},
                }
            )
    return entries, issues


def _launch_fields(info):
    linked = info.is_symlink() or info.parent.is_symlink()
    if linked or not info.is_file() or info.stat().st_size > 65536:
        raise ValueError("invalid launch metadata")
    fields = {}
    for pair in info.read_text(encoding="utf-8").splitlines():
        key, sep, value = pair.partition("=")
        if not sep:
            continue
        if key in fields and fields[key] != value:
            raise ValueError(f"ambiguous {key}")
        fields[key] = value
    return fields


def _stream(path, row, issues):
    """Associate a launch directory's stream only with matching BasicInfo identity."""
    info = path.parent / "dump" / "op_basic_info.txt"
    if not info.exists() or len(list(path.parent.glob("OpBasicInfo*.csv"))) != 1:
        return None
    try:
        fields = _launch_fields(info)
        for key, field in (
            ("Op Name", "name"),
            ("Device Id", "device"),
            ("Pid", "pid"),
            ("Block Dim", "block_dim"),
        ):
            if row.get(field) is None or fields.get(key) != str(row[field]):
                raise ValueError(f"unmatched {key}")
        stream_id = fields.get("Stream Id", "")
        if not stream_id.isdecimal():
            raise ValueError("unavailable stream ID")
        return int(stream_id)
    except (OSError, ValueError) as exc:
        issues.append(f"{info}: {exc}")
        return None


def _brief(group, rows):
    ids = group.pop("sample_ids")
    for key in ("manifest_line", "pid", "stream", "task"):
        values = [rows[i].get(key) for i in ids]
        if any(v is not None for v in values):
            group[key + "s"] = values
    group["stats_us"] = {k: group["stats_us"][k] for k in ("n", "min", "max", "median")}
    group["declared"] = {
        k: v for k, v in group["declared"].items() if v and k not in ("purpose", "tool")
    }
    group["conditions"] = {
        k: v for k, v in group["conditions"].items() if v is not None and v != []
    }
    return {
        k: v
        for k, v in group.items()
        if v is not None and v != {} and k not in ("capture", "sample", "capture_count")
    }


def _annotate(row, entry, issues):
    source = Path(row["source"])
    root = entry["root"]
    if not source.is_absolute() or not source.resolve().is_relative_to(root):
        raise ValueError("sample source outside root")
    row["manifest_line"] = entry["line"]
    row["purpose"] = entry["purpose"]
    row["source"] = str(source.relative_to(root))
    capture = Path(row["capture"])
    row["capture"] = (
        str(capture.relative_to(root)) if capture.is_relative_to(root) else None
    )
    row.setdefault("task", None)
    if (
        row["provider"] == "msopprof"
        and row.get("csv_rows") == 1
        and not row.get("report")
    ):
        row["stream"] = _stream(source, row, issues)


def _merge_samples(batch, samples, rows, tasks, issues):
    first = batch[0]
    for row in samples:
        entry = batch[row.pop("input_index")]
        if row["id"] in rows:
            previous = rows[row["id"]]
            issues.append(
                f"lines {previous['manifest_line']}, {entry['line']}: "
                "conflicting labels or conditions for the same sample"
            )
            previous["conflict"] = True
            continue
        try:
            _annotate(row, entry, issues)
        except (ValueError, OSError, RuntimeError, csv.Error) as exc:
            issues.append(f"line {entry['line']}: {exc}")
            continue
        if first["tool"] and first["tool"] != row["provider"]:
            issues.append(
                f"line {entry['line']}: declared {first['tool']}, observed {row['provider']}"
            )
        if row["provider"] == "msprof":
            key = (
                row["capture"],
                row["device"],
                row["stream"],
                row["task"],
                Decimal(row["start_us"]),
            )
            prior = tasks.setdefault(key, row)
            if prior is not row and not row.get("duplicate_of"):
                row["conflict"] = prior["conflict"] = True
                issues.append(
                    f"lines {prior['manifest_line']}, {entry['line']}: duplicate task across batches"
                )
        rows[row["id"]] = row


def _summarize_groups(groups, rows, limit, brief):
    output = []
    for g in groups:
        members = []
        for sample_id in g["sample_ids"]:
            row = rows.get(sample_id)
            if row is None or row.get("conflict") or row.get("duplicate_of"):
                continue
            members.append(row)
        if not members:
            continue
        values = [r["duration_us"] for r in members]
        g.update(
            stats_us=stats(v for v in values if v and v > 0),
            values_us=values[:limit],
            sample_ids=[r["id"] for r in members[:limit]],
            sample_count=len(members),
            capture_count=len({m["capture"] for m in members}),
        )
        output.append(_brief(g, rows) if brief else g)
    return output


def summarize(entries, *, limit=20, brief=False):
    """Preserve manifest purpose and observed conditions; never pool unlabelled cases."""
    if limit < 1:
        raise ValueError("expected a positive limit")
    issues = []
    batches = defaultdict(list)
    for entry in entries:
        batches[tuple(entry[k] for k in ("label", *_FIELDS))].append(entry)
    rows, groups = {}, []
    tasks = {}
    for batch in batches.values():
        first = batch[0]
        report = prof_samples.query(
            [e["path"] for e in batch],
            labels=[first["label"]] if first["label"] else None,
            limit=2**31 - 1,
        )
        issues.extend(report["issues"])
        _merge_samples(batch, report["samples"], rows, tasks, issues)
        for g in report["groups"]:
            g.update(purpose=first["purpose"], declared={k: first[k] for k in _FIELDS})
            groups.append(g)
    output = _summarize_groups(groups, rows, limit, brief)
    return {
        "view": "samples",
        "status": "partial" if issues else ("ok" if output else "no_match"),
        "entry_count": len(entries),
        "sample_count": len(rows),
        "samples": [] if brief else list(rows.values())[:limit],
        "group_count": len(output),
        "groups": output[:limit],
        "issues": issues[:limit],
        "issue_count": len(issues),
        "performance_eligible": False,
        "truncated": len(output) > limit or len(rows) > limit,
    }
