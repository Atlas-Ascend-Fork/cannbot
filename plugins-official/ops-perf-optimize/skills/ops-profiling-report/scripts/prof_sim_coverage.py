# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------


"""Inventory NPUSim events by launch. No analyzer, application or tool invocation."""

import csv
import io
import json
import math
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import nullcontext
from pathlib import Path

from prof_archive import Archive, open_db
from prof_hotspots import _number, _options
from prof_table import _text

# Ascend950 helper contract and BiProf bridge.sql / analysis.sql. Only inspect
# known physical tables. Never evaluate SQL from a report view or a manifest.
_INSTR = "ExecutedInstructions"
_FIELDS = {
    _INSTR: "ExecInstrCoreId ExecInstrTickStart ExecInstrTickEnd ExecInstrName",
    "VfPMUMetrics": "MetricId MetricName",
    "VfPMUSummary": "CoreId CoreTypeId VfId VfKernelTicks",
    "VfPMUValues": "CoreId CoreTypeId VfId MetricId MetricValue",
    "SIMDStallReasonTypes": "StallReasonId StallReasonName",
    "SIMDSamplingStats": "ExecInstrId StallReasonId StallCount",
    "SIMTRegisterRead": "ExecInstrId Bias ProcessedAddress",
    "DispatchTime": "ExecInstrId DispatchTimeTick",
    "QueueFullEvents": "CoreId CoreTypeId EventBeginTick EventEndTick",
    "ICacheEvents": "CoreId CoreTypeId EventTimeTick HitStatus",
    "ICacheRefillEvents": "CoreId CoreTypeId EventBeginTick EventEndTick",
    "MemoryRWAccesses": "ExecInstrId AccessedAddress AccessMode AccessTime MemoryType",
    "UbRwStatistics": "ExecInstrId ProcessedBytes UbAccessType",
    "UbBankConflictsCross": "ExecInstrId ConflictCount",
    "SgUbRwAcesses": "ExecInstrId AccessedAddress",
    "UbRwAccesses": "ExecInstrId AccessedAddress",
    "DdrStateSamples": "IntervalStartTick IntervalEndTick DataTotalBytes",
    "SprWriteEvents": "CoreId CoreTypeId EventTick SprName SprValue",
    "AiCoreOccupancy": "CoreId CoreTypeId TickStart TickEnd",
    "PipesUtilization": "CoreId CoreTypeId PipeUtilization",
    "VfIPC": "ExecInstrId ExecIPC",
    "VfSimtIPC": "ExecInstrId ExecIPC",
    "VfPMUDeltasViewPerVf": "CoreId CoreTypeId VfId MetricId MetricDelta",
    "VfPMUViewPerSubcore": "CoreId CoreTypeId MetricId MetricValue",
    "ExecutionMasks": "ExecInstrId Mask",
    "SIMTExecutionMasks": "ExecInstrId FullMask",
    "SIMTGMPatterns": "ExecInstrId ThreadId ProcessedAddress Mask",
    "SIMTSharedPatterns": "ExecInstrId ThreadId ProcessedAddress Mask",
    "ExecQueueUtilization": "CoreId CoreTypeId Tick Util",
    "IssueQueueUtilization": "CoreId CoreTypeId Tick Util",
    "PipeDependency": "ExecInstrId FlowEnd",
    "TraceBubbles": "CoreId CoreTypeId TickStart TickEnd GapTicks",
    "TraceBubbleSummary": "CoreId CoreTypeId BubbleCount",
    "MemoryHeatmapCells": "CoreId CoreTypeId CellRow CellCol ReadAddresses WriteAddresses",
    "SpeedOfLightData": "SolType SolThroughput",
    "RooflinePoints": "FunctionPC DurationTicks ProcessedBytes",
    "SourceInstructions": "SourceInstrAddr SourceInstrText",
    "DebugInfo": "SourceFileId DebugInfoLineNum",
    "AsmMetrics": "PC TickCount ExecutionCount",
    "SourceLineMetrics": "FileId LineNum TickCount ExecutionCount",
    "SourceFiles": "SourceFileId SourceFilePath",
    "CoreTypes": "CoreTypeId CoreTypeName",
}
_TEXT = {
    "ExecInstrName",
    "MetricName",
    "StallReasonName",
    "AccessMode",
    "UbAccessType",
    "SprName",
    "SprValue",
    "SolType",
    "SourceInstrText",
    "SourceFilePath",
    "CoreTypeName",
}
_REAL = {
    "ExecIPC",
    "MetricValue",
    "MetricDelta",
    "PipeUtilization",
    "Util",
    "SolThroughput",
}
_META = {
    "launch_id",
    "name",
    "helper_version",
    "contract_version",
    "arch",
    "chip_id",
    "device_id",
    "cores_per_chip",
    "block_dim",
    "exec_time_ticks",
    "instrs_exec_num",
    "ddr_state_sample_count",
    "rank_id",
    "frequency_ghz",
}
_ERRORS = (OSError, ValueError, TypeError, csv.Error, sqlite3.Error, RecursionError)


def _finite(value):
    try:
        return math.isfinite(float(value))
    except (ValueError, TypeError, OverflowError):
        return False


def _valid(row, fields):
    for field in fields:
        value = row.get(field)
        if field in _TEXT:
            if field == "ExecInstrName" and not isinstance(value, str):
                return False
            if value is None or isinstance(value, bytes) or not str(value).strip():
                return False
            continue
        if field in _REAL:
            if not _finite(value):
                return False
            continue
        value = _number(value)
        if value is None or value < 0:
            return False
        row[field] = value
    for start, end in (
        ("ExecInstrTickStart", "ExecInstrTickEnd"),
        ("EventBeginTick", "EventEndTick"),
        ("TickStart", "TickEnd"),
        ("IntervalStartTick", "IntervalEndTick"),
    ):
        if start in fields and row[end] < row[start]:
            return False
    return (
        row.get("HitStatus", 0) in (0, 1)
        and row.get("FlowEnd", 0) in (0, 1)
        and row.get("AccessMode", "R") in ("R", "W")
        and row.get("LineNum", 1) != 0
        and row.get("DebugInfoLineNum", 1) != 0
    )


def _rows(leaf, db, name, fields, issues):
    if db is not None:
        cursor = db.execute(f'SELECT * FROM "{name}"')
        header = [c[0] for c in cursor.description]
        source = nullcontext(cursor)
    else:
        source = io.TextIOWrapper(
            leaf.open(name + ".csv"), encoding="utf-8-sig", newline=""
        )
    with source as stream:
        if db is None:
            stream = csv.reader(stream, strict=True)
            header = next(stream, [])
        if not header or len(header) != len(set(header)):
            raise ValueError("empty or duplicate header")
        missing = set(fields).difference(header)
        if missing:
            issues.append(f"{name}: missing columns {sorted(missing)}")
        for values in stream:
            yield dict(zip(header, values)) if len(header) == len(values) else {}


def _manifest(leaf, issues):
    if "manifest.json" not in leaf.files:
        return {}
    try:
        objects = json.loads(leaf.read("manifest.json"))["objects"]
        return {
            r["name"]: r
            for r in objects
            if isinstance(r, dict) and r.get("name") in _FIELDS
        }
    except (KeyError, *_ERRORS) as exc:
        issues.append(f"manifest.json: {exc}")
        return {}


def _capture_receipt(base, path, capture, issues):
    try:
        receipt = json.loads(base.read("record-receipt.json", max_bytes=2 << 20))
        if (
            not isinstance(receipt, dict)
            or receipt.get("kind") != "npusim_record"
            or Path(receipt.get("collection_root", "")).parts[-3:] != path.parts[-3:]
        ):
            issues.append("record-receipt.json: unmatched collection_root")
            return False
        for key in ("cores", "features", "target_soc", "sim_soc", "model"):
            if isinstance(receipt.get(key), str):
                capture[key] = receipt[key][:256]
    except _ERRORS as exc:
        issues.append(f"record-receipt.json: {exc}")
        return False
    return True


def _capture(leaf, leaves, issues):
    """Only local siblings and the adapter's raw/npusim_*/record hierarchy."""
    capture = {}
    if ".soc-version" in leaf.files:
        try:
            soc = json.loads(leaf.read(".soc-version", max_bytes=4096))["soc_version"]
            if isinstance(soc, str):
                capture["soc_version"] = soc
        except (KeyError, *_ERRORS) as exc:
            issues.append(f".soc-version: {exc}")
    base = leaf
    path = Path(leaf.path)
    if path.match("raw/npusim_*/record"):
        peers = 0
        for key in leaves:
            peer = Path(key)
            if peer.match("raw/npusim_*/record") and peer.parents[2] == path.parents[2]:
                peers += 1
        if peers != 1:
            return capture
        base = leaves.get(str(path.parents[2]), leaf)
        if "record-receipt.json" in base.files and not _capture_receipt(
            base, path, capture, issues
        ):
            return capture
    if "record.log" not in base.files:
        return capture
    try:
        data = base.read("record.log", max_bytes=8 << 20).decode(
            "utf8", errors="replace"
        )
        records = re.findall(
            r"^(?:\[[^\]\n]+\]\s*)*Collection categories:[ \t]*([a-z,]*)[ \t]*\r?$",
            data,
            re.MULTILINE,
        )
        if len(records) == 1:
            capture["collection"] = records[0].split(",") if records[0] else []
            capture["log"] = str(Path(base.path) / "record.log")
        elif records:
            issues.append("record.log: multiple collection declarations")
    except _ERRORS as exc:
        issues.append(f"record.log: {exc}")
    return capture


def _instruction(row):
    name = row["ExecInstrName"]
    try:
        raw = row.get("ExtendParams")
        params = json.loads(raw) if raw and raw != "{}" else {}
    except (ValueError, TypeError, RecursionError):
        params = {}
    if not isinstance(params, dict):
        params = {}
    masks = "SIMT" in name and all(
        type(params.get(f)) is int and params[f] >= 0
        for f in ("exec_mask", "prdct_mask")
    )
    sync = (
        params.get("is_sync") == 1
        or _number(row.get("ExecInstrIsSynchronization")) == 1
        or name in ("WAIT_FLAG", "SET_FLAG", "PIPE_BARRIER", "GET_BUF", "RLS_BUF")
    )
    return name, masks, sync


class _Evidence:
    """Index exact instruction IDs within one launch. Ambiguous keys never join."""

    def __init__(self, core, limit):
        self.limit = limit
        self.examples = []
        self.example_ids = {}
        self.core = core
        self.instructions = {}
        self.low = None
        self.facts = Counter()
        self.cores = set()
        self.types = defaultdict(Counter)
        self.dictionaries = defaultdict(dict)
        self.duplicates = Counter()
        self.dispatch_ticks = {}
        self.dispatched = set()
        self.replay_keys = True

    def remember(self, name, key, value=True):
        lookup = self.dictionaries[name]
        if key in lookup:
            lookup[key] = None
            self.duplicates[name] += 1
        else:
            lookup[key] = value

    def finish_dispatch(self):
        # Delay derived counts until the full table has ruled out duplicate IDs.
        for key, tick in self.dispatch_ticks.items():
            _, _, start, _, _, sync = self.instructions[key]
            if tick is None:
                self.facts["ambiguous_dispatch_ids"] += 1
            elif tick > start:
                self.facts["dispatch_after_start"] += 1
            else:
                self.dispatched.add(key)
                self.facts["dispatch_matches"] += 1
                self.facts["sync_dispatches"] += sync
        self.dispatch_ticks.clear()

    def observe(self, name, row):
        key = _number(row.get("ExecInstrId"))
        core = _number(row.get("CoreId"))
        sub = _number(row.get("CoreTypeId"))
        if name == _INSTR:
            return self._observe_instruction(row, key, sub), False
        if name == "MemoryRWAccesses":
            key = self._memory_instruction_id(key)
        instr = self.instructions.get(key)
        if instr and "CoreId" not in row:
            core = instr[0]
        linked = bool(
            instr and instr[0] == core and ("CoreTypeId" not in row or sub == instr[1])
        )
        if name == "CoreTypes":
            self.remember(name, str(sub), str(row["CoreTypeName"])[:64])
        if name == "VfPMUMetrics":
            self.remember(name, row["MetricId"])
        if name == "SIMDStallReasonTypes":
            self.remember(name, row["StallReasonId"])
        if self.core is not None and self.core != core:
            return core, linked
        self._observe_core(name, row, core, sub)
        if linked:
            self._observe_linked(name, row, key, instr)
        return core, linked

    def _observe_instruction(self, row, key, sub):
        core = row["ExecInstrCoreId"]
        selected = self.core is None or self.core == core
        if selected:
            op, masks, sync = _instruction(row)
        self.types[str(core)][str(sub) if sub is not None else "?"] += 1
        duplicate = key is not None and key in self.instructions
        invalid_key = key is None or duplicate
        if invalid_key or sub is None or _number(row.get("InstrTypeId")) is None:
            self.replay_keys = False
        if duplicate:
            self.instructions[key] = None
            self.duplicates[_INSTR] += 1
        elif key is not None:
            if selected:
                self.instructions[key] = (
                    core,
                    sub,
                    row["ExecInstrTickStart"],
                    op,
                    masks,
                    sync,
                )
            else:
                self.instructions[key] = (core, sub)
        if not selected:
            return core
        if len(self.examples) < self.limit:
            example = {
                "id": key,
                "core": core,
                "core_type": sub,
                "name": op[:96],
                "start": row["ExecInstrTickStart"],
                "end": row["ExecInstrTickEnd"],
                "dispatch": None,
            }
            self.examples.append(example)
            self.example_ids[key] = example
        self.facts["vf_calls"] += op in ("VF", "VFI", "VF_SIMT")
        self.facts["simt_masks"] += masks
        self.facts["sync_instructions"] += sync
        return core

    def _memory_instruction_id(self, key):
        # The helper stores only low 32 bits here (memory_heatmap_analyzer).
        if self.low is None:
            self.low = {}
            for instruction_id in self.instructions:
                low = instruction_id & 0xFFFFFFFF
                self.low[low] = None if low in self.low else instruction_id
        return self.low.get(key & 0xFFFFFFFF)

    def _observe_core(self, name, row, core, sub):
        same_type = str(sub) in self.types.get(str(core), {})
        if name in ("ICacheEvents", "QueueFullEvents") and same_type:
            self.facts[
                "icache_matches" if name == "ICacheEvents" else "queue_full_matches"
            ] += 1
        if name == "VfPMUSummary" and same_type:
            self.remember(name, (core, sub, row["VfId"]))
        if (
            name == "VfPMUValues"
            and self.dictionaries["VfPMUSummary"].get((core, sub, row["VfId"]))
            and self.dictionaries["VfPMUMetrics"].get(row["MetricId"])
        ):
            self.facts["pmu_matches"] += 1
        if (
            name == "DdrStateSamples"
            and row["IntervalEndTick"] > row["IntervalStartTick"]
            and row["DataTotalBytes"]
        ):
            self.facts["ddr_traffic"] += 1
        if name == "ICacheEvents":
            self.facts["icache_misses" if row["HitStatus"] == 0 else "icache_hits"] += 1

    def _observe_linked(self, name, row, key, instr):
        _, _, _, op, masks, _ = instr
        if name == "DispatchTime":
            tick = row["DispatchTimeTick"]
            if key in self.example_ids:
                sample = self.example_ids[key]
                sample["dispatch"] = tick if sample["dispatch"] is None else "ambiguous"
            self.dispatch_ticks[key] = None if key in self.dispatch_ticks else tick
        if name == "PipeDependency" and row["FlowEnd"] and key in self.dispatched:
            self.facts["flow_end_dispatches"] += 1
        if name == "SIMTRegisterRead" and masks:
            if op in ("SIMT_LDG", "SIMT_STG"):
                self.facts["gm_addresses"] += 1
            if op in ("SIMT_LDS", "SIMT_STS"):
                self.facts["shared_addresses"] += 1
        if name == "SIMDSamplingStats" and self.dictionaries[
            "SIMDStallReasonTypes"
        ].get(row["StallReasonId"]):
            self.facts["stall_matches"] += 1


def _negative_instruction_key(row):
    keys = ("ExecInstrId", "CoreTypeId", "InstrTypeId")
    return any((_number(row.get(field)) or 0) < 0 for field in keys)


def _scan_status(name, declared, rows, valid, issues):
    if rows != valid:
        issues.append(f"{name}: {rows - valid} invalid rows")
    if declared and (declared.get("error") or declared.get("row_count") != rows):
        issues.append(f"{name}: manifest differs from CSV or declares an export error")
    return "available" if valid else "unknown" if rows else "empty"


def _scan(leaf, db, name, declared, ev, issues):
    fields = _FIELDS[name].split()
    rows = valid = linked = selected_links = 0
    counts = Counter()
    try:
        for row in _rows(leaf, db, name, fields, issues):
            rows += 1
            if name == _INSTR and _negative_instruction_key(row):
                continue
            if not _valid(row, fields):
                continue
            valid += 1
            core, match = ev.observe(name, row)
            if core is not None:
                counts[str(core)] += 1
                ev.cores.add(core)
            linked += match
            if ev.core is None or core == ev.core:
                selected_links += match
    except _ERRORS as exc:
        issues.append(f"{name}: {exc}")
        return {"status": "unknown", "rows_read": rows}
    if name == "DispatchTime":
        ev.finish_dispatch()
    selected = valid if ev.core is None else counts[str(ev.core)]
    item = {
        "status": _scan_status(name, declared, rows, valid, issues),
        "rows": rows,
        "valid_rows": valid,
        "selected_rows": selected,
    }
    if counts:
        item["by_core"] = dict(counts)
    if "ExecInstrId" in fields:
        item.update(linked_rows=linked, selected_links=selected_links)
    return item


# feature, additional helper category, inputs, check on selected rows, outputs.
# Derived evidence does not imply that raw inputs have survived an export.
_RULES = {
    "vf": ("vf-report-json", "instr", "", "vf_calls", "VfIPC VfSimtIPC"),
    "vf_pmu": (
        "simd-perf",
        "pmu",
        "VfPMUMetrics VfPMUSummary VfPMUValues",
        "pmu_matches",
        "VfPMUDeltasViewPerVf VfPMUViewPerSubcore",
    ),
    "simd_stalls": (
        "simd-sampling",
        "simd",
        "SIMDStallReasonTypes SIMDSamplingStats",
        "stall_matches",
        "",
    ),
    "simt_masks": (
        "base",
        "instr",
        "",
        "simt_masks",
        "ExecutionMasks SIMTExecutionMasks",
    ),
    "simt_gm": ("base", "simt", "SIMTRegisterRead", "gm_addresses", "SIMTGMPatterns"),
    "simt_shared": (
        "base",
        "simt",
        "SIMTRegisterRead",
        "shared_addresses",
        "SIMTSharedPatterns",
    ),
    "queue": (
        "smart-pipes",
        "ccu",
        "DispatchTime",
        "dispatch_matches",
        "ExecQueueUtilization IssueQueueUtilization",
    ),
    "queue_full": ("base", "ccu", "QueueFullEvents", "queue_full_matches", ""),
    "sync": ("base", "instr", "", "sync_instructions", "PipeDependency"),
    "sync_dispatch": ("smart-pipes", "ccu", "DispatchTime", "sync_dispatches", ""),
    "icache": (
        "bubble",
        "icache",
        "ICacheEvents",
        "icache_matches",
        "TraceBubbles TraceBubbleSummary",
    ),
    "memory": (
        "memory-utilization",
        "mem",
        "MemoryRWAccesses",
        "linked",
        "MemoryHeatmapCells",
    ),
    "ub_traffic": ("roofline", "ub", "UbRwStatistics", "linked", "RooflinePoints"),
    "ub_conflicts": ("base", "ub", "UbBankConflictsCross", "linked", ""),
    "ub_scatter": ("base", "ub", "SgUbRwAcesses", "linked", ""),
    "ddr": ("sol", "ddr", "DdrStateSamples", "ddr_traffic", "SpeedOfLightData"),
    "source": (
        "base",
        "instr",
        "",
        "ELF/DWARF",
        "SourceLineMetrics DebugInfo SourceFiles",
    ),
    "assembly": ("base", "instr", "", "ELF", "SourceInstructions AsmMetrics"),
}


def _unavailable_status(states, absent, fields, category, collection):
    if "missing" in states.values():
        status = "missing"
    elif "unknown" in states.values():
        return "unknown"
    else:
        status = "empty"
    if collection is None or "all" in collection or category in collection:
        return status
    if all(key in absent for key in fields.split() or [_INSTR]):
        return "not_collected"
    return status


def _has_events(tables, ev, meta, name, needs, check):
    instructions = tables[_INSTR]
    target = tables[needs[-1]]
    ok = bool(instructions["selected_rows"] and target["selected_rows"])
    if check:
        ok &= bool(
            target.get("selected_links") if check == "linked" else ev.facts[check]
        )
    if name == "ddr":
        ok &= (_number(meta.get("ddr_state_sample_count")) or 0) > 0
    if len(needs) > 1 and target.get("by_core") and ev.core is None:
        ok &= bool(instructions["by_core"].keys() & target["by_core"].keys())
    return ok


def _analyses(tables, ev, meta, capture, is_db):
    analyses = {}
    collection = capture.get("collection")
    for name, (feature, category, fields, check, outputs) in _RULES.items():
        needs = [_INSTR, *fields.split()]
        states = {key: tables.get(key, {}).get("status", "missing") for key in needs}
        absent = [key for key, value in states.items() if value != "available"]
        item = {"feature": feature, "category": category, "requires": needs}
        if check:
            item["check"] = check
        if absent:
            status = _unavailable_status(states, absent, fields, category, collection)
            item["unavailable"] = absent
        else:
            ok = _has_events(tables, ev, meta, name, needs, check)
            replay = (
                is_db
                and capture.get("model") != "pv"
                and ev.replay_keys
                and meta.get("helper_version")
                and meta.get("contract_version") in ("7", "8")
            )
            status = "recomputable" if ok and replay else "events" if ok else "unknown"
        item["status"] = status
        found = [
            key for key in outputs.split() if tables.get(key, {}).get("selected_rows")
        ]
        if found:
            item["outputs"] = found
        analyses[name] = item
    return analyses


def _kernel_info(leaf, db, issues):
    meta = {}
    repeated = set()
    fields = ["KernelInfoAttr", "KernelInfoVal"]
    try:
        for row in _rows(leaf, db, "KernelInfo", fields, issues):
            attr, val = row.get("KernelInfoAttr"), row.get("KernelInfoVal")
            if attr not in _META or val in (None, "") or isinstance(val, bytes):
                continue
            if attr in meta:
                repeated.add(attr)
            meta[attr] = str(val)[:256]
    except _ERRORS as exc:
        issues.append(f"KernelInfo: {exc}")
    if repeated:
        issues.append(f"KernelInfo: repeated attributes {sorted(repeated)}")
        for attr in repeated:
            meta.pop(attr)
    return meta, repeated


def _scan_tables(leaf, db, names, ev, issues):
    manifest = _manifest(leaf, issues) if db is None else {}
    tables = {}
    for name in _FIELDS:
        declared = manifest.get(name, {})
        if name in names:
            tables[name] = _scan(leaf, db, name, declared, ev, issues)
            continue
        if declared:
            if declared.get("row_count") == 0 and not declared.get("error"):
                tables[name] = {"status": "declared_empty"}
            else:
                issues.append(f"{name}: missing CSV or failed export")
                tables[name] = {
                    "status": "unknown",
                    "declared_rows": str(declared.get("row_count"))[:32],
                }
    for name, n in ev.duplicates.items():
        issues.append(f"{name}: {n} duplicate keys excluded from joins")
    return tables


def _table_names(leaf, db):
    if db is None:
        return {s[:-4] for s in leaf.files if s.endswith(".csv")}
    rows = db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND sql NOT LIKE 'CREATE VIRTUAL%'"
    )
    return {r[0] for r in rows}


def _launch(key, leaf, db, leaves, core, issues, limit):
    names = _table_names(leaf, db)
    if not names.intersection({_INSTR, "KernelInfo"}):
        return None
    meta, repeated = {}, set()
    if "KernelInfo" in names:
        meta, repeated = _kernel_info(leaf, db, issues)
    if _INSTR not in names and not (
        "helper_version" in meta and "contract_version" in meta
    ):
        return None
    capture = _capture(leaf, leaves, issues) if db is not None else {}
    item = {
        "member": key,
        "kind": "sqlite" if db is not None else "csv",
        "kernel_info": meta,
        "capture": capture,
    }
    if repeated.intersection({"name", "launch_id", "chip_id", "device_id"}):
        return dict(item, status="ambiguous")
    ev = _Evidence(core, limit)
    tables = _scan_tables(leaf, db, names, ev, issues)
    if not meta and tables.get(_INSTR, {}).get("status") != "available":
        return None
    item.update(
        tables=tables,
        cores=sorted(ev.cores),
        instructions_by_core_type=dict(ev.types),
        core_types={
            k: v for k, v in ev.dictionaries["CoreTypes"].items() if v is not None
        },
        instruction_examples=ev.examples,
        facts=dict(ev.facts),
        missing=sorted(_FIELDS.keys() - tables.keys()),
        analyses=_analyses(tables, ev, meta, capture, db is not None),
    )
    status = "available" if tables.get(_INSTR, {}).get("selected_rows") else "partial"
    if core is not None and core not in ev.cores:
        status = "missing"
    item["status"] = status if not issues or status == "missing" else "partial"
    return item


def _iter_launches(ar, member, core, limit, issues):
    leaves = {leaf.path: leaf for leaf in ar.leaves}
    for key, leaf, name in _options(ar):
        if member is not None and key != member:
            continue
        local = []
        try:
            with (
                open_db(leaf, name, steps=100_000_000) if name else nullcontext() as db
            ):
                yield _launch(key, leaf, db, leaves, core, local, limit)
        except _ERRORS as exc:
            local.append(str(exc))
        issues.extend(f"{key}: {error}" for error in local)


def query(path, *, member=None, core=None, limit=20):
    """Inspect each matching DB or sibling CSV group as an independent launch."""
    issues, launches = [], []
    result = {
        "view": "sim-coverage",
        "path": str(path),
        "member": member,
        "core": core,
        "status": "missing",
        "issues": issues,
        "launches": launches,
    }
    count = 0
    states = set()
    unmatched = []
    with Archive(path) as ar:
        issues.extend(ar.issues)
        for item in _iter_launches(ar, member, core, limit, issues):
            if not item:
                continue
            count += 1
            status = item["status"]
            states.add(status)
            deprioritize = core is not None and status in {"missing", "ambiguous"}
            group = unmatched if deprioritize else launches
            if len(group) < limit:
                group.append(item)
    launches.extend(unmatched[: limit - len(launches)])
    result.update(launch_count=count, omitted=count - len(launches))
    if "available" in states or "partial" in states:
        result["status"] = (
            "available" if states == {"available"} and not issues else "partial"
        )
    elif "ambiguous" in states:
        result["status"] = "ambiguous"
    else:
        issues.append("No matching NPUSim launch or observed core")
    result["scope"] = (
        "仿真诊断。rows/valid_rows 为整表，selected_rows 与 facts 按核筛选，无归属的行不分摊。"
        "recomputable 仅表示已有输入可尝试在匹配版本的库副本上分析，events 仅证实事件。"
        "examples 的 start/end/dispatch 以 tick 计。linked_rows 按指令 ID 关联，MemoryRWAccesses 取唯一低 32 位。"
        "outputs 为相关派生表，不能反推原始事件。空表或缺表不等于未采或零开销。"
        "源码还需匹配 ELF、DWARF 和源码。"
    )
    return result


def _compact_table(entry, core):
    summary = dict(entry)
    summary.pop("by_core", None)
    if entry.get("valid_rows") == entry.get("rows"):
        summary.pop("rows", None)
    if core is None:
        summary.pop("selected_rows", None)
        summary.pop("selected_links", None)
    return summary


def compact(result):
    launches = []
    for item in result["launches"]:
        if "tables" not in item:
            launches.append(item)
            continue
        tables = {
            name: _compact_table(entry, result["core"])
            for name, entry in item["tables"].items()
        }
        analyses = {
            name: {
                k: v
                for k, v in entry.items()
                if k in ("status", "outputs", "unavailable")
            }
            for name, entry in item["analyses"].items()
        }
        launch = dict(item, tables=tables, analyses=analyses)
        if len(item["instruction_examples"]) < item["tables"].get(_INSTR, {}).get(
            "selected_rows", 0
        ):
            launch.pop("instruction_examples")
        launches.append(launch)
    return dict(result, launches=launches)


def table(result):
    lines = [
        f"sim-coverage {result['status']} launches={result['launch_count']} omitted={result['omitted']}"
    ]
    for item in result["launches"]:
        meta = item["kernel_info"]
        lines.append(
            f"{_text(item['member'])} launch={_text(meta.get('launch_id'))} "
            f"{_text(meta.get('name'))} cores={item.get('cores', [])} {item['status']}"
        )
        counts = []
        for key in (
            _INSTR,
            "DispatchTime",
            "SIMTRegisterRead",
            "ICacheEvents",
            "MemoryRWAccesses",
            "UbRwStatistics",
            "DdrStateSamples",
        ):
            entry = item.get("tables", {}).get(key, {})
            if "valid_rows" in entry:
                rows = entry.get("selected_rows", entry["valid_rows"])
                counts.append(f"{key}={rows}")
        if counts:
            lines.append("  rows  " + " ".join(counts))
        groups = defaultdict(list)
        for name, entry in item.get("analyses", {}).items():
            groups[entry["status"]].append(name)
        for status, names in groups.items():
            lines.append(f"  {status}  {','.join(names)}")
        outputs = [k for k, e in item.get("analyses", {}).items() if e.get("outputs")]
        if outputs:
            lines.append("  related outputs  " + ",".join(outputs))
    lines.extend(_text(s) for s in result["issues"])
    return "\n".join(lines)
