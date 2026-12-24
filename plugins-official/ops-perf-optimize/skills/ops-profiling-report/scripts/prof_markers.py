# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Read show_kernel_debug_data CSVs without launching a collector or aligning clocks."""

import csv
import json
import re
import stat
from collections import Counter
from itertools import islice
from pathlib import Path

from prof_stats import summarize
from prof_table import _text

_HEADER = ("打点标识", "Cycle", "Cycle间隔", "PC指针")
_FIRST = "TIME_STAMP_WRAP_FIRST"


def _number(text, *, signed=False):
    if not re.fullmatch(r"-?[0-9]{1,20}" if signed else r"[0-9]{1,20}", text):
        raise ValueError(text)
    value = int(text)
    if abs(value) >= 2**64:
        raise ValueError(text)
    return value


def _record(fields):
    marker, cycle, gap, pc = (value.strip() for value in fields)
    if not (marker.isdecimal() or marker.isidentifier()):
        raise ValueError(marker)
    # AscendC TimeStampId reserves the low range. The exporter may leave
    # internal IDs numeric, e.g. 50 (TIME_STAMP_MTE2_DATACOPY).
    kind = "framework" if marker.startswith("TIME_STAMP_") else "unknown"
    if marker.isdecimal():
        number = _number(marker)
        if number >= 2**32:
            raise ValueError(marker)
        kind = "framework" if number <= 0xFFFF else "user"
    if not re.fullmatch(r"0[xX][0-9a-fA-F]{1,16}", pc):
        _number(pc)
    return {
        "marker": marker,
        "kind": kind,
        "cycle": _number(cycle),
        "gap": _number(gap, signed=True),
        "pc": pc,
    }


class _Scan:
    """Bound each preview independently. Only valid deltas feed statistics."""

    def __init__(self, path, pair, core, limit):
        self.pair = pair
        self.limit = limit
        self.ids = Counter()
        self.cycles = []
        self.counts = Counter(records=0, intervals=0, issues=0)
        self.result = {
            "view": "markers",
            "path": str(path),
            "pair": list(pair) if pair else None,
            "core": core,
            "unit": "Cycle",
            "files": 0,
            "records": [],
            "intervals": [],
            "issues": [],
            "scope": "Each file/core separately, execution split at TIME_STAMP_WRAP_FIRST. "
            "Iteration counts start occurrences. The first CSV gap is relative to zero. "
            "Instrumented Cycle differences do not guarantee pipeline completion.",
        }

    def add(self, key, item):
        self.counts[key] += 1
        if self.counts[key] <= self.limit:
            self.result[key].append(item)

    def issue(self, code, **context):
        self.add("issues", dict(code=code, **context))

    def directory(self, path):
        # A hard link has no canonical name. Check all sources before --core so
        # a different filename cannot turn one dump into a second core or run.
        sources = {}
        for file in sorted(path.rglob("time_stamp_core_*.csv")):
            try:
                meta = file.lstat()
            except OSError as error:
                self.issue("read_error", path=str(file), reason=str(error))
                continue
            if stat.S_ISLNK(meta.st_mode):
                self.issue("symlink_skipped", path=str(file))
            elif stat.S_ISREG(meta.st_mode):
                key = meta.st_dev, meta.st_ino
                sources.setdefault(key, []).append(file)
        for files in sources.values():
            if len(files) == 1:
                self.read(files[0])
            else:
                for file in files:
                    self.issue("duplicate_source", path=str(file), aliases=len(files))

    def read(self, path):
        match = re.fullmatch(r"time_stamp_core_([0-9]{1,10})\.csv", path.name)
        if not match:
            self.issue("unknown_core", path=str(path))
            return
        core = int(match[1])
        if self.result["core"] not in (None, core):
            return
        if path.parent.parent.name == "dump_data" and path.parent.name != match[1]:
            self.issue("conflicting_core", path=str(path), core=core)
            return
        self.result["files"] += 1
        context = {"path": str(path), "core": core}
        run = _Execution(self, context, 1)
        line = 1
        try:
            with path.open("r", encoding="utf-8-sig", newline="") as stream:
                reader = csv.reader(stream, strict=True)
                columns = [v.strip() for v in next(reader, ())]
                if sorted(columns) != sorted(_HEADER):
                    self.issue("invalid_header", **context, line=line, columns=columns)
                    return
                indices = [columns.index(key) for key in _HEADER]
                line = reader.line_num + 1
                for row in reader:
                    run = self._read_row(run, context, row, indices, line)
                    line = reader.line_num + 1
                if run.first is None:
                    self.issue("no_valid_rows", **context)
        except (OSError, UnicodeError, csv.Error) as error:
            self.issue("read_error", **context, line=line, reason=str(error))
        if run.first is not None:
            run.finish()

    def finish(self):
        out = self.result
        if not out["files"] and not self.counts["issues"]:
            self.issue("no_matching_files", path=out["path"], core=out["core"])
        if self.pair:
            out["stats"] = summarize(self.cycles)
        out["marker_counts"] = [
            {"marker": marker, "kind": kind, "count": count}
            for (marker, kind), count in islice(self.ids.items(), self.limit)
        ]
        self.counts["marker_counts"] = len(self.ids)
        out["counts"] = dict(self.counts)
        out["truncated"] = any(n > self.limit for n in self.counts.values())
        out["status"] = "available"
        if not self.counts["records"]:
            out["status"] = "unavailable"
        elif self.counts["issues"]:
            out["status"] = "partial"
        return out

    def _read_row(self, run, context, row, indices, line):
        if not row:
            return run
        try:
            if len(row) != len(_HEADER):
                raise ValueError
            record = _record(row[i] for i in indices)
        except ValueError:
            self.issue("invalid_row", **context, line=line)
            run.interrupt()
            return run
        if record["marker"] == _FIRST and run.first is not None:
            run.finish()
            run = _Execution(self, context, run.number + 1)
        run.accept(record, line)
        return run


class _Execution:
    """Confirm an interval only after seeing the next start or the segment end."""

    def __init__(self, scan, context, number):
        self.scan = scan
        self.number = number
        self.context = dict(context, execution=number)
        self.first = None
        # The exporter initializes last_cycle once per file, not per invocation.
        self.previous = 0 if number == 1 else None
        self.iteration = 0
        self.seen = False
        self.start = self.end = None
        self.ambiguous = False

    def accept(self, record, line):
        scan, cycle, marker = self.scan, record["cycle"], record["marker"]
        if self.previous is not None:
            delta = cycle - self.previous
            if delta < 0 or delta != record["gap"]:
                code = "cycle_regression" if delta < 0 else "gap_mismatch"
                scan.issue(
                    code,
                    **self.context,
                    line=line,
                    previous_cycle=self.previous,
                    **record,
                )
                self.interrupt()
        self.first = self.first or line
        self.previous = cycle
        record.update(self.context, line=line)
        scan.add("records", record)
        scan.ids[marker, record["kind"]] += 1
        if not scan.pair or marker not in scan.pair:
            return
        self.seen = True
        if marker == scan.pair[0]:
            if self.end:
                self.flush()
            self.iteration += 1
            previous, self.start = self.start, record
        elif not self.start:
            scan.issue("missing_start", **record)
            return
        else:
            previous, self.end = self.end, record
        if previous:
            self.ambiguous = True
            scan.issue("ambiguous_pair", **record, previous_line=previous["line"])

    def flush(self):
        start, end = self.start, self.end
        if not start:
            return
        if not end:
            self.scan.issue("missing_end", **start, iteration=self.iteration)
        elif not self.ambiguous:
            cycles = end["cycle"] - start["cycle"]
            self.scan.cycles.append(cycles)
            self.scan.add(
                "intervals",
                dict(
                    self.context,
                    iteration=self.iteration,
                    start_line=start["line"],
                    end_line=end["line"],
                    start_cycle=start["cycle"],
                    end_cycle=end["cycle"],
                    start_pc=start["pc"],
                    end_pc=end["pc"],
                    cycles=cycles,
                ),
            )
        self.start = self.end = None
        self.ambiguous = False

    def interrupt(self):
        self.flush()
        self.previous = None

    def finish(self):
        self.flush()
        if self.scan.pair and not self.seen:
            self.scan.issue("missing_pair", **self.context, line=self.first)


def _valid_pair(pair):
    if not isinstance(pair, (tuple, list)) or len(pair) != 2:
        return False
    if any(not isinstance(value, str) or not value.strip() for value in pair):
        return False
    return pair[0].strip() != pair[1].strip()


def query(path, *, pair=None, core=None, limit=20):
    """Read one original timestamp CSV or recursively select a directory of exports."""
    if pair is not None and not _valid_pair(pair):
        raise ValueError("expected two distinct, nonempty marker IDs")
    if core is not None and (type(core) is not int or core < 0):
        raise ValueError("expected a nonnegative core")
    if type(limit) is not int or limit < 1:
        raise ValueError("expected a positive limit")
    path = Path(path)
    scan = _Scan(path, tuple(x.strip() for x in pair) if pair else None, core, limit)
    if path.is_dir():
        scan.directory(path)
    elif path.is_file():
        scan.read(path.resolve() if path.is_symlink() else path)
    return scan.finish()


def compact(result):
    """Omit raw rows when interval endpoints are shown. Modify and return result."""
    if result.get("pair") and "records" in result:
        del result["records"]
        result["records_omitted"] = True
        result["truncated"] = any(
            n > len(result[key]) for key, n in result["counts"].items() if key in result
        )
    return result


def table(result):
    """Render a plain-text view of a single input or CLI runs."""
    lines = []
    for run in result.get("runs", [result]):
        title = run.get("label", run.get("path"))
        lines.append(f"{run['status']} {_text(title)}")
        if "reason" in run:
            lines.append(_text(run["reason"]))
            continue
        counts = run["counts"]
        lines.append(
            f"{run['files']} files, {counts['records']} records, {counts['issues']} issues"
            + (" (preview truncated)" if run["truncated"] else "")
        )
        if run["marker_counts"]:
            lines.append(
                "IDs "
                + " ".join(
                    f"{r['marker']}({r['kind']})={r['count']}"
                    for r in run["marker_counts"]
                )
            )
        if run["pair"]:
            stats = run["stats"]
            lines.append(
                f"{_text(run['pair'][0])} -> {_text(run['pair'][1])} Cycle n={stats['n']} "
                f"min/median/max={_text(stats['min'])}/{_text(stats['median'])}/{_text(stats['max'])}"
            )
            lines.append(
                "core execution iteration lines Cycle(start/end) delta PC(start/end) path"
            )
            for row in run["intervals"]:
                lines.append(
                    f"{row['core']} {row['execution']} {row['iteration']} "
                    f"{row['start_line']}-{row['end_line']} {row['start_cycle']}/{row['end_cycle']} "
                    f"{row['cycles']} {row['start_pc']}/{row['end_pc']} {_text(row['path'])}"
                )
        else:
            lines.append("core execution line marker kind Cycle PC path")
            for row in run["records"]:
                lines.append(
                    f"{row['core']} {row['execution']} {row['line']} "
                    f"{row['marker']} {row['kind']} {row['cycle']} {row['pc']} {_text(row['path'])}"
                )
        lines.extend("! " + json.dumps(i, ensure_ascii=False) for i in run["issues"])
    return "\n".join(lines)
