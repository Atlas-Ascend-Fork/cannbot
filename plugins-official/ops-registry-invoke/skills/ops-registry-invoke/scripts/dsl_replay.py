#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Replay frozen branch runners on a merged DSL entry and bind logs to their inputs."""

import argparse
import csv
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from dsl_common import digest, emit, load
from dsl_common import hashes as file_hashes
from dsl_subgraph import branch_keys, read_plan


def inputs(root, module, keys):
    files = [
        module,
        root / "design/BranchCatalog.md",
        root / "design/WhiteboxPlan.md",
        root / "spec/spec.yaml",
    ]
    files.extend(module.parent.rglob("*.py"))
    for key in keys:
        folder = root / "branches" / key / "whitebox"
        files.extend(folder / name for name in ("run.py", "cases.csv", "golden.py"))
        files.extend(folder.rglob("*.py"))
    return file_hashes(root, sorted(set(files)))


def case_ids(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        values = [row["case_id"] for row in csv.DictReader(stream)]
    if (
        not values
        or any(not v or v != v.strip() or len(v.splitlines()) != 1 for v in values)
        or len(set(values)) != len(values)
    ):
        raise ValueError(f"{path}: expected unique, nonempty case_id values")
    return values


def run_branch(root, module, key, out):
    runner = root / "branches" / key / "whitebox/run.py"
    start = time.monotonic()
    command = [sys.executable, "-B", str(runner), "--module", str(module)]
    with (out / (key + ".log")).open("wb") as log:
        result = subprocess.run(
            command,
            cwd=root,
            stdout=log,
            stderr=subprocess.STDOUT,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
    return {
        "exit_code": result.returncode,
        "seconds": round(time.monotonic() - start, 3),
    }


def schedule(root, module, ids, out, jobs):
    # Keep the device pool small and start the longest lists first.
    order = sorted(ids, key=lambda k: len(ids[k]), reverse=True)
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        pending = {}
        for key in order:
            pending[key] = pool.submit(run_branch, root, module, key, out)
        return {key: future.result() for key, future in pending.items()}


def verify_log(log, module, ids):
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    for key, expected in (
        ("MODULE_PATH", str(module.resolve())),
        ("MODULE_SHA256", digest(module)),
    ):
        if [line for line in lines if line.split(maxsplit=1)[:1] == [key]] != [
            f"{key} {expected}"
        ]:
            raise ValueError(f"{log}: missing, duplicate or wrong {key}")
    if any(
        re.match(
            r"^(?:CASE_(?:FAIL|SKIP)\b|(?:RESULT|VERDICT)\s*[:=]\s*(?:FAIL|SKIP)\b)",
            line.strip(),
            re.IGNORECASE,
        )
        for line in lines
    ):
        raise ValueError(f"{log}: explicit failure or skip")
    prefix = "CASE_PASS "
    prefix_len = len(prefix)
    passed = [line[prefix_len:] for line in lines if line.startswith(prefix)]
    if Counter(passed) != Counter(ids):
        raise ValueError(f"{log}: CASE_PASS IDs differ from cases.csv")
    return {"sha256": digest(log), "cases": len(ids)}


def replay(root, module, jobs, check=False):
    root = root.resolve()
    module = module.resolve()
    if not module.is_relative_to(root / "op/op_dsl") or module.suffix != ".py":
        raise ValueError("expected a merged Python module under op/op_dsl")
    out = root / "op/build/merged-whitebox"
    record = out / "replay.json"
    keys = branch_keys((root / "design/BranchCatalog.md").read_text(encoding="utf-8"))
    hashes = inputs(root, module, keys)
    ids = {}
    for key in keys:
        ids[key] = case_ids(root / "branches" / key / "whitebox/cases.csv")
    plan = (root / "design/WhiteboxPlan.md").read_text(encoding="utf-8")
    counts = Counter(value for rows in ids.values() for value in rows)
    if any(n > 1 for n in counts.values()):
        raise ValueError("case_id must be unique across branches")
    if ids != read_plan(plan, keys):
        raise ValueError("case IDs or order differ from the frozen WhiteboxPlan")
    if check:
        saved = load(record)
        runs = saved["runs"]
        if hashes != saved["inputs"] or set(keys) != set(runs):
            raise ValueError("branch list or replay inputs changed")
    else:
        out.mkdir(parents=True, exist_ok=True)
        record.unlink(missing_ok=True)
        started = time.monotonic()
        runs = schedule(root, module, ids, out, jobs)
        duration = round(time.monotonic() - started, 3)
        if hashes != inputs(root, module, keys):
            raise ValueError("inputs changed during replay")
    for key in keys:
        log = out / (key + ".log")
        if runs[key]["exit_code"] != 0:
            raise ValueError(f"{key}: runner failed, see {log}")
        result = verify_log(log, module, ids[key])
        if check and result != runs[key]["result"]:
            raise ValueError(f"{log}: evidence changed")
        runs[key]["result"] = result
        emit(f"{key}: {len(ids[key])} cases, {runs[key]['seconds']} s")
    if not check:
        record.write_text(
            json.dumps(
                {"inputs": hashes, "jobs": jobs, "seconds": duration, "runs": runs},
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--module", type=Path, required=True)
    parser.add_argument("--jobs", type=int, choices=(1, 2), default=1)
    parser.add_argument(
        "--check",
        action="store_true",
        help="validate saved evidence without invoking runners",
    )
    args = parser.parse_args()
    try:
        replay(args.work_dir, args.module, args.jobs, args.check)
    except (KeyError, TypeError, ValueError, OSError, csv.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
