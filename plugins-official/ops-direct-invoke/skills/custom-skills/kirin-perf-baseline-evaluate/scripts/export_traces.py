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

"""Batch-export msopprof traces for every case under a camodel root."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from _log import DATA_LOGGER, LOGGER, setup_logging


def parse_args():
    ap = argparse.ArgumentParser()
    ap.add_argument("--camodel-root", required=True)
    ap.add_argument("--trace-root", required=True)
    ap.add_argument("--soc", default="Kirin9030", choices=["Kirin9030", "KirinX90"])
    ap.add_argument("--cann-root", default=None)
    ap.add_argument("--env-script", default=None)
    ap.add_argument("--msopprof", default=None)
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--case-ids", default=None)
    ap.add_argument("--strict", action="store_true")
    return ap.parse_args()


def reuse_existing(out_dir, case):
    """已有完成的 trace 结果则复用，返回 summary 条目；否则返回 None 重新导出。"""
    existing = out_dir / "trace_result.json"
    if not existing.is_file():
        return None
    try:
        old = json.loads(existing.read_text())
    except (OSError, ValueError) as exc:
        LOGGER.warning(
            "case %s: existing trace_result.json unreadable, re-exporting: %s",
            case,
            exc,
        )
        return None
    if old.get("status") == "complete":
        return {
            "case": case,
            "status": old.get("status"),
            "trace": old.get("trace"),
            "visualize_data": old.get("visualize_data"),
            "reason": old.get("reason"),
        }
    return None


def _run_export(script, sim_log, out_dir, args):
    """调用 export_trace.py 导出 trace，返回解析后的结果 dict。"""
    cmd = [
        sys.executable,
        str(script),
        "--sim-log",
        str(sim_log),
        "--out-dir",
        str(out_dir),
        "--soc",
        args.soc,
        "--timeout",
        str(args.timeout),
    ]
    if args.cann_root:
        cmd += ["--cann-root", args.cann_root]
    if args.env_script:
        cmd += ["--env-script", args.env_script]
    if args.msopprof:
        cmd += ["--msopprof", args.msopprof]
    proc = subprocess.run(cmd, text=True, capture_output=True)
    try:
        return json.loads((out_dir / "trace_result.json").read_text())
    except Exception:
        return {
            "status": "unavailable",
            "reason": (proc.stdout or "") + (proc.stderr or ""),
        }


def _trace_entry(case, result):
    return {
        "case": case,
        "status": result.get("status"),
        "trace": result.get("trace"),
        "visualize_data": result.get("visualize_data"),
        "reason": result.get("reason"),
    }


def process_case(args, script, case_dir, trace_root):
    """导出单个 case 的 trace，返回 (summary 条目, failed)。"""
    case = case_dir.name
    sim_log = case_dir / "sim_log"
    if not sim_log.is_dir():
        return {
            "case": case,
            "status": "unavailable",
            "reason": "sim_log missing",
        }, True
    out_dir = trace_root / case
    reused = reuse_existing(out_dir, case)
    if reused is not None:
        return reused, False
    result = _run_export(script, sim_log, out_dir, args)
    entry = _trace_entry(case, result)
    if result.get("status") != "complete":
        LOGGER.error("[%s] %s: %s", case, result.get("status"), result.get("reason"))
        return entry, True
    DATA_LOGGER.info("[%s] complete: %s", case, result.get("trace"))
    return entry, False


def main():
    setup_logging()
    args = parse_args()

    camodel_root = Path(args.camodel_root).resolve()
    trace_root = Path(args.trace_root).resolve()
    trace_root.mkdir(parents=True, exist_ok=True)
    wanted = (
        set(x.strip() for x in args.case_ids.split(",") if x.strip())
        if args.case_ids
        else None
    )
    script = Path(__file__).with_name("export_trace.py")
    summary = []
    failures = 0
    for case_dir in sorted(camodel_root.iterdir()):
        if not case_dir.is_dir():
            continue
        if wanted and case_dir.name not in wanted:
            continue
        entry, failed = process_case(args, script, case_dir, trace_root)
        summary.append(entry)
        if failed:
            failures += 1
    (trace_root / "trace-summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False)
    )
    DATA_LOGGER.info("cases=%s failures=%s", len(summary), failures)
    return 1 if args.strict and failures else 0


if __name__ == "__main__":
    sys.exit(main())
