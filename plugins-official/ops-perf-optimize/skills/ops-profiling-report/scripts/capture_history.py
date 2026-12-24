# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Project-local, bounded hints. Never consume history as performance evidence."""

import argparse
import fcntl
import hashlib
import json
import os
import re
import stat
import time
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

from report_common import emit_json

MAX_BYTES = 256 * 1024
GROUP = (
    "tool",
    "operation",
    "soc",
    "version",
    "fingerprint",
    "config",
    "model",
    "cores",
    "features",
    "workload",
    "size",
)
LABELS = (*GROUP, "status", "failure")
COSTS = ("seconds", "capture_seconds", "parse_seconds", "output_bytes")
SUCCESS = {"valid", "ok", "diagnostic_valid", "success"}


def cache():
    root = os.getenv("CANNBOT_PROJECT_ROOT")
    if root:
        return Path(root).resolve() / ".cannbot" / "profiling-history.jsonl"
    for parent in [Path.cwd(), *Path.cwd().parents]:
        if parent == Path.home():
            break
        if (parent / ".cannbot").is_dir():
            return parent / ".cannbot" / "profiling-history.jsonl"
    return None


def _fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:16]


def capability_fingerprint(info):
    # Include the actual help: launcher/version/flag names can all match while
    # the accepted feature list differs across environments.
    return _fingerprint(
        (
            info.get("tool", {}).get("sha256"),
            sorted(info.get("flags", [])),
            info.get("python_cannsim_version"),
            info.get("help"),
        )
    )


def _label(key, value):
    if key in {"cores", "features"} and isinstance(value, (list, tuple)):
        value = ",".join(str(item) for item in value)
    if key in {"cores", "size"} and type(value) is int:
        value = str(value)
    cap = 512 if key == "features" else 128
    if (
        isinstance(value, str)
        and len(value) <= cap
        and re.fullmatch(r"[a-zA-Z0-9_.,+-]*", value)
    ):
        return value
    return None


def _sanitize(data):
    # Never copy raw commands, environment, input paths or exception text.
    if not isinstance(data, dict):
        return {}
    row = {}
    for key in LABELS:
        value = _label(key, data.get(key))
        if value is not None:
            row[key] = value
    for key in (*COSTS, "at"):
        n = data.get(key)
        if type(n) in (float, int) and 0 <= n <= 2**63 - 1:
            row[key] = round(n, 6)
    if (
        not all(row.get(k) for k in ("tool", "operation", "status"))
        or "seconds" not in row
    ):
        return {}
    return row


def _open(path, flags):
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError("history must be a regular file")
    return fd


def _tail(stream):
    size = stream.seek(0, os.SEEK_END)
    offset = max(0, size - MAX_BYTES)
    stream.seek(offset)
    if offset:
        stream.readline(MAX_BYTES)
    return stream.read(MAX_BYTES).splitlines()[-256:]


def _read(match):
    try:
        path = cache()
        if not path:
            return [], "no_project"
        if path.parent.is_symlink():
            return [], "busy_or_unavailable"
        with open(path, "rb", opener=_open) as stream:
            fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
            lines = _tail(stream)
    except FileNotFoundError:
        return [], "no_history"
    except (OSError, RuntimeError):
        return [], "busy_or_unavailable"
    rows = []
    for line in lines:
        try:
            row = _sanitize(json.loads(line))
        except (ValueError, RecursionError):
            continue
        if row and all(
            k in row and row[k] == _label(k, v)
            for k, v in match.items()
            if v is not None
        ):
            rows.append(row)
    return rows, None if rows else "no_matching_samples"


def recent(**match):
    return _read(match)[0]


def _append_history(stream, line):
    size = stream.seek(0, os.SEEK_END)
    available = MAX_BYTES - len(line) - 1
    if size > available:
        keep = b"\n".join(_tail(stream)[-128:])
        if len(keep) > available:
            keep = keep[-available:].partition(b"\n")[2]
        stream.seek(0)
        stream.truncate()
        if keep:
            stream.write(keep + b"\n")
    elif size:
        stream.seek(-1, os.SEEK_END)
        if stream.read(1) != b"\n":
            stream.write(b"\n")
    stream.write(line)


def remember(tool, operation, seconds, status, **details):
    """Best effort, never wait behind a writer or persist paths and raw logs."""
    try:
        path = cache()
        if not path or path.parent.is_symlink():
            return
        row = _sanitize(
            dict(
                details,
                tool=tool,
                operation=operation,
                seconds=seconds,
                status=status,
                at=int(time.time()),
            )
        )
        if not row:
            return
        line = json.dumps(row).encode() + b"\n"
        if len(line) >= MAX_BYTES:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a+b", opener=_open) as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            _append_history(stream, line)
    except (OSError, RuntimeError, ValueError, TypeError):
        pass


def remember_attempt(plan, attempt):
    """Save observed wall costs for new bound captures, not recovery."""
    protocol = attempt.get("protocol") or {}
    tool = protocol.get("profiler")
    if tool == "msprof op":
        tool = "msopprof"
    if tool not in {"msprof", "msopprof"}:
        return
    operation = (
        protocol.get("aic_metrics") or protocol.get("set") or "invocation_timing"
    )
    context = plan.get("report_context")
    info = context.get("capabilities") if isinstance(context, dict) else None
    version_data = info.get("version") if isinstance(info, dict) else None
    version = (
        re.search(r"(?mi)^msopprof\s+(\d[\w.+-]*)", str(version_data.get("text", "")))
        if isinstance(version_data, dict)
        else None
    )
    remember(
        tool,
        operation,
        attempt["tool_elapsed_seconds"],
        attempt["status"],
        soc=plan.get("target_soc"),
        version=version.group(1) if version else None,
        fingerprint=plan["tool"]["sha256"][:16],
        config=_fingerprint(protocol),
        capture_seconds=attempt["capture_seconds"],
        parse_seconds=attempt["parse_seconds"],
        failure=("tool_exit" if attempt["returncode"] else "parse")
        if attempt["status"] != "valid"
        else None,
    )


def remember_compute(result):
    actions = result["actions"]
    if not actions:
        return
    output_bytes = None
    if result["kind"] == "npu_compute_capture" and result.get("archive"):
        try:
            output_bytes = Path(result["archive"]["path"]).stat().st_size
        except OSError:
            pass
    elapsed = {
        Path(a["log"]["path"]).name: a["elapsed_s"] for a in actions if "log" in a
    }
    failed_action = (
        {1: "prepare", 2: "capture", 3: "import"}.get(len(actions), "unknown")
        if result["kind"] == "npu_compute_capture"
        else "import"
    )
    prefix_size = len("npu_compute_")
    remember(
        "npu-compute",
        result["kind"][prefix_size:],
        result["tool_elapsed_seconds"],
        result["status"],
        features=result.get("sections"),
        fingerprint=result["tool"]["sha256"][:16],
        failure=failed_action if result["status"] == "failed" else None,
        output_bytes=output_bytes,
        capture_seconds=elapsed.get("capture.log"),
        parse_seconds=elapsed.get("import.log"),
    )


def history(args):
    if args.limit <= 0:
        raise ValueError("--limit must be positive")
    rows, reason = _read({key: getattr(args, key) for key in LABELS})
    groups = defaultdict(list)
    for row in reversed(rows):
        groups[tuple((key, row[key]) for key in GROUP if key in row)].append(row)
    results = []
    for fields, sample in groups.items():
        success = [r for r in sample if r["status"] in SUCCESS and not r.get("failure")]
        costs = {}
        for key in COSTS:
            values = [r[key] for r in success if key in r]
            if values:
                costs[key] = {
                    "n": len(values),
                    "min": min(values),
                    "median": median(values),
                    "max": max(values),
                }
        results.append(
            {
                **dict(fields),
                "samples": len(sample),
                "succeeded": len(success),
                "statuses": dict(Counter(r["status"] for r in sample)),
                "failures": dict(
                    Counter(r["failure"] for r in sample if r.get("failure"))
                ),
                "success_costs": costs,
            }
        )
    return {
        "samples": len(rows),
        "group_count": len(groups),
        "groups": results[: args.limit],
        "reason": reason,
        "performance_eligible": False,
    }


def _filters(parser):
    for field in LABELS:
        parser.add_argument("--" + field)


def add_parser(subparsers):
    parser = subparsers.add_parser(
        "history",
        help="Read recent project-local costs; durations only include successful runs",
    )
    _filters(parser)
    parser.add_argument(
        "--limit", type=int, default=12, help="Maximum recent groups to return"
    )
    parser.set_defaults(handler=history)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    _filters(parser)
    parser.add_argument("--seconds", type=float)
    parser.add_argument("--capture-seconds", type=float)
    parser.add_argument("--parse-seconds", type=float)
    parser.add_argument("--output-bytes", type=int)
    options = vars(parser.parse_args())
    if options["seconds"] is not None:
        if not all(options[k] for k in ("tool", "operation", "status")):
            parser.error("recording requires --tool, --operation and --status")
        remember(**options)
    else:
        emit_json(recent(**{k: options[k] for k in LABELS})[-12:], indent=2)


if __name__ == "__main__":
    main()
