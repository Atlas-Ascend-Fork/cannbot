# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Join npu-compute counters and PM samples by original PC within a single launch."""

import csv
import heapq
import io
import json
import re
from collections import Counter

import prof_source_counter as source
from prof_archive import open_db
from prof_fields import launch_key

STALLS = (
    "ibuf_empty",
    "nop_cycles",
    "scoreboard_not_ready",
    "register_bank_conflict",
    "resource_conflict",
    "warp_level_sync",
    "divergence_stack_spill",
    "others",
)
SCHEMAS = {"pc_sampling": "pc_offset", "pcsampling": "address"}


def _number(value, *, hexadecimal=False):
    if isinstance(value, str):
        text = value.strip()
        if len(text) > 20:
            return None
        if hexadecimal or text.lower().startswith("0x"):
            if re.fullmatch(r"(?:0[xX])?[\da-fA-F]+", text):
                value = int(text, 16)
        elif text.isdecimal():
            value = int(text)
    if not isinstance(value, int) or isinstance(value, bool):
        return None
    return value if 0 <= value < 2**64 else None


def _symbol_frames(frames):
    locations = []
    functions = []
    for frame in frames:
        if not isinstance(frame, dict):
            continue
        function = frame.get("FunctionName")
        if isinstance(function, str) and function:
            functions.append(function)
        filename = frame.get("FileName")
        line = frame.get("Line")
        if not isinstance(line, int) or isinstance(line, bool) or line <= 0:
            continue
        if isinstance(filename, str) and filename:
            locations.append({"file": filename, "line": line})
    return locations, functions


def _symbols(raw):
    records = json.loads(raw)
    if not isinstance(records, list):
        raise TypeError("expected a list of symbolizer records")
    for record in records:
        if not isinstance(record, dict):
            continue
        pc = _number(record.get("Address"))
        frames = record.get("Symbol")
        if pc is None or not isinstance(frames, list):
            continue
        locations, functions = _symbol_frames(frames)
        module = record.get("ModuleName")
        data = {
            "module": module if isinstance(module, str) else None,
            "source": locations,
        }
        if functions:
            data["functions"] = functions
        yield pc, data


def _disassembly(raw):
    # llvm-objdump -S marks a run of instructions with a file:line header.
    # Never carry that location through a new function, section or line 0.
    location = function = None
    for i, line in enumerate(raw.decode("utf-8").splitlines(), 1):
        label = re.fullmatch(r"[0-9a-fA-F]+ <(.+)>:", line)
        if (
            label
            or line.startswith("Disassembly of section")
            or "file format elf" in line
        ):
            location = None
            function = label[1] if label else None
            continue
        if line.endswith("():") or line.startswith("??:"):
            location = None
            continue
        marker = re.fullmatch(
            r"(\S[^:]*):([0-9]{1,10})(?: \(discriminator \d+\))?", line
        )
        if marker and ("/" in marker[1] or "." in marker[1]):
            number = int(marker[2])
            location = {"file": marker[1], "line": number} if number > 0 else None
            continue
        match = re.match(r"^\s*([0-9a-fA-F]{1,16}):\s+(.+)$", line)
        if match:
            item = {"line": i, "instruction": match[2].strip()}
            if function:
                item["function"] = function
            if location:
                item["source"] = location
            yield int(match[1], 16), item


def _annotations(leaf, filename, parse, pcs, issues):
    if filename not in leaf.files:
        issues.append(f"missing {filename}")
        return {}
    mapped = {}
    try:
        for pc, value in parse(leaf.read(filename)):
            # A PC alone cannot distinguish multiple modules or disassemblies.
            if pc in pcs:
                mapped[pc] = None if pc in mapped else value
    except (ValueError, TypeError, OSError, RecursionError) as e:
        issues.append(f"{filename}: {e}")
    ambiguous = sum(value is None for value in mapped.values())
    if ambiguous:
        issues.append(f"{filename}: {ambiguous} ambiguous addresses")
    return mapped


def _records(table, address, columns, rows, *, counter=None):
    """Validate addresses and launch scope before joining either producer."""
    fields = STALLS if counter is None else source.FIELDS
    missing = [k for k in (address, *fields) if k not in columns]
    info = {
        "table": table,
        "address_column": address,
        "missing_columns": missing,
    }
    if counter is None:
        info.update(unit="sample counts", section="PmSampling")
    else:
        info.update(counter, section="SourceCounter")
    if address in missing or not set(fields).intersection(columns):
        return dict(info, status="missing_columns", columns=columns), {}
    if any(columns.count(k) > 1 for k in (address, *fields)):
        return dict(info, status="ambiguous_columns", columns=columns), {}
    metrics = {key: i for i, key in enumerate(columns) if key in fields}
    scope = [
        (i, "module_name" if key == "module" else key)
        for i, col in enumerate(columns)
        if (key := launch_key(col))
    ]
    if len({key for _, key in scope}) != len(scope):
        return dict(
            info, status="ambiguous_columns", columns=[columns[i] for i, _ in scope]
        ), {}
    return _read_rows(info, columns, rows, scope, metrics, counter)


def _row_values(values, failures, counter):
    if counter is not None:
        return source.counter_values(values, failures, counter["units"])
    valid = {k: n for k, v in values.items() if (n := _number(v)) is not None}
    if len(valid) != len(values):
        failures["incomplete_counts"] += 1
    return valid


def _read_rows(info, columns, rows, scope, metrics, counter):
    address = info["address_column"]
    index = columns.index(address)
    failures = Counter()
    records = {}
    seen = set()
    row_count = 0
    for row in rows:
        row_count += 1
        if len(row) != len(columns):
            failures["invalid_shape"] += 1
            continue
        if scope:
            group = {key: str(row[i]).strip() for i, key in scope}
            first = info.setdefault("identity", group)
            if first != group:
                return dict(
                    info,
                    status="ambiguous",
                    reason=f"multiple launch identities in {info['table']}",
                    conflicting_records=[first, group],
                ), {}
        pc = _number(row[index], hexadecimal=address == "pc_offset")
        if pc is None:
            failures["invalid_pc"] += 1
            continue
        values = {key: row[i] for key, i in metrics.items()}
        valid = _row_values(values, failures, counter)
        # Even a row with no valid values makes its PC ambiguous in this table.
        if pc in seen:
            failures["duplicate_pc"] += 1
            records.pop(pc, None)
            continue
        seen.add(pc)
        if valid:
            records[pc] = valid
    info.update(rows=row_count, failures=dict(failures))
    if not records:
        info["status"] = "empty" if not row_count else "no_valid_rows"
    elif info["missing_columns"] or failures or info.get("unit_issues"):
        info["status"] = "partial"
    else:
        info["status"] = "available"
    return info, records


def _maps(leaf, pcs, issues, module):
    if not pcs or issues:
        return {}, {}
    candidates = re.compile(
        r"pc_?sampling(?:_\d+)?\.csv|summary(?:_\d+)?\.db", re.IGNORECASE
    )
    if sum(bool(candidates.fullmatch(name)) for name in leaf.files) > 1:
        issues.append(
            "multiple PC files in leaf, cannot attribute shared symbolizer.json or objdump.txt"
        )
        return {}, {}
    symbols = _annotations(leaf, "symbolizer.json", _symbols, pcs, issues)
    if module:
        for item in symbols.values():
            if item and item["module"] and item["module"].strip() != module:
                issues.append(
                    f"symbolizer.json module {item['module']!r} conflicts with {module!r}, "
                    "skipping shared annotations"
                )
                return {}, {}
    assembly = _annotations(leaf, "objdump.txt", _disassembly, pcs, issues)
    return symbols, assembly


def _wait_stats(counts, totals, symbols, assembly):
    dist = Counter()
    for row in counts.values():
        dist.update(row)

    def coverage(keys):
        return {"pcs": len(keys), "counts": sum(totals[pc] for pc in keys)}

    sym = {pc for pc in counts if symbols.get(pc)}
    positive = {pc for pc in sym if symbols[pc]["source"]}
    matched = {pc for pc in counts if assembly.get(pc)}
    return {
        "pcs": len(totals),
        "nonzero_pcs": sum(v > 0 for v in totals.values()),
        "counts": sum(totals.values()),
        "distribution": dict(dist),
        "coverage": {
            "symbols": coverage(sym),
            "positive_line": coverage(positive),
            "missing_positive_line": coverage(counts.keys() - positive),
            "disassembly": coverage(matched),
        },
    }


def _summary_header(info, metadata, pcs):
    result = dict(info, sampling_status=info.get("status", "missing_table"))
    if metadata:
        result["source_counter"] = metadata
        if not info:
            result.update(
                table=metadata["table"],
                section="SourceCounter",
                status=metadata["status"],
            )
        elif pcs and (
            metadata["status"] != "available" or info["status"] != "available"
        ):
            result["status"] = "partial"
    return result


def _instruction_coverage(pcs, counts, counters, symbols, assembly, issues):
    disassembled = positive = differences = 0
    for pc in pcs:
        instruction = assembly.get(pc)
        if instruction:
            disassembled += 1
        location = (instruction or {}).get("source")
        frames = (symbols.get(pc) or {}).get("source")
        if location or frames:
            positive += 1
        if location and frames and location not in frames:
            differences += 1
    if differences:
        issues.append(
            f"objdump.txt and symbolizer.json locations differ at {differences} PCs"
        )
    return {
        "source_counter": len(counters),
        "sampling": len(counts),
        "both": len(counts.keys() & counters.keys()),
        "disassembly": disassembled,
        "positive_line": positive,
    }


def _instructions(preview, entry, counters, assembly):
    instructions = []
    for pc in preview:
        item = entry(pc)
        item["source_counter"] = counters.get(pc)
        location = (assembly.get(pc) or {}).get("source")
        if item.get("source"):
            item["source_origin"] = "symbolizer.json"
            if location and location not in item["source"]:
                item["disassembly"]["source"] = location
        elif location:
            item.update(source=[location], source_origin="objdump.txt")
        instructions.append(item)
    return instructions


def _summarize(leaf, sampling, counter, limit, address, conflict=None):
    info, counts = sampling or ({}, {})
    metadata, counters = counter or ({}, {})
    pcs = counts.keys() | counters.keys()
    result = _summary_header(info, metadata, pcs)
    issues = [conflict] if conflict else []
    identity = {**metadata.get("identity", {}), **info.get("identity", {})}
    symbols, assembly = _maps(leaf, pcs, issues, identity.get("module_name"))
    totals = {pc: sum(v.values()) for pc, v in counts.items()}

    def entry(pc):
        item = {"pc": hex(pc), "counts": totals.get(pc), "distribution": counts.get(pc)}
        if symbols.get(pc):
            item.update(symbols[pc])
        if assembly.get(pc):
            item["disassembly"] = {
                key: v for key, v in assembly[pc].items() if key != "source"
            }
        return item

    selected = pcs if address is None else pcs.intersection([address])
    if address is not None:
        result["selection"] = {"address": hex(address), "matches": len(selected)}
    if counts:
        result.update(_wait_stats(counts, totals, symbols, assembly))
        hot = heapq.nsmallest(
            limit, selected.intersection(counts), key=lambda pc: (-totals[pc], pc)
        )
        result["hotspots"] = [entry(pc) for pc in hot]
    coverage = _instruction_coverage(pcs, counts, counters, symbols, assembly, issues)
    if pcs:
        result["annotation_issues"] = issues
    preview = heapq.nsmallest(
        limit, selected, key=lambda pc: source.instruction_key(pc, counters, counts)
    )
    result.update(
        instruction_count=len(pcs),
        instruction_order="GM/UB metrics, active_threads, PC samples, other counters. PC ascending within each group",
        semantics={
            "counts": (
                "Recorded wait samples only. Active issue samples unavailable. "
                "Zero means a measured zero and null means no valid sampling row."
            ),
            "join": "Original ELF address within this launch. Separate replays may contribute different metrics.",
        },
        instruction_coverage=coverage,
        instructions=_instructions(preview, entry, counters, assembly),
    )
    return result


def _table(db, table, has_units):
    counter = None
    if table.lower() == "sourcecounter":
        counter = source.metadata(db, has_units)
    address = SCHEMAS.get(table.lower(), "address")
    fields = STALLS if counter is None else source.FIELDS
    columns = [
        c[1].lower()
        for c in db.execute(f'PRAGMA table_info("{table}")')
        if c[1].lower() in (*fields, address) or launch_key(c[1])
    ]
    projection = ", ".join('"' + col.replace('"', '""') + '"' for col in columns)
    rows = db.execute(f'SELECT {projection} FROM "{table}"') if columns else ()
    return _records(table, address, columns, rows, counter=counter)


def _read_tables(leaf, db_name):
    with open_db(leaf, db_name) as db:
        names = db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = {name.lower(): name for (name,) in names}
        samples = [
            _table(db, table, False) for key, table in tables.items() if key in SCHEMAS
        ]
        counter = None
        if "sourcecounter" in tables:
            counter = _table(db, tables["sourcecounter"], "fieldunitmap" in tables)
    return samples, counter


def _read_csv(leaf, db_name, limit, address):
    with io.TextIOWrapper(
        leaf.open(db_name), encoding="utf-8-sig", newline=""
    ) as stream:
        rows = csv.reader(stream, strict=True)
        columns = [f.strip().lower() for f in next(rows, ())]
        if "pc_offset" in columns and "address" in columns:
            return {"status": "ambiguous_columns", "columns": columns}
        column = "pc_offset" if "pc_offset" in columns else "address"
        sampling = _records(db_name, column, columns, rows)
    return _summarize(leaf, sampling, None, limit, address)


def _read(leaf, db_name, limit, address):
    if db_name.lower().endswith(".csv") and not leaf.is_sqlite(db_name):
        return _read_csv(leaf, db_name, limit, address)
    samples, counter = _read_tables(leaf, db_name)
    if not samples and not counter:
        return {
            "status": "missing_table",
            "expected": ["PcSampling", "pc_sampling", "SourceCounter"],
        }
    if samples and counter:
        a = samples[0][0].get("identity", {})
        b = counter[0].get("identity", {})
        conflict = any(a[k] != b[k] for k in a.keys() & b.keys()) or any(
            item[0]["status"].startswith("ambiguous") for item in [*samples, counter]
        )
    else:
        conflict = False
    if len(samples) > 1 or conflict:
        reason = (
            "conflicting launch identities"
            if conflict
            else "multiple PC sampling tables"
        )
        groups = [(sample, None) for sample in samples]
        if counter:
            groups.append((None, counter))
        return {
            "status": "ambiguous" if conflict else "multiple_tables",
            "reason": reason,
            "tables": [
                _summarize(leaf, s, c, limit, address, reason) for s, c in groups
            ],
        }
    return _summarize(leaf, samples[0] if samples else None, counter, limit, address)


def read_pc(leaf, db_name, *, limit=20, address=None):
    """Filter the displayed PCs while keeping launch-wide counts and coverage."""
    return dict(_read(leaf, db_name, limit, address), provider="npu-compute")
