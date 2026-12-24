# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------


"""Read the source, instruction and stall tables of one msopprof visualization."""

import heapq
import io
import json
import math
import re
from collections import Counter, defaultdict
from itertools import islice

from prof_archive import MAX_BYTES
from prof_msop_blocks import iter_blocks
from prof_pc import STALLS

VERSIONS = {3: 0x5A, 4: 0, 15: 0x5A}
ALL = "Stall Sampling(All Samples)"
WAIT = "Stall Sampling(Not Issue)"
FIELDS = {
    "Instructions Executed": "executions",
    "Process Bytes": "process_bytes",
    "GPR Count": "gpr_count",
    "GPR Status": "gpr_status",
    "Pipe": "pipe",
}


def _float(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("non-finite value")
    return number


def _blocks(stream, info, limit):
    """Decode each supported singleton independently. Never join repeated groups."""
    decoded, inventory = {}, Counter()
    for header, chunks in iter_blocks(stream):
        tag = header["type"]
        inventory[tag] += 1
        if tag not in VERSIONS:
            continue
        if inventory[tag] <= limit:
            info["blocks"].append(header)
        if inventory[tag] > 1:
            decoded.pop(tag, None)
            if inventory[tag] == 2:
                info["annotation_issues"].append(f"multiple blocks of type {tag}")
            continue
        if header["version"] != VERSIONS[tag]:
            info["annotation_issues"].append(
                f"block {tag}: unsupported version {header['version']}"
            )
            continue
        try:
            if header["bytes"] > MAX_BYTES:
                raise ValueError(f"exceeds {MAX_BYTES} bytes")
            value = json.loads(
                b"".join(chunks), parse_constant=_float, parse_float=_float
            )
            if not isinstance(value, dict):
                raise TypeError("expected a JSON object")
            decoded[tag] = value
        except (ValueError, TypeError, RecursionError) as exc:
            info["annotation_issues"].append(f"block {tag}: {exc}")
    info["block_counts"] = {str(k): v for k, v in inventory.items()}
    if inventory[4] == 0:
        info["status"] = "missing_block"
    elif inventory[4] > 1:
        info["status"] = "multiple_blocks"
    elif 4 not in decoded:
        info["status"] = "unavailable"
    return decoded


def _address(value):
    if type(value) is int and 0 <= value < 2**64:
        return value
    if isinstance(value, str) and re.fullmatch(r"(?:0[xX])?[0-9a-fA-F]{1,16}", value):
        return int(value, 16)
    return None


def _valid_base_file(leaf, path):
    if leaf.directory is None or path != leaf.directory / "dump/pc_start_addr.txt":
        return False
    return not path.parent.is_symlink() and not path.is_symlink() and path.is_file()


def _base(leaf, path, pcs, issues):
    if path is None:
        return None
    try:
        if not _valid_base_file(leaf, path):
            raise ValueError("expected same-report dump/pc_start_addr.txt")
        with path.open("rb") as stream:
            raw = stream.read(65)
        base = _address(raw.decode("ascii").strip())
        invalid_base = len(raw) > 64 or base is None
        if invalid_base or (pcs and base > min(pcs)):
            raise ValueError("invalid or inconsistent code base")
        return base
    except (ValueError, OSError) as exc:
        issues.append(f"dump/pc_start_addr.txt: {exc}")
        return None


def _count(value):
    return type(value) is int and value >= 0


def _peak(value):
    """Check presence and order previews without summing core groups."""
    if isinstance(value, list):
        return max((v for v in value if _count(v)), default=None)
    return value if _count(value) else None


def _dict(value):
    return value if isinstance(value, dict) else {}


def _details(value):
    return {k.lower(): v for k, v in _dict(value).items()}


def _stall_distribution(states, stalls, failures):
    """Not Issue duplicates eight All counters."""
    dist = {}
    for key in STALLS:
        if key in stalls and key in states and stalls[key] != states[key]:
            failures["conflicting_stall_counters"] += 1
            continue
        value = stalls.get(key, states.get(key))
        if _count(value):
            dist[key] = value
    return dist


def _measurements(row, sampling, failures):
    """Keep producer arrays and sentinels."""
    out = {key: row[name] for name, key in FIELDS.items() if name in row}
    all_samples, waits = _dict(row.get(ALL)), _dict(row.get(WAIT))
    states = _details(all_samples.get("Details"))
    stalls = _details(waits.get("Details"))
    dist = _stall_distribution(states, stalls, failures)
    active = states.get("active")
    if not sampling or len(dist) != len(STALLS) or not _count(active):
        if ALL in row or WAIT in row:
            out["raw_sampling"] = {k: row[k] for k in (ALL, WAIT) if k in row}
        if sampling:
            failures["incomplete_samples"] += 1
    if not sampling:
        dist = {}
    active = active if sampling and _count(active) else None
    count = sum(dist.values()) if dist else None
    out.update(
        counts=count,
        active=active,
        all_counts=count + active
        if len(dist) == len(STALLS) and active is not None
        else None,
        distribution=dist or None,
    )
    if sampling:
        if "Percent" in waits:
            out["wait_fraction"] = waits["Percent"]
        if "Percent" in all_samples:
            out["all_fraction"] = all_samples["Percent"]
    return out


def _span(pair):
    if isinstance(pair, list) and len(pair) == 2:
        start, end = map(_address, pair)
        if start is not None and end is not None and start <= end:
            return start, end
    return None


def _range_events(ranges, index, failures):
    for pair in ranges:
        span = _span(pair)
        if span is None:
            failures["invalid_range"] += 1
            continue
        start, end = span
        yield start, index, 1
        yield end + 1, index, -1


def _line_map(data, pcs, failures, limit):
    """Match inclusive address ranges. No source paths are opened."""
    lines, mapped, events = [], {}, []
    files = data.get("Files", [])
    if not isinstance(files, list):
        failures["invalid_files"] += 1
        return lines, mapped
    for item in files:
        name, rows = _dict(item).get("Source"), _dict(item).get("Lines")
        if not isinstance(name, str) or not name or not isinstance(rows, list):
            failures["invalid_file"] += 1
            continue
        for row in rows:
            line = _dict(row).get("Line")
            ranges = _dict(row).get("Address Range")
            if not _count(line) or not line or not isinstance(ranges, list):
                failures["invalid_line"] += 1
                continue
            lines.append((name, line, row))
            events.extend(_range_events(ranges, len(lines) - 1, failures))
    # A range may span many PCs, and inline frames can overlap. Avoid a
    # Cartesian expansion of ranges with instructions before applying limit.
    events.sort(reverse=True)
    active = Counter()
    hits = ()
    for raw in sorted(pcs):
        changed = False
        while events and events[-1][0] <= raw:
            _, i, delta = events.pop()
            active[i] += delta
            if not active[i]:
                del active[i]
            changed = True
        if changed:
            hits = tuple(islice(active, limit))
        if hits:
            mapped[raw] = hits
    return lines, mapped


def _source_lines(info, lines, ids, sampling, limit, targets=()):
    def misses(pair):
        span = _span(pair)
        return not span or not any(span[0] <= pc <= span[1] for pc in targets)

    info["source_line_count"] = len(lines)
    info["source_lines"] = []
    for i in ids[:limit]:
        name, line, row = lines[i]
        ranges = row["Address Range"]
        preview = ranges[:limit]
        if targets and len(ranges) > limit:
            preview = heapq.nsmallest(limit, ranges, key=misses)
        info["source_lines"].append(
            dict(
                file=name,
                line=line,
                raw_address_ranges=preview,
                range_count=len(ranges),
                **_measurements(row, sampling, Counter()),
            )
        )


def _sources(row, indices, lines):
    locations = [{"file": lines[i][0], "line": lines[i][1]} for i in indices]
    inner = row.get("AscendC Inner Code")
    if isinstance(inner, str) and (
        match := re.fullmatch(r"(.+):([1-9][0-9]{0,9})", inner)
    ):
        loc = {"file": match[1], "line": int(match[2])}
        if loc not in locations:
            locations.append(loc)
    return locations


def _sampling(rows, declared, summary):
    if not any(ALL in row or WAIT in row for row in rows):
        return "missing"
    # Source-only reports can emit all-zero placeholders. Require a
    # declaration, a valid block 15 table, or a nonzero known counter.
    totals = _details(summary)
    if {ALL, WAIT} & _dict(declared).keys() or all(
        _count(totals.get(k)) for k in STALLS
    ):
        return "available"
    for row in rows:
        for key in (WAIT, ALL):
            values = _details(_dict(row.get(key)).get("Details"))
            if any(
                _count(values.get(k)) and values[k] > 0 for k in (*STALLS, "active")
            ):
                return "available"
    return "not_declared"


def _summary(info, entries, failures):
    dist = Counter()
    for entry in entries:
        dist.update(entry["distribution"] or {})
    issued = [row["active"] for row in entries if row["active"] is not None]
    total = sum(dist.values()) if dist else None
    active = sum(issued) if issued else None
    all_counts = None
    if info["sampling_status"] == "available":
        if any(
            failures[key]
            for key in ("invalid_pc", "duplicate_pc", "incomplete_samples")
        ):
            info["sampling_status"] = "partial"
        else:
            all_counts = total + active
    info.update(
        counts=total,
        active=active,
        all_counts=all_counts,
        distribution=dict(dist) or None,
        pcs=len(entries),
        nonzero_pcs=sum(bool(e["counts"]) for e in entries) if dist else None,
    )
    table = info.get("top_stall_reason_table")
    if table is not None and _details(table) != dict(dist):
        failures["block15_mismatch"] += 1

    def coverage(predicate):
        hits = [e for e in entries if predicate(e)]
        return {
            "pcs": len(hits),
            "counts": sum(e["counts"] or 0 for e in hits) if dist else None,
        }

    info["coverage"] = {
        "positive_line": coverage(lambda e: e["source"]),
        "missing_positive_line": coverage(lambda e: not e["source"]),
        "disassembly": coverage(lambda e: "disassembly" in e),
        "complete_samples": coverage(lambda e: e["all_counts"] is not None),
        "process_bytes": coverage(lambda e: _peak(e.get("process_bytes")) is not None),
        "executions": coverage(lambda e: _peak(e.get("executions")) is not None),
        "gpr_count": coverage(lambda e: _peak(e.get("gpr_count")) is not None),
    }


def _preview(entry):
    def score(key):
        value = _peak(entry.get(key))
        return -value if value is not None else 1

    return (
        score("process_bytes"),
        score("gpr_count"),
        score("counts"),
        int(entry["pc"], 16),
    )


def read_pc(leaf, filename, *, limit=20, address=None, base_file=None):
    """Only a caller-supplied same-report code base can normalize block 4 addresses."""
    issues, failures = [], Counter()
    info = {
        "provider": "msopprof",
        "table": filename,
        "blocks": [],
        "annotation_issues": issues,
    }
    with leaf.open(filename) as stream:
        if not stream.seekable():
            stream = io.BytesIO(leaf.read(filename))
        chunks = _blocks(stream, info, limit)
    table = chunks.get(15, {}).get("top_stall_reason_table")
    if isinstance(table, dict):
        info["top_stall_reason_table"] = table
    elif 15 in chunks:
        issues.append("block 15: missing top_stall_reason_table")
    source = chunks.get(3, {})
    if 4 not in chunks:
        # A line table is still useful on its own. Do not apportion its
        # aggregate counters to absent or ambiguous instruction addresses.
        if source and address is None:
            lines, _ = _line_map(source, (), failures, limit)
            info["source_cores"] = source.get("Cores")
            declared = _dict(source.get("Files Dtype")).get("Lines")
            sampling = _sampling([row for _, _, row in lines], declared, table)
            info["source_sampling_status"] = sampling
            _source_lines(
                info, lines, range(len(lines)), sampling == "available", limit
            )
            info["failures"] = dict(failures)
        return info
    data = chunks[4]
    rows = data.get("Instructions")
    if not isinstance(rows, list):
        return dict(info, status="missing_columns", expected=["Instructions"])
    info["instruction_count"] = len(rows)
    if not rows:
        return dict(
            info, status="empty", sampling_status="empty", instructions=[], hotspots=[]
        )
    grouped, base = _group_instructions(leaf, data, base_file, info, failures)
    return _instruction_report(info, source, grouped, base, failures, address, limit)


def _group_instructions(leaf, data, base_file, info, failures):
    rows = data["Instructions"]
    grouped = defaultdict(list)
    for row in rows:
        pc = _address(_dict(row).get("Address"))
        if pc is None:
            failures["invalid_pc"] += 1
        else:
            grouped[pc].append(row)
    base = _base(leaf, base_file, grouped, info["annotation_issues"])
    declared = _dict(data.get("Instructions Dtype")).get("Instructions")
    table = info.get("top_stall_reason_table")
    sampling = _sampling([_dict(row) for row in rows], declared, table)
    info.update(
        pc_kind="relative" if base is not None else "absolute",
        code_base=hex(base) if base is not None else None,
        code_base_file=str(base_file) if base is not None else None,
        cores=data.get("Cores"),
        declared_fields=declared,
        sampling_status=sampling,
        unit="sample counts",
        semantics={
            "counts": "Sum of available Not Issue counters in block 4, excluding Active",
            "active": "Successful issue samples. all_counts includes Active across mapped instructions",
            "executions": "Instructions Executed by core group, derived from basic blocks on device",
            "process_bytes": "Logical GM bytes on device. -1 and NA indicate unavailable values",
            "fractions": "Reported Percent fractions over mapped Not Issue and All Samples respectively",
            "preview": "Instructions ordered by process_bytes, gpr_count, then waits (maximum for arrays)",
        },
    )
    return grouped, base


def _hotspots(selected, limit):
    sampled = (e for e in selected if e["counts"])
    hottest = heapq.nsmallest(
        limit, sampled, key=lambda e: (-e["counts"], int(e["pc"], 16))
    )
    result = []
    for entry in hottest:
        result.append(
            {k: v for k, v in entry.items() if k not in ("gpr_status", "raw_sampling")}
        )
    return result


def _instruction_report(info, source, grouped, base, failures, address, limit):
    issues = info["annotation_issues"]
    sampling = info["sampling_status"] == "available"
    if source.get("Cores") is not None and source["Cores"] != info["cores"]:
        issues.append("block 3: different Cores from block 4")
        source = {}
    lines, mapped = _line_map(source, grouped, failures, limit)
    entries, selected = [], []
    for raw, group in grouped.items():
        pc = raw - (base or 0)
        if len(group) > 1:
            failures["duplicate_pc"] += 1
            continue
        row = group[0]
        entry = _measurements(row, sampling, failures)
        entry.update(
            pc=hex(pc),
            raw_pc=row["Address"],
            source=_sources(row, mapped.get(raw, ()), lines),
        )
        if isinstance(row.get("Source"), str) and row["Source"].strip():
            entry["disassembly"] = {"instruction": row["Source"]}
        entries.append(entry)
        if address is None or address in (pc, raw):
            selected.append(entry)
    if address is not None:
        info["selection"] = {"address": hex(address), "matches": len(selected)}
    if not entries:
        return dict(
            info,
            status="no_valid_rows",
            failures=dict(failures),
            instructions=[],
            hotspots=[],
        )
    _summary(info, entries, failures)
    info["instructions"] = heapq.nsmallest(limit, selected, key=_preview)
    info["hotspots"] = _hotspots(selected, limit)
    targets, line_ids = (), range(len(lines))
    if address is not None:
        targets = tuple(_address(e["raw_pc"]) for e in selected)
        line_ids = sorted({i for raw in targets for i in mapped.get(raw, ())})
    _source_lines(info, lines, line_ids, sampling, limit, targets)
    info["failures"] = dict(failures)
    status = "partial" if failures or issues else "available"
    return dict(info, status=status)
