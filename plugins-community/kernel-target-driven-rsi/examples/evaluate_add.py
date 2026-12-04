# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Standalone CRC adapter for the CannBot skills add_custom CMake example."""

from shutil import which

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import sysconfig


def _supports_add_case(shapes, case):
    if len(shapes) != 2 or shapes[0] != shapes[1]:
        return False
    return not (case["dtype"] != ["float32"] * 2 or case.get("attrs"))


def measure(campaign):
    import torch
    import torch_npu  # registers the NPU device and event APIs

    torch.npu.set_device(int(campaign["device"]))
    torch.ops.load_library(str(Path("build/libadd_custom_ops.so").resolve()))
    operation = torch.ops.npu.add_custom
    generator = torch.Generator().manual_seed(42)
    results = []
    for case in campaign["cases"]:
        shapes = case["input_shape"]
        if not _supports_add_case(shapes, case):
            raise ValueError(f"{case['case_id']}: expected two same-shape FP32 inputs")
        inputs = [
            torch.randn(shape, generator=generator, dtype=torch.float32)
            for shape in shapes
        ]
        expected = inputs[0] + inputs[1]
        x, y = (tensor.npu() for tensor in inputs)
        operation(x, y)
        torch.npu.synchronize()
        start = torch.npu.Event(enable_timing=True)
        end = torch.npu.Event(enable_timing=True)
        start.record()
        output = operation(x, y)
        end.record()
        end.synchronize()
        results.append(
            {
                "case_id": case["case_id"],
                "passed": torch.equal(output.cpu(), expected),
                "elapsed_us": 1000 * start.elapsed_time(end),
            }
        )
    return {"operator": campaign["operator"], "cases": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("build", "install", "evaluate"))
    parser.add_argument("--campaign", required=True, type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if args.stage == "build":
        cmake = which("cmake")
        if cmake is None:
            raise FileNotFoundError("cmake is required to build the Add example")
        subprocess.run(
            [
                cmake,
                "-S",
                ".",
                "-B",
                "build",
                f"-DPython3_EXECUTABLE={sys.executable}",
            ],
            check=True,
        )
        # The template includes torch/extension.h, which requires Python.h.
        includes = [sysconfig.get_path("include")]
        if os.environ.get("CPLUS_INCLUDE_PATH"):
            includes.append(os.environ["CPLUS_INCLUDE_PATH"])
        subprocess.run(
            [cmake, "--build", "build", "--target", "add_custom_ops", "-j2"],
            env={**os.environ, "CPLUS_INCLUDE_PATH": os.pathsep.join(includes)},
            check=True,
        )
    elif args.stage == "evaluate":
        if args.report is None:
            parser.error("evaluate requires --report")
        report = measure(json.loads(args.campaign.read_text()))
        args.report.write_text(json.dumps(report, allow_nan=False), encoding="utf-8")
    # This project loads its shared library directly from the build directory.


if __name__ == "__main__":
    main()
