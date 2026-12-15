#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Build and evaluate standalone Ascend310P3 FP32 AddMul or RMSNorm with AscendCL."""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess


SOC = "Ascend310P3"
ELEMENT_COUNTS = (32768, 262144)
HARNESS = Path(__file__).with_name("harness.cpp")
COMMON = HARNESS.with_name("harness_common.h")
COMMON_SHA256 = "51f8cd38fac6e4f0e888769435ad8ecd77435d1a3101d3497a1da0a9dfb97c63"
KERNELS = {
    "RsiAddMul310P": ("addmul", "de892cddcb189ebb3c4cc302433dfd5e876e91c5aab12de7ff70a2f9efec1565"),
    "rms_norm": ("rms_norm", "7e3f98005b0000ef7ada448e80ab8d24a4b1b291f9c610e50e3be05b3c6aca80"),
}


def cann_root():
    return Path(os.environ.get("ASCEND_HOME_PATH", "/usr/local/Ascend/cann")).resolve()


def cann_version(cann):
    runtime = cann / "share/info/runtime/version.info"
    for line in runtime.read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition("=")
        if key == "Version" and value:
            return value
    raise ValueError(f"Missing CANN runtime version in {runtime}")


def build(cann, kernel, digest, executable):
    if hashlib.sha256(HARNESS.read_bytes()).hexdigest() != digest:
        raise ValueError("Pinned correctness and timing harness SHA256 mismatch")
    if hashlib.sha256(COMMON.read_bytes()).hexdigest() != COMMON_SHA256:
        raise ValueError("Pinned harness header SHA256 mismatch")
    executable.parent.mkdir(exist_ok=True)
    subprocess.run(
        [
            str(cann / "bin/bisheng"), "--npu-arch=dav-2002", "-O2", f"{kernel}.asc",
            str(HARNESS), "-I", str(cann / "include"), "-L", str(cann / "lib64"),
            "-lascendcl", "-lm", "-o", str(executable),
        ],
        check=True,
    )


def case_size(case):
    for count in ELEMENT_COUNTS:
        if case["input_shape"] == [[count], [count]]:
            if case["dtype"] == ["float32", "float32"] and not case.get("attrs"):
                return count
    raise ValueError(f"Unsupported AddMul case {case['case_id']}")


def case_parameters(case):
    x_shape, gamma_shape = case["input_shape"]
    rows, width = x_shape
    attrs = case.get("attrs", {})
    epsilon = attrs.get("epsilon")
    valid_inputs = gamma_shape == [width] and case["dtype"] == ["float32", "float32"]
    valid_size = 1 <= rows <= 0xFFFFFFFF and 8 <= width <= 4096 and width % 8 == 0
    numeric = isinstance(epsilon, (int, float)) and not isinstance(epsilon, bool)
    valid_epsilon = numeric and math.isfinite(epsilon) and epsilon > 0
    if not valid_inputs or not valid_size or set(attrs) != {"epsilon"}:
        raise ValueError(f"Unsupported RMSNorm case {case['case_id']}")
    if not valid_epsilon:
        raise ValueError(f"Invalid RMSNorm epsilon for {case['case_id']}")
    return rows, width, epsilon


def evaluate(campaign, executable):
    rows = []
    for case in campaign["cases"]:
        params = case_parameters(case) if campaign["operator"] == "rms_norm" else (case_size(case),)
        elapsed = float(subprocess.check_output(
            [str(executable.resolve()), campaign["device"], *map(str, params)], text=True,
        ))
        if not math.isfinite(elapsed) or elapsed <= 0:
            raise ValueError(f"Invalid duration for {case['case_id']}")
        rows.append({"case_id": case["case_id"], "passed": True, "elapsed_us": elapsed})
    return {"operator": campaign["operator"], "cases": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("build", "install", "evaluate"))
    parser.add_argument("--campaign", required=True, type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    campaign = json.loads(args.campaign.read_text(encoding="utf-8"))
    cann = cann_root()
    if campaign["soc"] != SOC or campaign["cann_version"] != cann_version(cann):
        raise ValueError(f"Campaign requires {SOC} and its pinned CANN runtime version")
    kernel, digest = KERNELS[campaign["operator"]]
    executable = Path("build") / f"rsi_{kernel}"
    if args.stage == "build":
        build(cann, kernel, digest, executable)
    elif args.stage == "install":
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise FileNotFoundError(f"Built executable is missing or not executable: {executable}")
    else:
        if args.report is None:
            parser.error("evaluate requires --report")
        report = evaluate(campaign, executable)
        args.report.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
