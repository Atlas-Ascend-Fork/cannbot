# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Read launch-relative simulator PC and source metrics without executing a model."""

import csv
import heapq
import io
import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import nullcontext

from prof_archive import Archive, open_db
from prof_hotspots_extras import extra_metrics


class _Tables:
    """One DB or one set of sibling CSVs. Never join on IDs across launches."""

    def __init__(self, leaf, db, issues):
        self.leaf = leaf
        self.db = db
        self.issues = issues
        self.declared = {}
        if db is not None:
            objects = db.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view')"
            )
            self.names = {r[0] for r in objects}
        else:
            self.names = {s[:-4] for s in leaf.files if s.endswith(".csv")}
            if "manifest.json" in leaf.files:
                try:
                    data = json.loads(leaf.read("manifest.json"))
                    self.declared = {
                        r["name"]: r["row_count"]
                        for r in data["objects"]
                        if type(r.get("row_count")) is int and r["row_count"] >= 0
                    }
                except (
                    AttributeError,
                    KeyError,
                    TypeError,
                    ValueError,
                    OSError,
                ) as exc:
                    issues.append(f"manifest.json: {exc}")

    def __contains__(self, name):
        return name in self.names

    def rows(self, name):
        if name not in self:
            if self.declared.get(name):
                self.issues.append(
                    f"{name}: manifest declares {self.declared[name]} rows, file missing"
                )
            return
        try:
            if self.db is not None:
                # Callers supply only known table names, never paths from a manifest.
                cursor = self.db.execute(f'SELECT * FROM "{name}"')
                keys = [d[0] for d in cursor.description]
                for values in cursor:
                    yield dict(zip(keys, values))
            else:
                yield from self._csv_rows(name)
        except (csv.Error, ValueError, OSError, sqlite3.Error) as exc:
            self.issues.append(f"{name}: {exc}")

    def _csv_rows(self, name):
        with io.TextIOWrapper(
            self.leaf.open(name + ".csv"), encoding="utf-8-sig", newline=""
        ) as text:
            reader = csv.DictReader(text, strict=True)
            fields = reader.fieldnames or []
            if not fields or len(fields) != len(set(fields)):
                raise ValueError("empty or duplicate CSV header")
            total = invalid = 0
            for row in reader:
                total += 1
                if None in row or None in row.values():
                    invalid += 1
                    continue
                yield row
            if invalid:
                self.issues.append(
                    f"{name}: skipped {invalid} rows with incorrect column count"
                )
            declared = self.declared.get(name)
            if declared is not None and declared != total:
                self.issues.append(
                    f"{name}: manifest declares {declared} rows, read {total}"
                )


def _number(val):
    """Preserve 64-bit PC, ID and tick precision across SQLite/CSV."""
    if isinstance(val, int):
        return val
    if isinstance(val, str):
        try:
            return int(val, 16 if val.lower().startswith("0x") else 10)
        except ValueError:
            pass
    return None


def _dictionary(tables, name, key, value):
    return {
        str(r[key]): str(r[value])
        for r in tables.rows(name)
        if r.get(key) not in (None, "") and r.get(value) not in (None, "")
    }


def _dependency_dispatch(tables):
    # Keep only flow-end IDs. The simulator's delay calculation also needs a
    # matching dispatch tick. A dependency edge alone says nothing about delay.
    waiting = {
        _number(r.get("ExecInstrId"))
        for r in tables.rows("PipeDependency")
        if _number(r.get("FlowEnd")) == 1
    }
    waiting.discard(None)
    dispatch = {}
    if waiting:
        for row in tables.rows("DispatchTime"):
            key, tick = (
                _number(row.get("ExecInstrId")),
                _number(row.get("DispatchTimeTick")),
            )
            if key in waiting and tick is not None:
                dispatch[key] = tick
    return len(waiting), dispatch


def _add_execution(row, event, number, ticks, names, pipes):
    sub = event.get("CoreTypeId")
    sub = str(sub) if sub not in (None, "") else "unknown"
    pipe = event.get("InstrTypeId")
    pipe = str(pipe) if pipe not in (None, "") else "unknown"
    row["ticks"] += ticks
    row["executions"] += 1
    core_label = f"{number if number is not None else '?'}/{names.get(sub, sub)}"
    row["by_core"][core_label] += ticks
    row["by_pipe"][pipes.get(pipe, pipe)] += ticks
    if event.get("ExecInstrName"):
        row["instructions"].add(str(event["ExecInstrName"])[:240])


def _dependency_summary(wait_ids, dispatch, delays):
    if not wait_ids:
        return None
    return {
        "wait_ids": wait_ids,
        "with_dispatch": len(dispatch),
        "with_delay": len(delays),
        "max_delay_ticks": max(delays.values(), default=None),
        "basis": "FlowEnd=1, join ExecInstrId, ExecInstrTickStart minus DispatchTimeTick",
    }


def _events(tables, core):
    names = _dictionary(tables, "CoreTypes", "CoreTypeId", "CoreTypeName")
    pipes = _dictionary(tables, "InstrTypes", "InstrTypeId", "InstrTypeName")
    wait_ids, dispatch = _dependency_dispatch(tables) if core is None else (0, {})
    delays = {}
    rows = {}
    rejected = excluded = 0
    for event in tables.rows("ExecutedInstructions"):
        number = _number(event.get("ExecInstrCoreId"))
        if core is not None and number != core:
            rejected += number is None
            continue
        pc = _number(event.get("SourceInstrAddr"))
        start = _number(event.get("ExecInstrTickStart"))
        end = _number(event.get("ExecInstrTickEnd"))
        invalid_ticks = start is None or end is None or end < start
        if pc is None or pc < 0 or invalid_ticks:
            rejected += 1
            continue
        if dispatch:
            key = _number(event.get("ExecInstrId"))
            if key in dispatch and start >= dispatch[key]:
                delays[key] = start - dispatch[key]
        if pc not in rows:
            rows[pc] = {
                "pc": hex(pc),
                "ticks": 0,
                "executions": 0,
                "by_core": Counter(),
                "by_pipe": Counter(),
                "instructions": set(),
            }
        _add_execution(rows[pc], event, number, end - start, names, pipes)
        # Match AsmMetrics SUM(end - start). Markers may include one-tick corrections.
        excluded += _number(event.get("ExecInstrIsDurationExcluded")) == 1
    if rejected:
        tables.issues.append(
            f"ExecutedInstructions: {rejected} invalid or unassignable rows skipped"
        )
    return rows, excluded, _dependency_summary(wait_ids, dispatch, delays)


def _location(row):
    file_id, line = row.get("FileId"), _number(row.get("LineNum"))
    if file_id not in (None, "") and line is not None and line > 0:
        return str(file_id), line
    return None


def _debug_locations(tables):
    if "SourceInstructions" not in tables or "DebugInfo" not in tables:
        return
    debug = {
        str(r["DebugInfoId"]): _location(
            {"FileId": r.get("SourceFileId"), "LineNum": r.get("DebugInfoLineNum")}
        )
        for r in tables.rows("DebugInfo")
        if r.get("DebugInfoId") not in (None, "")
    }
    for row in tables.rows("SourceInstructions"):
        pc = _number(row.get("SourceInstrAddr"))
        location = debug.get(str(row.get("DebugInfoId")))
        if pc is not None and location:
            yield pc, location


def _aggregate(row):
    ticks = _number(row.get("TickCount"))
    count = _number(row.get("ExecutionCount"))
    if ticks is None or ticks < 0:
        return None
    if count is None or count <= 0:
        return None
    return {"ticks": ticks, "executions": count}


def _hottest(data, limit):
    return heapq.nlargest(
        limit, data, key=lambda k: (data[k]["ticks"], data[k]["executions"])
    )


def _kernel(tables):
    fields = {
        "name",
        "launch_id",
        "exec_time_ticks",
        "frequency_ghz",
        "object_entry_pc",
        "start_pc",
    }
    values = defaultdict(list)
    for r in tables.rows("KernelInfo"):
        key, value = r.get("KernelInfoAttr"), r.get("KernelInfoVal")
        if key in fields and value not in (None, ""):
            values[key].append(str(value))
    repeated = {k for k, v in values.items() if len(v) > 1}
    if repeated:
        tables.issues.append(f"KernelInfo: repeated attributes {sorted(repeated)}")
    if repeated & {"name", "launch_id"}:
        return {"status": "ambiguous", "kernel_candidates": dict(values)}
    return {"kernel": {k: v[0] for k, v in values.items() if k not in repeated}}


def _unique(tables, name, index):
    """An aggregate key represents one PC or file/line. Never take the last duplicate."""
    rows = {}
    duplicates = set()
    for row in tables.rows(name):
        key = index(row)
        if key is None:
            continue
        if key in rows:
            duplicates.add(key)
        else:
            rows[key] = row
    if duplicates:
        tables.issues.append(
            f"{name}: ambiguous duplicate keys {sorted(duplicates)[:5]}, omitted from this view"
        )
        for key in duplicates:
            rows.pop(key)
    return rows


def _asm_mappings(tables, pcs, *, use_counts):
    locations = defaultdict(set)
    for pc, position in _debug_locations(tables):
        locations[pc].add(position)
    asm = {}
    for pc, r in _unique(
        tables, "AsmMetrics", lambda row: _number(row.get("PC"))
    ).items():
        if pc < 0:
            continue
        location = _location(r)
        if location:
            locations[pc].add(location)
        counts = _aggregate(r)
        if counts:
            asm[pc] = counts
            if use_counts:
                pcs[pc] = dict(pc=hex(pc), **counts, instructions=set())
        if pc in pcs and r.get("InstrName") and not pcs[pc]["instructions"]:
            pcs[pc]["instructions"].add(str(r["InstrName"])[:240])

    conflicts = sum(len(locations[pc]) > 1 for pc in locations.keys() & pcs.keys())
    if conflicts:
        tables.issues.append(
            f"{conflicts} PC mappings disagree. Their ticks have no unique source line."
        )
    locations = {
        pc: next(iter(values)) for pc, values in locations.items() if len(values) == 1
    }
    return asm, locations


def _rank_instructions(pcs, locations, source, limit):
    top = []
    for pc in _hottest(pcs, limit):
        item = pcs[pc].copy()
        item["instructions"] = sorted(item["instructions"])
        if pc in locations:
            item["file_id"], item["line"] = locations[pc]
        top.append(item)
    return {
        "source": source,
        "pcs": len(pcs),
        "mapped_pcs": len(locations.keys() & pcs.keys()),
        "executions": sum(r["executions"] for r in pcs.values()) if pcs else None,
        "ticks": sum(r["ticks"] for r in pcs.values()) if pcs else None,
        "top": top,
    }


def _rank_lines(tables, core, limit, files, lines, source):
    line_source = f"{source} via PC mappings" if lines else None
    if core is None:
        aggregate = {}
        for key, row in _unique(tables, "SourceLineMetrics", _location).items():
            counts = _aggregate(row)
            if key and counts:
                aggregate[key] = counts
        if aggregate:
            line_source, lines = "SourceLineMetrics", aggregate
    selected = [
        dict(file_id=f, path=files.get(f), line=n, **lines[f, n])
        for f, n in _hottest(lines, limit)
    ]
    return {"source": line_source, "lines": len(lines), "top": selected}


def _ranking(tables, core, limit):
    files = _dictionary(tables, "SourceFiles", "SourceFileId", "SourceFilePath")
    pcs, excluded, dependency = _events(tables, core)
    dynamic = bool(pcs)
    asm, locations = _asm_mappings(tables, pcs, use_counts=not dynamic and core is None)
    if core is not None and not pcs:
        tables.issues.append(
            "No usable executions for requested core. Aggregate views cover the entire launch."
        )
    source = "ExecutedInstructions" if dynamic else "AsmMetrics" if pcs else None
    lines = defaultdict(Counter)
    for pc, item in pcs.items():
        if pc in locations:
            key = locations[pc]
            lines[key].update(ticks=item["ticks"], executions=item["executions"])
    instructions = _rank_instructions(pcs, locations, source, limit)
    if dependency:
        instructions["dependencies"] = dependency
    if dynamic:
        instructions["duration_excluded_rows_in_sum"] = excluded
    if dynamic and core is None and asm:
        matches = sum(
            pc in pcs and all(pcs[pc][k] == v for k, v in counters.items())
            for pc, counters in asm.items()
        )
        compared = len(asm.keys() | pcs.keys())
        instructions["asm_comparison"] = {"matched": matches, "compared": compared}
        if matches != compared:
            tables.issues.append(
                "Counts or ticks differ from AsmMetrics. Ranking uses ExecutedInstructions."
            )
    return {
        "instructions": instructions,
        "source_lines": _rank_lines(tables, core, limit, files, lines, source),
    }


def _options(archive):
    metrics = (
        "KernelInfo.csv",
        "ExecutedInstructions.csv",
        "AsmMetrics.csv",
        "SourceLineMetrics.csv",
        "TraceBubbles.csv",
        "TraceBubbleSummary.csv",
        "MemoryHeatmapCells.csv",
        "MemoryHeatmapLayout.csv",
        "RooflinePoints.csv",
        "SpeedOfLightData.csv",
    )
    for leaf in archive.leaves:
        if any(name in leaf.files for name in metrics):
            yield leaf.path, leaf, None
        for name in leaf.files:
            if leaf.is_sqlite(name):
                yield (name if leaf.path == "." else f"{leaf.path}/{name}"), leaf, name


def _read_metrics(result, tables, core, limit):
    result.update(_kernel(tables))
    if result.get("status") == "ambiguous":
        result["tables"] = sorted(tables.names)
        return
    rankings = _ranking(tables, core, limit)
    result.update(rankings)
    if core is None:
        result["extras"] = extra_metrics(tables, limit)
    pcs = rankings.get("instructions", {}).get("pcs")
    if pcs or rankings.get("source_lines", {}).get("lines"):
        result["status"] = "partial" if tables.issues else "available"
    elif core is None and any(v.get("preview") for v in result["extras"].values()):
        result["status"] = "partial"
    if core is None and not pcs:
        tables.issues.append(
            "No usable per-PC ticks in ExecutedInstructions or AsmMetrics."
        )


def query(path, *, member=None, core=None, limit=20):
    """Query one launch. Use candidate member paths to resolve multiple input DBs."""
    result = {
        "view": "hotspots",
        "path": str(path),
        "core": core,
        "status": "missing",
        "issues": [],
    }
    with Archive(path) as archive:
        issues = result["issues"]
        issues.extend(archive.issues)
        candidates = list(_options(archive))
        selected = [c for c in candidates if member is None or c[0] == member]
        if not selected:
            selected = [c for c in candidates if c[1].path == member]
        if len(selected) != 1:
            if selected:
                result["status"] = "ambiguous"
            result["candidates"] = [c[0] for c in candidates][:limit]
            result["candidate_count"] = len(candidates)
            issues.append(
                "Choose one launch by member"
                if selected
                else "No matching launch DB or exported tables"
            )
            return result
        key, leaf, name = selected[0]
        result["member"] = key
        try:
            with (
                open_db(leaf, name, steps=100_000_000) if name else nullcontext() as db
            ):
                tables = _Tables(leaf, db, issues)
                _read_metrics(result, tables, core, limit)
            if result["status"] == "ambiguous":
                return result
        except (sqlite3.Error, ValueError, OSError) as exc:
            issues.append(str(exc))
    result["scope"] = (
        "PC 相对本次启动。ticks 累加执行区间，重叠可重复计入。经过时间见 kernel.exec_time_ticks。"
        "kernel 与 extras 为整次启动。源码行沿用报告映射，可能不完整。"
    )
    return result
