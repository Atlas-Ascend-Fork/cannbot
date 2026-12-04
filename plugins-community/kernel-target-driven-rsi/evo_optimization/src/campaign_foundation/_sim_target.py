# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Launch one configured kernel for an instruction-level simulator capture."""

import argparse
import csv
import json
import sys
from hashlib import sha256
from pathlib import Path

import torch
import torch_npu  # noqa: F401  # registers the NPU device

try:
    from campaign_foundation.cli_output import write_json_line
    from campaign_foundation.operator_identity import (
        operator_symbol,
        registered_callable,
    )
except ImportError:  # direct script launch by msprof
    from cli_output import write_json_line
    from operator_identity import operator_symbol, registered_callable


_DTYPES = {
    "float16": torch.float16,
    "float32": torch.float32,
    "bfloat16": torch.bfloat16,
}


def _read_simulator_case(args):
    with args.cases_csv.open(newline="", encoding="utf-8") as stream:
        matches = [
            row
            for row in csv.DictReader(stream)
            if row["operator"] == args.operator and int(row["case_id"]) == args.case_id
        ]
    if len(matches) != 1:
        raise ValueError("expected exactly one configured operator case")
    row = matches[0]
    shapes = json.loads(row["input_shape"])
    dtypes = json.loads(row["dtype"])
    if len(shapes) != 1 or len(dtypes) != 1 or dtypes[0] not in _DTYPES:
        raise ValueError("unsupported single-input simulator case")
    attrs = json.loads(row["attrs"])
    original_shape = shapes[0]
    original_elements = 1
    for extent in original_shape:
        original_elements *= extent
    if args.max_proxy_elements < 0:
        raise ValueError("max proxy elements must be nonnegative")
    if args.max_proxy_elements and original_elements > args.max_proxy_elements:
        # Preserve the vector-tail remainder and active core count while
        # bounding simulator work. The operator's host tiling uses element count.
        count = args.max_proxy_elements - (
            (args.max_proxy_elements - original_elements) % 128
        )
        if count <= 0:
            raise ValueError("max proxy elements too small for tail-preserving sample")
        shapes = [[count]]
    return shapes, dtypes, attrs, original_shape


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases-csv", type=Path, required=True)
    parser.add_argument("--case-id", type=int, required=True)
    parser.add_argument("--operator", required=True)
    parser.add_argument("--symbol")
    parser.add_argument("--device", type=int, required=True)
    parser.add_argument("--max-proxy-elements", type=int, default=0)
    parser.add_argument("--result-path", type=Path)
    parser.add_argument("--extension-sha256")
    parser.add_argument("--runtime", type=Path)
    args = parser.parse_args()
    if args.runtime:
        runtime = args.runtime.resolve(strict=True)
        sys.path.insert(0, str(runtime))
    import cann_bench
    import cann_bench._C as kernel_extension

    if args.extension_sha256:
        extension = Path(kernel_extension.__file__).resolve()
        if args.runtime and extension.parent != runtime / "cann_bench":
            raise ValueError("loaded extension did not come from the candidate runtime")
        if sha256(extension.read_bytes()).hexdigest() != args.extension_sha256:
            raise ValueError(
                "loaded extension differs from the profiled candidate wheel"
            )

    shapes, dtypes, attrs, original_shape = _read_simulator_case(args)

    # CPU construction and host-to-device copy do not launch another AI-core
    # kernel before the target. Finite values preserve the shape/dtype/attr
    # instruction path while avoiding NaN/Inf-heavy diagnostic output.
    x = torch.full(shapes[0], 0.25, dtype=_DTYPES[dtypes[0]])
    torch.npu.set_device(args.device)
    x = x.to(f"npu:{args.device}")
    symbol = args.symbol or operator_symbol(args.operator)
    result = registered_callable(cann_bench, torch, symbol)(x, **attrs)
    torch.npu.synchronize()
    receipt = {
        "case_id": args.case_id,
        "shape": shapes[0],
        "original_shape": original_shape,
        "dtype": dtypes[0],
        "attrs": attrs,
        "symbol": symbol,
        "output_shape": list(result.shape),
        "input_values": "finite proxy; not a correctness or score test",
    }
    if args.result_path is not None:
        args.result_path.write_text(json.dumps(receipt), encoding="utf-8")
    write_json_line(receipt, sys.stdout)


if __name__ == "__main__":
    main()
