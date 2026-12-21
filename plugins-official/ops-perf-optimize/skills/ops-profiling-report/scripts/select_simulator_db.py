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

"""Inspect settled simulator records and copy selected DBs for writable analysis."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3

from report_common import receipt, require


def inspect_db(path):
    path = Path(path)
    require(path.is_file() and not path.is_symlink(), f"expected a regular DB: {path}")
    for suffix in ("-wal", "-journal"):
        sidecar = path.with_name(path.name + suffix)
        require(
            not sidecar.exists() or not sidecar.stat().st_size,
            f"finish writing/checkpointing {path} before analysis",
        )
    with closing(
        sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    ) as conn:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        count = None
        cores = []
        if "ExecutedInstructions" in tables:
            count = conn.execute(
                "SELECT COUNT(*) FROM ExecutedInstructions"
            ).fetchone()[0]
            columns = {
                r[1] for r in conn.execute("PRAGMA table_info(ExecutedInstructions)")
            }
            if "ExecInstrCoreId" in columns:
                rows = conn.execute(
                    "SELECT DISTINCT ExecInstrCoreId FROM ExecutedInstructions ORDER BY 1"
                )
                cores = [row[0] for row in rows]
        info = None
        if "KernelInfo" in tables:
            info = conn.execute("SELECT * FROM KernelInfo").fetchall()
    return dict(
        file=path.name, executed_instructions=count, kernel_info=info, cores=cores
    )


def inventory(record):
    root = Path(record)
    require(root.is_dir(), f"missing record directory: {root}")
    require(
        not any(p.is_dir() for p in root.glob("chip[0-9]*")),
        "expected a single-chip record",
    )
    return {p.name: inspect_db(p) for p in sorted(root.glob("*.db"))}


def copy_selection(record, names, output, entries=None):
    """BiProf writes its input DB. Never pass a hard link or a symlink to it."""
    entries = inventory(record) if entries is None else entries
    require(names and len(names) == len(set(names)), "select unique DB basenames")
    for name in names:
        require(
            name in entries and Path(name).name == name, f"Unknown DB basename: {name}"
        )
        require(
            (entries[name]["executed_instructions"] or 0) > 0,
            f"{name}: no ExecutedInstructions",
        )
    root, dest = Path(record).resolve(), Path(output).resolve()
    require(
        not dest.is_relative_to(root), "copy selected DBs outside the original record"
    )
    dest.mkdir(parents=True, exist_ok=False)
    refs = []
    for name in names:
        src = root / name
        ref = receipt(src)
        shutil.copyfile(src, dest / name)
        require(
            receipt(dest / name)["sha256"] == ref["sha256"],
            f"DB changed during copy: {name}",
        )
        refs.append(ref)
    return refs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record", type=Path, required=True)
    parser.add_argument(
        "--select",
        action="append",
        default=[],
        help="Exact DB basename; repeat for a known target sequence",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="New directory containing independent writable copies of selected DBs",
    )
    args = parser.parse_args()
    if bool(args.select) != bool(args.output):
        parser.error("--select and --output must be supplied together")
    try:
        entries = inventory(args.record)
        require(entries, "No .db records found in the specified directory")
        print(json.dumps(list(entries.values()), ensure_ascii=False, indent=2))
        if not args.select:
            return
        copy_selection(args.record, args.select, args.output, entries)
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.error(str(error))
    print(f"Selected records: {args.output.resolve()}")


if __name__ == "__main__":
    main()
