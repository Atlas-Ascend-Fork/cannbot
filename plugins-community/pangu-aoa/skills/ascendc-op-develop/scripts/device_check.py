# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Run on a leased 950DT. JSON includes all readbacks and the first mismatch."""

import argparse
import ctypes
import hashlib
import json
import logging
from pathlib import Path
import sys

import numpy as np
import torch
import torch_npu  # noqa: F401

from inputs import BASE, SENTINEL, fix_case, handoff_case

LOGGER = logging.getLogger(__name__)


def compare(name, expected, actual):
    bad = np.argwhere(expected != actual)
    first = None
    if len(bad):
        idx = tuple(bad[0])
        # For the UB dump, the leading index selects a separate address space.
        address = (
            idx[-1] if name == "ub" else np.ravel_multi_index(idx, expected.shape)
        ) * expected.itemsize
        first = dict(
            index=[int(i) for i in idx],
            byte_address=int(address),
            expected=float(expected[idx]),
            actual=float(actual[idx]),
        )
    return dict(
        name=name,
        pass_=first is None,
        first_error=first,
        expected=expected.tolist(),
        actual=actual.tolist(),
    )


def _fixpipe_cases():
    cases = []
    for m, n, pitch in ((32, 64, 72), (48, 32, 48)):
        for dual, sub in ((0, 0), (0, 1), (1, 0)):
            for seed in (19, 43):
                data, expected = fix_case(m, n, pitch, dual, seed, sub)
                rows = m // 2 if dual else m
                cases.append(
                    (
                        dict(
                            m=m,
                            n=n,
                            dstStride=pitch,
                            dualDstCtl=dual,
                            seed=seed,
                            subBlockId=sub,
                            base_bytes=BASE * 4,
                            row_stride_bytes=pitch * 4,
                            subblocks=[
                                dict(
                                    sub=v,
                                    written=bool(dual or v == sub),
                                    row_addresses=[
                                        4 * (BASE + r * pitch) for r in range(rows)
                                    ]
                                    if dual or v == sub
                                    else [],
                                )
                                for v in (0, 1)
                            ],
                        ),
                        (m, n, pitch, dual, sub),
                        data,
                        expected,
                        ("gm", "ub"),
                    )
                )
    return cases


def _handoff_cases():
    cases = []
    for rounds, tail in ((1, 32), (1, 16), (3, 32), (3, 16)):
        for seed in (29, 53):
            for scale in (2, 3):
                data, expected = handoff_case(rounds, tail, seed, scale)
                cases.append(
                    (
                        dict(
                            rounds=rounds,
                            tailRows=tail,
                            seed=seed,
                            scale=scale,
                            slots=[t % 2 for t in range(rounds)],
                        ),
                        (rounds, tail, scale),
                        data,
                        expected,
                        ("cube1", "vector", "cube2"),
                    )
                )
    return cases


def _run_case(lib, demo, stream, case, scalars, inputs, expected, names):
    launch = getattr(lib, f"launch_{demo}")
    launch.argtypes = [ctypes.c_void_p] * (1 + len(inputs) + len(expected)) + [
        ctypes.c_uint
    ] * len(scalars)
    launch.restype = None
    dev_inputs = [torch.from_numpy(item).npu() for item in inputs]
    dev_outputs = [
        torch.from_numpy(np.full(item.shape, SENTINEL, item.dtype)).npu()
        for item in expected
    ]
    launch(
        ctypes.c_void_p(stream.npu_stream),
        *(ctypes.c_void_p(item.data_ptr()) for item in dev_inputs + dev_outputs),
        *scalars,
    )
    stream.synchronize()
    return dict(
        case=case,
        outputs=[
            compare(name, ref, out.cpu().numpy())
            for name, ref, out in zip(names, expected, dev_outputs, strict=True)
        ],
    )


def _emit_case(result):
    case = result["case"]
    LOGGER.info(
        json.dumps(
            dict(
                case={key: value for key, value in case.items() if key != "subblocks"},
                verdicts={
                    output["name"]: output["first_error"]
                    for output in result["outputs"]
                },
            )
        )
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("demo", choices=("fixpipe", "handoff"))
    parser.add_argument("--lib", type=Path, default=Path("build/lib/libcv_teaching.so"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    torch.npu.set_device(0)
    stream = torch.npu.current_stream()
    lib = ctypes.CDLL(str(args.lib.resolve()))
    cases = _fixpipe_cases() if args.demo == "fixpipe" else _handoff_cases()
    results = []
    for case, scalars, inputs, expected, names in cases:
        result = _run_case(
            lib, args.demo, stream, case, scalars, inputs, expected, names
        )
        results.append(result)
        _emit_case(result)
        args.output.write_text(
            json.dumps(
                dict(
                    device=torch.npu.get_device_name(0),
                    library_sha256=hashlib.sha256(args.lib.read_bytes()).hexdigest(),
                    cases=results,
                )
            )
        )
    return int(any(not output["pass_"] for row in results for output in row["outputs"]))


if __name__ == "__main__":
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(message)s")
    raise SystemExit(main())
