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

"""Batch-analyze msopprof traces under a trace root."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from _log import DATA_LOGGER, setup_logging


def find_trace(case_dir):
    direct = case_dir / "trace.json"
    if direct.is_file():
        return direct
    matches = sorted(case_dir.glob("OPPROF_*/simulator/trace.json"))
    return matches[-1] if matches else None


def _analyze_one(script, case, case_dir, out_root):
    """分析单个 case，返回 (summary 条目, status, announce)。"""
    trace = find_trace(case_dir)
    if not trace:
        return (
            {"case": case, "status": "unavailable", "reason": "trace.json missing"},
            "unavailable",
            False,
        )
    md = out_root / f"{case}.md"
    js = out_root / f"{case}.json"
    cmd = [
        sys.executable,
        str(script),
        "--trace",
        str(trace),
        "--out-md",
        str(md),
        "--out-json",
        str(js),
    ]
    proc = subprocess.run(cmd, text=True, capture_output=True)
    status = (
        "complete"
        if proc.returncode == 0 and md.is_file() and js.is_file()
        else "unavailable"
    )
    reason = (
        None
        if status == "complete"
        else ((proc.stdout or "") + (proc.stderr or ""))[-500:]
    )
    entry = {
        "case": case,
        "status": status,
        "trace": str(trace),
        "md": str(md),
        "json": str(js),
        "reason": reason,
    }
    return entry, status, True


def main():
    setup_logging()
    ap = argparse.ArgumentParser()
    ap.add_argument("--trace-root", required=True)
    ap.add_argument("--out-root", required=True)
    ap.add_argument("--case-ids", default=None)
    ap.add_argument("--strict", action="store_true")
    args = ap.parse_args()

    trace_root = Path(args.trace_root).resolve()
    out_root = Path(args.out_root).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    wanted = (
        set(x.strip() for x in args.case_ids.split(",") if x.strip())
        if args.case_ids
        else None
    )
    script = Path(__file__).with_name("analyze_trace.py")
    summary = []
    failures = 0
    for case_dir in sorted(trace_root.iterdir()):
        if not case_dir.is_dir():
            continue
        if wanted and case_dir.name not in wanted:
            continue
        entry, status, announce = _analyze_one(
            script, case_dir.name, case_dir, out_root
        )
        if status != "complete":
            failures += 1
        summary.append(entry)
        if announce:
            DATA_LOGGER.info("[%s] %s", case_dir.name, status)
    (out_root / "trace-analysis-summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False)
    )
    DATA_LOGGER.info("cases=%s failures=%s", len(summary), failures)
    return 1 if args.strict and failures else 0


if __name__ == "__main__":
    sys.exit(main())
