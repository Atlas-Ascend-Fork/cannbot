# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------


"""Read-only, bounded observation of native and managed profiling runs."""

import hashlib
import json
import math
import os
import re
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import capture_history

LOG_MARKERS = {
    "PASS": r"(?m)^PASS\r?$",
    "export": r"Start export data|Start analyze kernel|Start exporting",
    "finish": r"Op profiling finish\.|Process profiling data complete\.",
    "published": r"npu-compute:\s*(?:report|unpacked)=",
}
# Receipts may contain commands, complete environments or source paths.
# Expose only the local, relevant scalar fields. Do not follow references.
RECEIPTS = {
    "command.json",
    "target-process.json",
    "parse-status.json",
    "attempt.json",
    "capture-receipt.json",
    "record-receipt.json",
    "report-receipt.json",
    "profile-report.json",
    "kernel-inventory.json",
    "selected-record.json",
    "selected-records.json",
}
SUMMARY_FIELDS = (
    "kind",
    "provider",
    "status",
    "returncode",
    "capture_seconds",
    "parse_seconds",
    "tool_elapsed_seconds",
    "reviewed",
    "inventory_reviewed",
    "performance_eligible",
)


def _waiting_inodes(pid, stream):
    waits = {}
    for line in stream:
        parts = line.split()
        if len(parts) > 6 and parts[1] == "->" and parts[5] == str(pid):
            waits[parts[6]] = {"inode": parts[6]}
    return waits


def _identify_locks(proc, waits):
    for fd in (proc / "fd").iterdir():
        try:
            meta = fd.stat()
            key = (
                f"{os.major(meta.st_dev):02x}:{os.minor(meta.st_dev):02x}:{meta.st_ino}"
            )
            if key not in waits:
                continue
            name = Path(os.readlink(fd)).name
            if re.fullmatch(
                r"(sink_file_mutex_\d+\.cfg|ops-perf-device-\d+\.lock)", name
            ):
                waits[key]["file"] = name
        except OSError:
            continue


def _locks(pid, proc):
    """Distinguish driver and plugin waits when the kernel exposes the inode."""
    try:
        with open("/proc/locks") as stream:
            waits = _waiting_inodes(pid, stream)
        if waits:
            _identify_locks(proc, waits)
    except OSError:
        return None
    return list(waits.values())


def _process(pid, expected_start=None):
    proc = Path("/proc") / str(pid)
    try:
        fields = (proc / "stat").read_text().rsplit(")", 1)[1].split()
        start = int(fields[19])
        if expected_start is not None and expected_start != start:
            return {"pid": pid, "state": "pid_reused"}
        uptime = float(Path("/proc/uptime").read_text().split()[0])
        result = {
            "pid": pid,
            "state": fields[0],
            "start_ticks": start,
            "elapsed_s": round(uptime - start / os.sysconf("SC_CLK_TCK"), 1),
        }
    except FileNotFoundError:
        return {"pid": pid, "state": "not_visible"}
    except (OSError, ValueError, IndexError):
        return {"pid": pid, "state": "unknown"}
    try:
        wchan = (proc / "wchan").read_text().strip()
        if wchan and wchan != "0":
            result["wchan"] = wchan
    except OSError:
        pass
    result["lock_waits"] = _locks(pid, proc)
    return result


def _log(path):
    value = {"path": str(path)}
    try:
        if path.is_symlink() or not path.is_file():
            return dict(value, error="missing_or_not_regular")
        with path.open("rb") as stream:
            offset = max(0, stream.seek(0, 2) - 65536)
            # Include one byte of context so the start of a clipped line
            # cannot satisfy the anchored PASS marker.
            stream.seek(max(0, offset - 1))
            clipped = offset and stream.read(1) != b"\n"
            text = stream.read(65536).decode(errors="replace")
            if clipped:
                text = " " + text
            stat = os.fstat(stream.fileno())
    except OSError as exc:
        return dict(value, error=exc.strerror)
    return dict(
        value,
        bytes=stat.st_size,
        modified_ns=stat.st_mtime_ns,
        markers=[
            key for key, pattern in LOG_MARKERS.items() if re.search(pattern, text)
        ],
        launch_lines=text.count("Start profiling on device "),
        truncated=bool(offset),
    )


def _command_matches(ref, target):
    if not isinstance(ref, dict) or target.is_symlink():
        return False
    if ref.get("path") != str(target.resolve()) or not target.is_file():
        return False
    if target.stat().st_size > 262144:
        return False
    return ref.get("sha256") == hashlib.sha256(target.read_bytes()).hexdigest()


def _summarize_receipt(name, item, result):
    for key in SUMMARY_FIELDS:
        v = item.get(key)
        if isinstance(v, (str, bool, int)) or isinstance(v, float) and math.isfinite(v):
            result[key] = v
    if name == "target-process.json":
        result.update(pid=item["pid"], start_ticks=item["start_ticks"])
        if item.get("host_boot_id"):
            try:
                result["same_boot"] = (
                    item["host_boot_id"]
                    == Path("/proc/sys/kernel/random/boot_id").read_text().strip()
                )
            except OSError:
                result["same_boot"] = None
    if "launch_error" in item:
        result["status"] = "launch_failed"
    elif name == "command.json" and "returncode" not in item:
        result["status"] = "no_exit_record"
    if name == "capture-receipt.json":
        result["action_codes"] = [
            a.get("returncode") for a in item.get("actions", []) if isinstance(a, dict)
        ]
    if name in ("selected-record.json", "selected-records.json"):
        rows = [item["record"]] if "record" in item else item["records"]
        result["selected"] = [
            {
                "csv": row["source"]["path"],
                "line": row["line"],
                "us": row["duration_us"],
            }
            for row in rows[:8]
        ]
        result["selected_count"] = len(rows)


def _receipt(path, rel):
    """These are recorded states, not revalidation of the underlying evidence."""
    result = {"path": str(rel)}
    try:
        with path.open("rb") as stream:
            raw = stream.read(262145)
        if len(raw) > 262144:
            return dict(result, error="receipt_over_256KiB")
        item = json.loads(raw)
        if not isinstance(item, dict):
            return dict(result, error="not_an_object")
        if path.name == "parse-status.json" and not _command_matches(
            item.get("command"), path.with_name("command.json")
        ):
            return dict(result, error="command_changed")
        _summarize_receipt(path.name, item, result)
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return dict(result, error="unreadable_or_incomplete")
    return result


def _queue_children(path, pending, limit):
    """Return whether the scan budget excluded any entries."""
    with os.scandir(path) as entries:
        for entry in entries:
            if len(pending) >= limit:
                return True
            pending.append(Path(entry.path))
    return False


def _count_file(path, counts):
    if path.suffix == ".csv" and path.name.startswith(("OpBasicInfo", "op_summary")):
        counts[
            "OpBasicInfo" if path.name.startswith("OpBasicInfo") else "op_summary"
        ] += 1
    elif path.suffix in (".db", ".npu-rep", ".bin", ".csv"):
        counts[path.suffix[1:]] += 1


def _scan(path, limit):
    if path.is_symlink() or not path.exists():
        return {"error": "missing_or_symlink"}, [], []
    files = 0
    size = 0
    latest = None
    counts = Counter()
    receipts, logs = [], []
    pending = [path]
    limited = False
    while pending and limit:
        p = pending.pop()
        limit -= 1
        try:
            if p.is_symlink():
                limited = True
                continue
            if p.is_dir():
                limited |= _queue_children(p, pending, limit)
                continue
            if not p.is_file():
                limited = True
                continue
            meta = p.stat()
        except OSError:
            limited = True
            continue
        files += 1
        size += meta.st_size
        latest = max(latest or meta.st_mtime_ns, meta.st_mtime_ns)
        if p.name in RECEIPTS:
            receipts.append(p)
        elif p.suffix == ".log" and (p == path or p.parent == path):
            logs.append(p)
        _count_file(p, counts)
    return (
        {
            "files": files,
            "bytes": size,
            "latest_ns": latest,
            "types": dict(counts),
            "limited": limited or bool(pending),
        },
        receipts,
        logs,
    )


def _read_receipts(path, receipts, pid, proc, start):
    rows = []
    for p in sorted(receipts, key=lambda p: (len(p.parts), p))[:16]:
        row = _receipt(p, p.relative_to(path) if p != path else p.name)
        # Directories may include several historical attempts. Only associate
        # a live process with a receipt when its PID and start identity agree.
        if proc and start is not None and row.get("pid") == pid:
            row["matches_process"] = row.get("same_boot") is True and row.get(
                "start_ticks"
            ) == proc.get("start_ticks")
        rows.append(row)
    return rows


def _observe(path, log, pid, start, limit):
    seen, receipts, logs = _scan(path, limit) if path else (None, [], [])
    logs = [Path(log).expanduser()] if log else sorted(logs)
    proc = _process(pid, start) if pid else None
    if proc and start is None:
        start = proc.get("start_ticks")
    status = {
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "process": proc,
        "seen": seen,
        "logs": [_log(p) for p in logs[:8]],
        "recorded": _read_receipts(path, receipts, pid, proc, start),
        "returncode": None,
        "coverage": None,
    }
    if len(logs) > 8 or len(receipts) > 16:
        status.update(logs_found=len(logs), receipts_found=len(receipts))
    if path:
        status["path"] = str(path)
        codes = [
            row["returncode"]
            for row in status["recorded"]
            if "returncode" in row and len(Path(row["path"]).parts) == 1
        ]
        if len(codes) == 1:
            status["returncode"] = codes[0]
    return status, start


def _add_ages(status):
    now = time.time_ns()
    for entry in [status["seen"], *status["logs"]]:
        if entry:
            modified = entry.pop("latest_ns", None) or entry.pop("modified_ns", None)
            if modified:
                entry["age_s"] = round((now - modified) / 1e9, 2)


def snapshot(path=None, log=None, pid=None, wait=0, limit=512):
    """Wait for observable changes only. No process is signalled or launched."""
    invalid_range = not math.isfinite(wait) or wait < 0 or limit <= 0
    if invalid_range or (pid is not None and pid <= 0):
        raise ValueError(
            "expected non-negative finite wait and positive PID and scan limit"
        )
    if path is None and log is None and pid is None:
        path = Path.cwd()
    if path is not None:
        path = Path(path).expanduser().absolute()
    until = time.monotonic() + wait
    first = start = None
    while True:
        status, start = _observe(path, log, pid, start, limit)
        if not wait:
            break
        proc = status["process"]
        current = (
            status["seen"],
            status["logs"],
            status["recorded"],
            proc and proc.get("lock_waits"),
        )
        if proc and proc["state"] in ("pid_reused", "not_visible", "Z", "X"):
            status["wait_end"] = proc["state"]
            break
        if first is None:
            first = current
        elif first != current:
            status["wait_end"] = "changed"
            break
        remaining = until - time.monotonic()
        if remaining <= 0:
            status["wait_end"] = "elapsed"
            break
        time.sleep(min(remaining, 0.5))
    _add_ages(status)
    return status


def add_parser(subparsers):
    status = subparsers.add_parser(
        "status",
        help="Observe native or managed captures without changing them",
        allow_abbrev=False,
    )
    status.add_argument(
        "path", type=Path, nargs="?", help="Capture directory, log or receipt"
    )
    status.add_argument(
        "--log", type=Path, help="Read markers from the last 64 KiB of one log"
    )
    status.add_argument(
        "--pid", type=int, help="Observe this process and lock waits on Linux"
    )
    status.add_argument(
        "--wait", type=float, default=0, help="Wait up to this many seconds for change"
    )
    status.add_argument(
        "--limit", type=int, default=512, help="Directory entries to visit, default 512"
    )
    status.set_defaults(
        handler=lambda a: snapshot(a.path, a.log, a.pid, a.wait, a.limit)
    )
    capture_history.add_parser(subparsers)
