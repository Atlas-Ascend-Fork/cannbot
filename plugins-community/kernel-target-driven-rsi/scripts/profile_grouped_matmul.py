#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Compatibility profiler for existing GroupedMatmul input adapters and capture manifests."""

import argparse
import csv
import hashlib
import json
from pathlib import Path
import sys

from profile_operator import default_marker, runtime_extension

from cost_model.cli_output import console_logger


def main():
    progress = console_logger(__name__, sys.stdout)
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("runtime", "cases", "input-adapter", "output"):
        parser.add_argument(f"--{option}", required=True, type=Path)
    parser.add_argument("--samples", type=int, default=10)
    args = parser.parse_args()
    if args.samples < 2:
        parser.error("take at least two complete samples per case")
    import torch
    import torch_npu  # noqa: F401 - registers the NPU backend

    runtime = args.runtime.resolve(strict=True)
    sys.path[:0] = [str(runtime), str(args.input_adapter.resolve(strict=True))]
    import cann_bench
    from input_generator import make_device_inputs

    extension = runtime_extension(cann_bench, runtime)
    with args.cases.open(newline="", encoding="utf-8") as stream:
        case_ids = [row["case_id"] for row in csv.DictReader(stream)]
    if len(case_ids) != len(set(case_ids)) or not case_ids:
        raise ValueError("case IDs must be nonempty and unique")
    device = "npu:0"
    torch.npu.set_device(0)
    cases = [(case, make_device_inputs(case, device)) for case in case_ids]
    _, _, mark = default_marker(torch, device)
    for _, inputs in cases:
        for _ in range(40):
            cann_bench.grouped_matmul(**inputs)
    torch.npu.synchronize()
    for case, inputs in cases:
        for _ in range(args.samples):
            mark()
            torch.npu.synchronize()
            cann_bench.grouped_matmul(**inputs)
            torch.npu.synchronize()
        progress.info(f"captured case {case}")
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(
            {
                "case_ids": case_ids,
                "samples": args.samples,
                "runtime": str(runtime),
                "extension": str(extension),
                "extension_sha256": hashlib.sha256(extension.read_bytes()).hexdigest(),
                "task_sha256": hashlib.sha256(args.cases.read_bytes()).hexdigest(),
                "device": torch.npu.get_device_name(0),
            },
            stream,
            indent=2,
        )


if __name__ == "__main__":
    main()
