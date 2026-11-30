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

"""Fast preflight for the Kirin Simulator performance workflow.

Checks only Kirin simulator prerequisites. Never checks NPU devices,
msprof application or TTK.
"""

import argparse
import json
import logging
import os
import shutil
import sys
from pathlib import Path

LOGGER = logging.getLogger(__name__)
# 数据输出专用 logger：检查清单与报告路径走 stdout，诊断走 stderr（G.LOG.02）。
DATA_LOGGER = logging.getLogger(__name__ + ".data")
DATA_LOGGER.addHandler(logging.StreamHandler(sys.stdout))
DATA_LOGGER.handlers[0].setFormatter(logging.Formatter("%(message)s"))
DATA_LOGGER.propagate = False
DATA_LOGGER.setLevel(logging.INFO)


def check(results, name, ok, detail, level="fail"):
    results.append({"name": name, "status": "pass" if ok else level, "detail": detail})
    return ok


def parse_args():
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--cann-root",
        default=os.environ.get("ASCEND_HOME_PATH")
        or os.environ.get("ASCEND_TOOLKIT_HOME"),
    )
    ap.add_argument("--soc", default="Kirin9030", choices=["Kirin9030", "KirinX90"])
    ap.add_argument("--project", required=True)
    ap.add_argument("--cases", default=None)
    ap.add_argument("--golden", default=None)
    ap.add_argument("--out", default="preflight-report.json")
    return ap.parse_args()


def check_cann(args, results):
    """校验 CANN 根目录与模拟器运行库，返回 (cann_path, fail)。"""
    if not args.cann_root:
        check(
            results,
            "cann-root",
            False,
            "ASCEND_HOME_PATH/ASCEND_TOOLKIT_HOME not set and --cann-root not provided",
        )
        return None, True
    cann = Path(args.cann_root).resolve()
    fail = not check(results, "cann-root", cann.is_dir(), str(cann))
    if cann:
        sim = cann / "x86_64-linux" / "simulator" / args.soc / "lib"
        fail |= not check(results, "simulator-lib", sim.is_dir(), str(sim))
        runtime_lib = sim / "libruntime_camodel.so"
        fail |= not check(
            results, "libruntime-camodel", runtime_lib.is_file(), str(runtime_lib)
        )
    return cann, fail


def check_msopprof(cann, results):
    """定位 msopprof 并校验，返回 (msopprof, fail)。"""
    msopprof = shutil.which("msopprof")
    if not msopprof and cann:
        candidate = cann / "bin" / "msopprof"
        if candidate.is_file():
            msopprof = str(candidate)
    fail = not check(
        results,
        "msopprof",
        bool(msopprof),
        msopprof or "msopprof not found in PATH or $CANN/bin",
    )
    return msopprof, fail


def check_project_files(args, project, results):
    """校验工程必备/可选文件，返回 fail。"""
    cases_path = Path(args.cases) if args.cases else project / "scripts" / "cases.yaml"
    golden_path = Path(args.golden) if args.golden else project / "golden.py"
    fail = False
    for name, path, level in [
        ("run.sh", project / "run.sh", "fail"),
        ("scripts/gen_data.py", project / "scripts" / "gen_data.py", "warn"),
        ("scripts/verify_result.py", project / "scripts" / "verify_result.py", "warn"),
        ("scripts/run_tests.py", project / "scripts" / "run_tests.py", "warn"),
        ("cases.yaml", cases_path, "fail"),
        ("golden.py", golden_path, "fail"),
    ]:
        ok = path.is_file()
        check(results, name, ok, str(path), level)
        if not ok and level == "fail":
            fail = True

    for name, path in [
        ("resize_bilinear_sim", project / "resize_bilinear_sim"),
        ("ext_lib", project / "ext_lib"),
    ]:
        check(results, name, path.exists(), str(path), "warn")

    writable = project.is_dir() and os.access(str(project), os.W_OK)
    check(results, "project-writable", writable, str(project), "warn")
    return fail


def build_report(args, project, cann, msopprof, results):
    return {
        "soc": args.soc,
        "cann_root": str(cann) if cann else None,
        "project": str(project),
        "msopprof": msopprof,
        "checks": results,
        "summary": {
            "pass": sum(1 for r in results if r.get("status") == "pass"),
            "warn": sum(1 for r in results if r.get("status") == "warn"),
            "fail": sum(1 for r in results if r.get("status") == "fail"),
        },
    }


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = parse_args()
    project = Path(args.project).resolve()
    results = []
    cann, fail = check_cann(args, results)
    msopprof, msopprof_fail = check_msopprof(cann, results)
    fail |= msopprof_fail
    fail |= check_project_files(args, project, results)
    report = build_report(args, project, cann, msopprof, results)
    Path(args.out).write_text(json.dumps(report, indent=2, ensure_ascii=False))
    for r in results:
        DATA_LOGGER.info(
            "[%s] %s: %s", r.get("status", "").upper(), r.get("name"), r.get("detail")
        )
    DATA_LOGGER.info("report: %s", args.out)
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
