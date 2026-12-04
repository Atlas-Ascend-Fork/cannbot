#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Propose source-bound packing and Cube output fusion from a verified 64×128 winner."""

import argparse
import csv
import json
from pathlib import Path

from propose_grouped_matmul_tiles import BASE_TILE, KERNEL, publish_grouped_proposals
from propose_operator_variants import (
    anchored_replace,
    copy_candidate,
    load_winner,
)

from campaign_foundation.state import _digest
from cost_model.profile import file_digest


CORE = KERNEL / "grouped_matmul_kernel.cpp"
ALIGNED = KERNEL / "arch22/grouped_matmul_aligned_launch.h"
CUBE = "_Z7cube_mm"
DIRECT_CUBE = "_Z14cube_mm_direct"
PAD_GUARD = "if(row>=rows || cols-col<count) Duplicate(result,(T)0,count);"
DIRECT_LAUNCH = "cube_mm_direct<T,TRANS><<<cores,nullptr,stream>>>("


def packing(source):
    path = source / CORE
    text = path.read_text(encoding="utf-8")
    text = anchored_replace(
        text,
        "pipe.InitBuffer(in,1,Q*32);",
        "pipe.InitBuffer(in,1,Q*(inner==1?sizeof(T):32));",
    )
    text = anchored_replace(
        text,
        """    CreateVecIndex(idx,(int32_t)0,Q);
    PipeBarrier<PIPE_V>();
    Muls(idx,idx,(int32_t)(inner==0?0:32),Q);
    PipeBarrier<PIPE_V>();""",
        """    if(inner!=1) {
        CreateVecIndex(idx,(int32_t)0,Q);
        PipeBarrier<PIPE_V>();
        Muls(idx,idx,(int32_t)(inner==0?0:32),Q);
        PipeBarrier<PIPE_V>();
    }""",
    )
    text = anchored_replace(text, "Duplicate(result,(T)0,count);", PAD_GUARD)
    path.write_text(text, encoding="utf-8")


def fusion(source):
    path = source / CORE
    text = path.read_text(encoding="utf-8")
    start = text.index(
        "template<class T,bool TRANS>\n__global__ __cube__ void cube_mm("
    )
    end = text.index(
        "\ntemplate<class T,class B>\n__global__ __vector__ void epilogue(", start
    )
    direct = text[start:end].replace("cube_mm(", "cube_mm_direct(", 1)
    direct = anchored_replace(
        direct, "CubeFormat::ND,float>,\n", "CubeFormat::ND,T>,\n"
    )
    direct = anchored_replace(
        direct, "GlobalTensor<T> a,b;GlobalTensor<float> c;", "GlobalTensor<T> a,b,c;"
    )
    direct = anchored_replace(direct, "(__gm__ float*)cp", "(__gm__ T*)cp")
    path.write_text(text[:end] + "\n" + direct + text[end:], encoding="utf-8")
    path = source / ALIGNED
    text = path.read_text(encoding="utf-8")
    text = anchored_replace(
        text,
        "api.SetCType(matmul_tiling::TPosition::GM,matmul_tiling::CubeFormat::ND,matmul_tiling::DataType::DT_FLOAT);",
        """const bool fuse_output=bias==nullptr;
    api.SetCType(matmul_tiling::TPosition::GM,matmul_tiling::CubeFormat::ND,
                 fuse_output?dt:matmul_tiling::DataType::DT_FLOAT);""",
    )
    text = anchored_replace(
        text,
        "    cube_mm<T,TRANS><<<std::min<uint32_t>(p->GetCoreNumAic(),tiles),nullptr,stream>>>(",
        """    const uint32_t cores=std::min<uint32_t>(p->GetCoreNumAic(),tiles);
    if(fuse_output) {
        cube_mm_direct<T,TRANS><<<cores,nullptr,stream>>>(
            (GM_ADDR)x,(GM_ADDR)w,(GM_ADDR)y,(GM_ADDR)workspace,tiling,tiles,nt);
        return;
    }
    cube_mm<T,TRANS><<<cores,nullptr,stream>>>(""",
    )
    path.write_text(text, encoding="utf-8")


def _is_unpacked_epilogue(index, seq):
    if index + 1 == len(seq) or not seq[index + 1].startswith("_Z8epilogue"):
        return False
    return not (index > 0 and seq[index - 1].startswith("_Z9pack_rows"))


def _fuse_aligned_launches(seq, sizes, case):
    launches = [index for index, symbol in enumerate(seq) if symbol.startswith(CUBE)]
    if len(launches) != len(sizes):
        raise ValueError(
            f"case {case} does not have one Cube launch per nonempty group"
        )
    seq = seq.copy()
    for index, size in reversed(list(zip(launches, sizes))):
        if size % 16:
            continue
        if not _is_unpacked_epilogue(index, seq):
            raise ValueError(f"case {case} has an unexpected aligned dispatch")
        seq[index: index + 2] = [DIRECT_CUBE + seq[index][len(CUBE):]]
    return seq


def fusion_topology(cases, topology):
    """Translate the incumbent topology for the aligned, bias-free dispatch."""
    planned = {
        str(row["case_id"]): row["target_kernel_sequence"]
        for row in topology["case_runs"]
    }
    result = []
    fused = []
    for row in cases:
        case = row["case_id"]
        seq = planned[case]
        shapes = json.loads(row["input_shape"])
        attrs = json.loads(row["attrs"])
        dtype = json.loads(row["dtype"])[0]
        k, n = shapes[1][-2:]
        if attrs["transpose_weight"]:
            k, n = n, k
        ends = attrs["group_list"]
        sizes = [end - start for start, end in zip([0, *ends], ends) if end > start]
        eligible = (
            len(shapes) == 2
            and dtype in {"float16", "bfloat16"}
            and n % 16 == k % 16 == 0
        )
        if eligible and any(size % 16 == 0 for size in sizes):
            seq = _fuse_aligned_launches(seq, sizes, case)
            fused.append(case)
        result.append({"case_id": case, "target_kernel_sequence": seq})
    if not fused:
        raise ValueError("the case set has no aligned, bias-free groups")
    return {"case_runs": result, "fused_case_ids": fused}


def _dataflow_variants(args):
    variants = (
        (
            "pack-conditional",
            packing,
            (CORE,),
            args.baseline_topology.resolve(),
            CORE,
            PAD_GUARD,
            "Skip zeroing full chunks and prepare gather indices only for strided sources.",
        ),
        (
            "cube-output-fusion",
            fusion,
            (CORE, ALIGNED),
            args.output / "fusion-topology.json",
            ALIGNED,
            DIRECT_LAUNCH,
            "Write aligned bias-free FP16/BF16 output with the Cube Fixpipe and remove the cast launch.",
        ),
    )
    return variants


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("winner", "cases", "baseline-topology", "output"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    args = parser.parse_args()
    source, _, publication = load_winner(args.winner)
    if args.output.resolve().is_relative_to(source):
        raise ValueError("proposals must be outside the pinned source snapshot")
    if any(
        BASE_TILE not in (source / path).read_text(encoding="utf-8")
        for path in (CORE, ALIGNED)
    ):
        raise ValueError("expected a verified, source-pinned 64×128 winner")
    with args.cases.open(newline="", encoding="utf-8-sig") as stream:
        topology = fusion_topology(
            csv.DictReader(stream),
            json.loads(args.baseline_topology.read_text(encoding="utf-8")),
        )
    args.output.mkdir()
    proposals = []
    variants = _dataflow_variants(args)
    (args.output / "fusion-topology.json").write_text(
        json.dumps(topology, indent=2) + "\n", encoding="utf-8"
    )
    for name, mutate, files, expected, check_path, anchor, mechanism in variants:
        target = args.output / name
        copy_candidate(source, target)
        mutate(target)
        proposals.append(
            {
                "id": name,
                "source": str(target.resolve()),
                "source_sha256": _digest(target),
                "expected_mechanism": mechanism,
                "changed_files": [path.as_posix() for path in files],
                "topology": str(expected.resolve()),
                "topology_sha256": file_digest(expected),
                "source_check": {
                    "kind": "graph",
                    "path": check_path.as_posix(),
                    "contains": anchor,
                },
            }
        )
    publish_grouped_proposals(args, source, publication, proposals)


if __name__ == "__main__":
    main()
