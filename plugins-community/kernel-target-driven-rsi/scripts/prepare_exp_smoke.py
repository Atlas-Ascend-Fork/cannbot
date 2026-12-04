#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Prepare a fresh registered Exp baseline and its source-bound GraphPlans.

The supplied ACLNN Exp scaffold supplies the build, host registration and API.
The generated kernel and host partition replace its computational implementation.
"""

import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from cost_model.cli_output import write_json_line
from cost_model.contracts import SCHEMA, read_campaign
from examples.crc_exp_contracts import exp_graph_plan


def _rollback_host_tiling(scaffold, host_rel):
    host = (scaffold / host_rel).read_text()
    start = host.index("    int64_t ubBlockSize =")
    end = host.index("    auto attrs =", start)
    host = (
        host[:start]
        + """    // Match CostModel workloads(): whole tiles, tail assigned to last core.
    tiling->totalNum = totalIdx;
    tiling->ubFactor = 4096;
    const int64_t full = totalIdx / tiling->ubFactor;
    const int64_t tail = totalIdx % tiling->ubFactor;
    int64_t usedCoreNum = std::min(std::min(coreNum, int64_t(40)), full + (tail != 0));
    const int64_t quantum = dataType == ge::DT_FLOAT ? 8 : 16;
    OP_CHECK_IF(totalIdx < quantum, OP_LOGE(context, "smoke baseline requires one DMA block"), return ge::GRAPH_FAILED);
    if (tail % quantum && tail < quantum) usedCoreNum = std::min(usedCoreNum, std::max(int64_t(1), full));
    tiling->blockFactor = usedCoreNum;
"""
        + host[end:]
    )
    host = host.replace("#include <cmath>", "#include <cmath>\n#include <algorithm>")
    host = host.replace(
        "    context->SetBlockDim(usedCoreNum);",
        "    tiling->applyBase = *base > 0.0f;\n    context->SetBlockDim(usedCoreNum);",
    )
    return host


def prepare(campaign, scaffold, output, reference):
    identity = read_campaign(campaign)
    if (
        identity.identity["operator"] != "Exp"
        or identity.identity["soc"] != "ascend910b"
    ):
        raise ValueError(
            "this baseline is specific to Exp on ascend910b (40 vector cores)"
        )
    if output.exists() or reference.exists():
        raise ValueError("use fresh baseline and reference paths")
    if output.resolve().is_relative_to(scaffold.resolve()):
        raise ValueError("baseline output must be outside the scaffold")
    host_rel = Path("csrc/ops/exp/op_host/exp_tiling.cpp")
    data_rel = Path("csrc/ops/exp/op_kernel/exp_tiling_data.h")
    host = _rollback_host_tiling(scaffold, host_rel)
    data = (
        (scaffold / data_rel)
        .read_text()
        .replace("    float scale", "    int32_t applyBase = 0;\n    float scale")
    )
    shutil.copytree(
        scaffold,
        output,
        ignore=shutil.ignore_patterns(".git", "build", "dist", "__pycache__"),
    )
    (output / host_rel).write_text(host)
    (output / data_rel).write_text(data)
    kernel_rel = Path("csrc/ops/exp/op_kernel/exp.h")
    shutil.copy2(ROOT / "examples/exp_smoke_kernel.h", output / kernel_rel)
    plans = [
        asdict(exp_graph_plan(name, row, 40))
        for name, row in zip(identity.case_ids, identity.rows, strict=True)
    ]
    bound = {
        str(p): hashlib.sha256((output / p).read_bytes()).hexdigest()
        for p in (host_rel, data_rel, kernel_rel)
    }
    doc = {
        "schema": SCHEMA,
        "identity": identity.identity,
        "reference": plans,
        "source": {
            "baseline": str(output.resolve()),
            "files_sha256": bound,
            "description": "Generated single-slot rollback-DMA Exp, whole-tile core partition, FP32 affine and Exp.",
        },
    }
    reference.parent.mkdir(parents=True, exist_ok=True)
    reference.write_text(json.dumps(doc, indent=2) + "\n")
    return doc["source"]


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("campaign", "scaffold", "output", "reference"):
        p.add_argument("--" + name, type=Path, required=True)
    a = p.parse_args()
    write_json_line(
        prepare(a.campaign, a.scaffold, a.output, a.reference), sys.stdout, indent=2
    )
