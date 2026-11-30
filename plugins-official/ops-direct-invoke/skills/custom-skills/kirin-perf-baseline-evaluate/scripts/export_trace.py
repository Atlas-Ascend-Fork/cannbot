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

"""Export a Kirin camodel sim_log directory to msopprof Chrome Trace."""

import argparse
import json
import logging
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

LOGGER = logging.getLogger(__name__)
# 数据输出专用 logger：trace_result JSON 走 stdout，诊断走 stderr（G.LOG.02）。
DATA_LOGGER = logging.getLogger(__name__ + ".data")
DATA_LOGGER.addHandler(logging.StreamHandler(sys.stdout))
DATA_LOGGER.handlers[0].setFormatter(logging.Formatter("%(message)s"))
DATA_LOGGER.propagate = False
DATA_LOGGER.setLevel(logging.INFO)


def find_msopprof(explicit=None, cann_root=None):
    if explicit:
        return explicit
    found = shutil.which("msopprof")
    if found:
        return found
    cann = (
        cann_root
        or os.environ.get("ASCEND_HOME_PATH")
        or os.environ.get("ASCEND_TOOLKIT_HOME")
    )
    if cann:
        p = Path(cann) / "bin" / "msopprof"
        if p.is_file():
            return str(p)
    return None


def parse_args():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sim-log", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--soc", default="Kirin9030", choices=["Kirin9030", "KirinX90"])
    ap.add_argument("--msopprof", default=None)
    ap.add_argument("--cann-root", default=None)
    ap.add_argument("--env-script", default=None)
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--strict", action="store_true")
    return ap.parse_args()


def run_msopprof(args, msopprof, sim_log, out):
    """执行 msopprof 导出，返回 (status, trace, visualize_data, reason)。"""
    cmd = [
        msopprof,
        "simulator",
        f"--export={sim_log}",
        f"--output={out}",
        f"--soc-version={args.soc}",
    ]
    try:
        env = os.environ.copy()
        if args.cann_root:
            env["ASCEND_HOME_PATH"] = str(Path(args.cann_root).resolve())
        if args.env_script:
            cmd = [
                "bash",
                "-lc",
                "source %s && %s" % (shlex.quote(args.env_script), shlex.join(cmd)),
            ]
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=args.timeout, env=env
        )
        output = (proc.stdout or "") + (proc.stderr or "")
        (out / "msopprof.log").write_text(output)
        traces = sorted(out.glob("OPPROF_*/simulator/trace.json"))
        if proc.returncode == 0 and traces:
            vis = traces[-1].parent / "visualize_data.bin"
            return (
                "complete",
                str(traces[-1]),
                str(vis) if vis.is_file() else None,
                None,
            )
        reason = f"exit={proc.returncode}; trace found={bool(traces)}; output tail={output[-500:]}"
        return "unavailable", None, None, reason
    except subprocess.TimeoutExpired:
        return "unavailable", None, None, f"msopprof timeout after {args.timeout}s"
    except Exception as exc:
        return "unavailable", None, None, str(exc)


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = parse_args()

    sim_log = Path(args.sim_log).resolve()
    out = Path(args.out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    msopprof = find_msopprof(args.msopprof, args.cann_root)
    if not sim_log.is_dir():
        status, trace, vis, reason = (
            "unavailable",
            None,
            None,
            "sim_log directory not found",
        )
    elif not msopprof:
        status, trace, vis, reason = "unavailable", None, None, "msopprof not found"
    else:
        status, trace, vis, reason = run_msopprof(args, msopprof, sim_log, out)
    result = {
        "sim_log": str(sim_log),
        "out_dir": str(out),
        "soc": args.soc,
        "msopprof": msopprof,
        "status": status,
        "trace": trace,
        "visualize_data": vis,
        "reason": reason,
    }

    (out / "trace_result.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False)
    )
    DATA_LOGGER.info("%s", json.dumps(result, indent=2, ensure_ascii=False))
    if args.strict and result.get("status") != "complete":
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
