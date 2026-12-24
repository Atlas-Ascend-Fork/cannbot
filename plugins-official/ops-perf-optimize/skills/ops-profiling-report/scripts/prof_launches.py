# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Read launch evidence without requiring device binding or a report directory."""

import csv
from collections import defaultdict
from pathlib import Path


def basic_scope(row):
    """Resolve one BasicInfo group. Symbols, ordinals and PIDs can repeat across roots."""
    parent = Path(row["source"]["path"]).parent
    symbol = parent.parent if parent.name.isdecimal() else parent
    capture = next((p for p in parent.parents if p.name.startswith("OPPROF_")), None)
    if parent.name.startswith("OPPROF_"):
        capture = parent
    return capture or symbol, symbol, row["device_id"], row["pid"], row["op_name"]


def basic_location(row):
    capture, symbol, device, pid, name = basic_scope(row)
    path = Path(row["source"]["path"])
    location = {
        "name": name,
        "capture": str(capture),
        "device": device,
        "pid": pid,
        "source": str(path),
        "line": row["line"],
        "duration_us": row["duration_us"],
    }
    if path.parent.name.isdecimal():
        location.update(runtime=symbol.name, directory=path.parent.name)
    return location


def capture_path(root, capture):
    if capture is None:
        return None
    root = Path(root)
    return ((root.parent if root.is_file() else root) / capture).resolve()


def ordered_launches(matches):
    """Keep raw extraction order intact. Numeric directories are local to a symbol."""
    paths = {Path(row["source"]["path"]) for row in matches}
    if len(paths) == 1:
        return sorted(matches, key=lambda row: row["line"])
    ordinals = {
        path: int(path.parent.name) for path in paths if path.parent.name.isdecimal()
    }
    if len({path.parent.parent for path in paths}) != 1 or len(
        set(ordinals.values())
    ) != len(paths):
        raise ValueError(
            "ambiguous launch order: expected one CSV per distinct numeric "
            "directory under a single runtime symbol; candidates: "
            + ", ".join(map(str, sorted(paths)))
        )
    return sorted(
        matches, key=lambda row: (ordinals[Path(row["source"]["path"])], row["line"])
    )


def _basic_groups(data, name, capture, limit, issues):
    scope = capture_path(data["collection_root"], capture)
    groups = defaultdict(list)
    for row in data["records"]:
        key = basic_scope(row)
        if scope is None or key[0] == scope:
            groups[key].append(row)
    if scope is not None and not groups:
        available = sorted({str(basic_scope(r)[0]) for r in data["records"]})
        issues.append(
            f"No launches in {scope}. Available captures: {available[:limit]}"
        )
    if data.get("missing_op_names"):
        issues.append(f"Missing exact Op Name {data['missing_op_names']}.")
    fuzzy = bool(name) and not any(key[-1] == name for key in groups)
    if fuzzy:
        issues.append(
            f"Exact Op Name {name!r} not found. Search hits are candidates only."
        )
        hits = {}
        for key, rows in groups.items():
            if (
                name.casefold() in key[-1].casefold()
                or name.casefold() in key[1].name.casefold()
            ):
                hits[key] = rows
        groups = hits
    elif name:
        groups = {key: rows for key, rows in groups.items() if key[-1] == name}
    return groups, fuzzy


def _basic_launches(groups, occurrence, limit, issues):
    matches, matched = [], 0
    ambiguous = False
    for key, rows in groups.items():
        order = (
            "line"
            if len({r["source"]["path"] for r in rows}) == 1
            else "numeric_directory,line"
        )
        try:
            rows = ordered_launches(rows)
        except ValueError as exc:
            issues.append(str(exc))
            ambiguous = True
            order = None
        if order and occurrence is not None and occurrence >= len(rows):
            issues.append(
                f"occurrence {occurrence} out of range for {key[-1]!r} in {key[1]} ({len(rows)} launches)"
            )
            continue
        for i, row in enumerate(rows):
            if order and occurrence is not None and occurrence != i:
                continue
            matched += 1
            if matched > limit:
                continue
            matches.append(
                dict(
                    **basic_location(row),
                    occurrence=i if order else None,
                    order=order,
                    group_size=len(rows),
                )
            )
    return matches, matched, ambiguous


def basic_view(data, *, name=None, occurrence=None, capture=None, limit=20):
    """Explicitly separate search hits from selections. Never resolve by display index."""
    if occurrence is not None and (type(occurrence) is not int or occurrence < 0):
        raise ValueError("occurrence must be a nonnegative integer")
    if type(limit) is not int or limit < 1:
        raise ValueError("limit must be a positive integer")
    issues = []
    groups, fuzzy = _basic_groups(data, name, capture, limit, issues)
    matches, matched, ambiguous = _basic_launches(groups, occurrence, limit, issues)
    if occurrence is not None and len(groups) > 1:
        issues.append(
            "Multiple launch groups. Narrow by capture, exact Op Name or CSV path."
        )
        ambiguous = True
    status = (
        "ambiguous"
        if ambiguous or (fuzzy and matches)
        else ("ok" if matches else "no_match")
    )
    if data.get("missing_op_names") and matched:
        status = "partial"
    result = {
        "provider": "msopprof",
        "status": status,
        "total": len(data["records"]),
        "matched": matched,
        "truncated": matched > limit,
        "launches": matches,
        "occurrence_scope": "capture, runtime directory, device, PID and exact Op Name",
        "issues": issues,
    }
    if data.get("name_candidates"):
        result["name_candidates"] = data["name_candidates"]
    if status == "ok" and matched == 1:
        item = matches[0]
        result.update(
            selected=item,
            report_args=["--basic-info", item["source"], "--line", str(item["line"])],
        )
    return result


def _inspect_files(root, paths, provider, options):
    """Read timing CSVs only. Keep damaged neighbours visible without inventing a rank."""
    import report_contract

    tools = report_contract.backend({"provider": provider}).tools
    records, issues = [], []
    for path in paths:
        try:
            if not path.is_file() or not path.resolve(strict=True).is_relative_to(root):
                raise ValueError("Expected a regular CSV within collection")
            records.extend(tools.inspect_collection(path)["records"])
        except (OSError, ValueError, KeyError, ArithmeticError, csv.Error) as error:
            issues.append(f"{path}: {error}")
    if provider == "msprof":
        # A complete report checks all shards of one process together. This
        # read-only view also keeps records from intact sibling captures.
        seen = set()
        for row in records:
            key = (row["process"]["path"], *tools.summary_key(row))
            if key in seen:
                issues.append(
                    f"Duplicate device task at {row['source']['path']}:{row['line']}"
                )
            seen.add(key)
    data = {"provider": provider, "collection_root": str(root), "records": records}
    view = basic_view if provider == "msopprof" else tools.launch_view
    result = view(data, **options)
    if issues:
        result["issues"].extend(issues[: options["limit"]])
        result["issue_count"] = len(issues)
        result["status"] = "partial"
        for field in ("selected", "identity", "report_args"):
            result.pop(field, None)
    return result


def query(path, *, name=None, occurrence=None, capture=None, limit=20):
    """Read one CSV or a mixed directory of device launches; no implicit collection."""
    root = Path(path).resolve(strict=True)
    paths = defaultdict(list)
    candidates = [root] if root.is_file() else sorted(root.rglob("*.csv"))
    for entry in candidates:
        if entry.suffix != ".csv":
            continue
        if entry.name.startswith("OpBasicInfo"):
            paths["msopprof"].append(entry)
        elif entry.name.startswith("op_summary"):
            paths["msprof"].append(entry)
    args = {"name": name, "occurrence": occurrence, "capture": capture, "limit": limit}
    views = [
        _inspect_files(root, files, provider, args) for provider, files in paths.items()
    ]
    if len(views) == 1:
        return views[0]
    issues = [issue for v in views for issue in v["issues"]]
    hits = [v for v in views if v["matched"]]
    if len(hits) == 1 and not any(v["status"] == "partial" for v in views):
        return hits[0]
    if not views:
        issues.append("No OpBasicInfo*.csv or op_summary*.csv found")
    if len(hits) > 1:
        issues.append(
            "Both providers matched. Select a collection or a CSV for precise lookup."
        )
    counts = sum(v["matched"] for v in views)
    status = (
        "partial"
        if any(v["status"] == "partial" for v in views)
        else ("ambiguous" if hits else "no_match")
    )
    return {
        "provider": "mixed" if views else None,
        "status": status,
        "matched": counts,
        "total": sum(v["total"] for v in views),
        "issues": issues,
        "truncated": counts > limit,
        "launches": [
            dict(row, provider=v["provider"]) for v in views for row in v["launches"]
        ][:limit],
    }
