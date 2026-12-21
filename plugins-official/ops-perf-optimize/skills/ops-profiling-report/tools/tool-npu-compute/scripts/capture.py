#!/usr/bin/env python3
# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Capture complementary npu-compute diagnostics or unpack an existing board archive."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).absolute().parent))
from npu_compute_tools import PROVIDER, SECTIONS, capture_sections
import device_context
from report_common import (
    emit_json,
    check_receipt,
    now,
    read_json_with_receipt,
    receipt,
    require,
    run_capture,
)


def file_refs(value):
    if isinstance(value, dict):
        if set(value) == {"path", "sha256"}:
            yield check_receipt(value)
        else:
            for item in value.values():
                yield from file_refs(item)
    elif isinstance(value, list):
        for item in value:
            yield from file_refs(item)


def run(result, options, cwd, log, label=None):
    argv = [result["tool"]["path"], *options]
    action = {"argv": argv, "cwd": str(cwd), "started_at": now()}
    result["actions"].append(action)
    start = time.monotonic()
    rc = run_capture(argv, cwd, os.environ, log)
    log_ref = receipt(log)
    action.update(returncode=rc, elapsed_s=time.monotonic() - start, log=log_ref)
    result["evidence"].append(log_ref)
    require(rc == 0 or (label == "report" and rc == 3), f"{log.name} returned {rc}")
    if rc:
        result["status"] = "partial"
    if label:
        paths = re.findall(
            rf"^npu-compute:\s*{label}=\s*(.+?)\s*$",
            log.read_text(errors="replace"),
            re.MULTILINE,
        )
        require(
            len(paths) == 1 and Path(paths[0]).is_absolute(),
            f"expected one absolute {label} publication",
        )
        return Path(paths[0]).resolve()
    return None


def capture(context, out, result):
    data, bound = read_json_with_receipt(context)
    require(isinstance(data, dict), "capture context must be an object")
    result["evidence"].append(bound)
    runner, case = data["runner"], data["case_id"]
    require(isinstance(case, str) and case.strip(), "capture requires case_id")
    require(
        isinstance(runner, list) and runner and all(isinstance(x, str) for x in runner),
        "runner must be argv",
    )
    cwd = Path(data["cwd"]).resolve(strict=True)
    sections = capture_sections(data)
    identity = data.get("identity", {})
    require(isinstance(identity, dict), "identity must be an object")
    result["evidence"].extend(file_refs(identity))
    available = out / "sections.log"
    run(result, ["--list-sections"], out, available)
    missing = set(sections).difference(available.read_text().split())
    require(not missing, f"sections unavailable: {sorted(missing)}")
    result.update(
        case_id=case,
        identity=identity,
        source="Board",
        sections=sections,
        protocol={
            "profiler": PROVIDER,
            "replay_mode": "kernel",
            "cache_control": "none",
        },
        conditions={
            "device_binding": device_context.probe(
                data["application_device"], os.environ
            )
        },
    )
    archive = out / "capture.npu-rep"
    flags = [arg for section in sections for arg in ("--section", section)]
    command = [
        *flags,
        "--replay-mode",
        "kernel",
        "--cache-control",
        "none",
        "--export",
        str(archive),
        "--",
        *runner,
    ]
    published = run(result, command, cwd, out / "capture.log", "report")
    require(published == archive and archive.is_file(), "unexpected published archive")
    return archive


def unpack(archive, out, result, original_path=None):
    result["archive"] = receipt(archive)
    result["evidence"].append(result["archive"])
    if original_path:
        original, bound = read_json_with_receipt(original_path)
        require(
            isinstance(original, dict)
            and original.get("kind") == "npu_compute_capture"
            and original.get("source") == "Board"
            and original.get("provider") == PROVIDER
            and original.get("status") in ("ok", "partial")
            and original["archive"]["sha256"] == result["archive"]["sha256"],
            "capture receipt differs from archive",
        )
        result["evidence"].append(bound)
        result["evidence"].extend(
            check_receipt(r) for r in original["evidence"] if r != original["archive"]
        )
        result.update(
            source="Board",
            status=original["status"],
            case_id=original["case_id"],
            sections=[s for s in original["sections"] if s in SECTIONS],
            conditions={
                "device_binding": original["conditions"].get("device_binding", {})
            },
            identity=original["identity"],
        )
    destination = out / "raw"
    destination.mkdir()
    options = ["--import", result["archive"]["path"], "--export", str(destination)]
    collection = run(result, options, out, out / "import.log", "unpacked")
    check_receipt(result["archive"])
    require(
        collection.parent == destination and collection.is_dir(),
        "unexpected unpacked directory",
    )
    result["collection_root"] = str(collection)
    marker = collection / "collection-status.json"
    if marker.is_file():
        status, bound = read_json_with_receipt(marker)
        result["evidence"].append(bound)
        if status.get("complete") is not True:
            result["status"] = "partial"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    take = commands.add_parser("capture")
    take.add_argument("--context", type=Path, required=True)
    load = commands.add_parser("import")
    load.add_argument("--archive", type=Path, required=True)
    load.add_argument("--capture-receipt", type=Path)
    for action in (take, load):
        action.add_argument("--out", type=Path, required=True)
        action.add_argument("--tool", default=PROVIDER)
    args = parser.parse_args(argv)
    out = args.out.resolve()
    result = {
        "schema_version": 1,
        "kind": "npu_compute_" + args.action,
        "provider": PROVIDER,
        "status": "ok",
        "source": "Unknown",
        "actions": [],
        "evidence": [],
    }
    try:
        out.mkdir(parents=True, exist_ok=False)
    except OSError as error:
        emit_json({"status": "failed", "reason": str(error)})
        return 2
    try:
        executable = shutil.which(args.tool)
        require(executable, f"executable unavailable: {args.tool}")
        result["tool"] = receipt(executable)
        if args.action == "capture":
            unpack(capture(args.context, out, result), out, result)
        else:
            unpack(args.archive, out, result, args.capture_receipt)
    except (
        KeyError,
        TypeError,
        OSError,
        ValueError,
        subprocess.TimeoutExpired,
    ) as error:
        result.update(status="failed", reason=str(error))
    result["tool_elapsed_seconds"] = sum(
        a.get("elapsed_s", 0) for a in result["actions"]
    )
    path = out / "capture-receipt.json"
    path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf-8",
    )
    emit_json(
        {k: result[k] for k in ("status", "collection_root", "reason") if k in result}
        | {"receipt": str(path)},
        ensure_ascii=False,
    )
    return 0 if result["status"] == "ok" else 2


if __name__ == "__main__":
    sys.exit(main())
