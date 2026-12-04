# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Exercise the profile and evaluator with deterministic fake msKPP CSVs."""

import argparse
import csv
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from cost_model import (
    Case,
    CostModel,
    Device,
    MathGraph,
    Node,
    Profile,
    Record,
    TensorType,
)
from cost_model.cli_output import console_logger
from cost_model.graph import DTYPE_BYTES
from cost_model.initialize import Probe, grid, initialize
from cost_model.mskpp_schema import INSTRUCTION, RAW_NAMES
from cost_model.profile import SYNC_PATHS, Primitive

FAKE_DEVICE = Device("FakeAscend", 2048, 32, 32, 1, "synthetic test profile")


class FakeMskpp:
    def __init__(self, version="26.1.0", unavailable=None):
        self.identity = {"backend": "fake msKPP", "version": version}
        self.unavailable = unavailable
        self.probes = 0
        self.calls = 0

    def probe(self, device, folder):
        self.probes += 1
        return (
            Probe(reason=self.unavailable)
            if self.unavailable
            else Probe(modeled_soc=device.soc)
        )

    def run(self, device, point, folder, modeled_soc):
        self.calls += 1
        name, pipe, tid = INSTRUCTION[point.op]
        transfer = point.op in {"GM->UB", "UB->GM"}
        column = "Size(B)" if transfer else "Ops"
        amount = point.elements * (DTYPE_BYTES[point.dtype] if transfer else 1)
        cycles = point.elements // 4 + 13
        us = (point.elements // 8 + 11) / 1000
        total_counters = (amount, 0) if transfer else (0, amount)
        pipe_counters = (amount, "-") if transfer else ("-", amount)
        for filename, rows in (
            (
                RAW_NAMES[0],
                (
                    ("Instruction", "Duration(us)", "Cycle", column),
                    (name, us, cycles, amount),
                ),
            ),
            (
                RAW_NAMES[1],
                (
                    ("Pipe", "Duration(us)", "Cycle", "Size(B)", "Ops"),
                    ("Total", us, cycles, *total_counters),
                    (pipe, us, cycles, *pipe_counters),
                ),
            ),
        ):
            with (folder / filename).open("w", newline="", encoding="utf-8") as stream:
                csv.writer(stream, quoting=csv.QUOTE_ALL).writerows(rows)
        trace = {
            "displayTimeUnit": "ns",
            "traceEvents": [
                {
                    "ph": "X",
                    "pid": 0,
                    "tid": tid,
                    "ts": 0,
                    "dur": us,
                    "name": name,
                    "args": {"Cycle": cycles, column: amount},
                }
            ],
        }
        (folder / RAW_NAMES[2]).write_text(json.dumps(trace), encoding="utf-8")
        return folder


def fake_overheads():
    return (
        *(
            Record(Primitive("Sync", path=path), 3.0, "fake sync calibration")
            for path in sorted(SYNC_PATHS)
        ),
    )


def example(cache):
    dtype = TensorType(("N",), "float16")
    graph = MathGraph({"x": dtype}, (Node("y", "Exp", ("x",), dtype),), ("y",))
    cases = (Case("n256", {"N": 256}), Case("n512", {"N": 512}))
    points = grid((64, 128, 256), ("float16", "float32"), (32,))
    path, _ = initialize(cache, FAKE_DEVICE, points, FakeMskpp(), fake_overheads())
    return CostModel(Profile.load(path), tile_sizes=(64, 128, 256)).evaluate(
        graph,
        cases,
        device_id="FakeAscend",
    )


def main():
    progress = console_logger(__name__, sys.stdout)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path)
    args = parser.parse_args()
    if args.cache is None:
        with TemporaryDirectory() as cache:
            result = example(Path(cache))
    else:
        result = example(args.cache)
    if args.cache is not None:
        progress.info(
            f"profile: {args.cache / result.profile_fingerprint / 'profile.json'}"
        )
    progress.info(str(result.status))
    for reason in result.reasons:
        progress.info(f"  {reason}")
    for option in result.variants:
        progress.info(
            f"tile={option.tile_elements} buffers={option.buffers} score={option.score_ns:g} ns"
        )
        for case in option.cases:
            progress.info(
                f"  {case.name}: {case.time_ns:g} ns, UB {case.peak_ub_bytes} B, "
                f"cores={case.used_cores}, work={case.breakdown_ns}, coverage={case.coverage}"
            )


if __name__ == "__main__":
    main()
