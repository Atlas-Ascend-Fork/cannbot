#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Produce bounded Cube tile alternatives from a published GroupedMatmul winner."""

import argparse
from pathlib import Path

from propose_operator_variants import copy_candidate, load_winner, write_proposals

from campaign_foundation.state import _digest


BASE_TILE = "int bm=std::min(mp,64),bn=std::min(np,128);"
KERNEL = Path("csrc/ops/grouped_matmul/op_kernel")
TILES = (
    (32, 128, "Expose more independent Cube row tiles for larger groups."),
    (64, 64, "Expose more independent Cube column tiles for wide outputs."),
)


def _tile_sources(source):
    items = []
    for path in sorted((source / KERNEL).rglob("*")):
        if not (
            path.suffix in {".cpp", ".h"}
            and BASE_TILE in path.read_text(encoding="utf-8")
        ):
            continue
        items.append(path.relative_to(source))
    return items


def publish_grouped_proposals(args, source, publication, proposals):
    write_proposals(
        args.output,
        args.winner,
        source,
        publication,
        proposals,
        operator="GroupedMatmul",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--winner", required=True, type=Path, help="verified optimization-result.json"
    )
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    source, _, publication = load_winner(args.winner)
    if args.output.resolve().is_relative_to(source):
        raise ValueError("proposals must be outside the pinned source snapshot")
    files = _tile_sources(source)
    if KERNEL / "grouped_matmul_kernel.cpp" not in files:
        raise ValueError(
            "the verified winner does not use the expected GroupedMatmul Cube tiling"
        )
    args.output.mkdir()
    proposals = []
    for m, n, mechanism in TILES:
        name = f"cube-{m}x{n}"
        target = args.output / name
        copy_candidate(source, target)
        tile = f"int bm=std::min(mp,{m}),bn=std::min(np,{n});"
        for relative in files:
            path = target / relative
            path.write_text(
                path.read_text(encoding="utf-8").replace(BASE_TILE, tile),
                encoding="utf-8",
            )
        proposals.append(
            {
                "id": name,
                "source": str(target.resolve()),
                "source_sha256": _digest(target),
                "expected_mechanism": mechanism,
                "changed_files": [path.as_posix() for path in files],
                "tiling_line": tile,
            }
        )
    publish_grouped_proposals(args, source, publication, proposals)


if __name__ == "__main__":
    main()
