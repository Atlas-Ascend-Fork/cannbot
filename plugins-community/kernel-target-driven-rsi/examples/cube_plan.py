# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Emit an operator-independent handoff for a two-part FP16 matrix tile."""

import sys
from dataclasses import asdict, replace
from math import prod

import cost_model
from cost_model.cli_output import write_json_line


def cube_plans():
    a, b, c = (16, 32), (32, 48), (16, 48)
    allocations = (
        cost_model.Buffer("a1", "float16", prod(a), "L1", a),
        cost_model.Buffer("b1", "float16", prod(b), "L1", b),
        cost_model.Buffer("a0", "float16", prod(a), "L0A", a),
        cost_model.Buffer("b0", "float16", prod(b), "L0B", b),
        cost_model.Buffer("c0", "float32", prod(c), "L0C", c),
    )
    a1, b1, a0, b0, c0 = (
        cost_model.Slice(buf.name, 0, buf.elements) for buf in allocations
    )

    def copy(
        name, op, shape, alignment, dtype="float16", reads=(), writes=(), gm_offset=0
    ):
        rows, cols = shape
        key = cost_model.Primitive(
            op, dtype, dtype, f"{op}/NZ/{rows}x{cols}", alignment, prod(shape)
        )
        return cost_model.Step(name, key, reads, writes, gm_offset_bytes=gm_offset)

    def matmul(mode, reads):
        key = cost_model.Primitive(
            "MMAD",
            "float16",
            "float32",
            f"L0A+L0B->L0C/NZ/16x32x48/{mode}",
            512,
            16 * 32 * 48,
        )
        return cost_model.Step(mode, key, reads, (c0,))

    steps = (
        copy("load-a1", "GM->L1", a, 32, writes=(a1,)),
        copy("load-b1", "GM->L1", b, 32, writes=(b1,), gm_offset=4096),
        copy("load-a0", "L1->L0A", a, 512, reads=(a1,), writes=(a0,)),
        copy("load-b0", "L1->L0B", b, 512, reads=(b1,), writes=(b0,)),
        matmul("init", (a0, b0)),
        copy("load-a1-next", "GM->L1", a, 32, writes=(a1,), gm_offset=8192),
        copy("load-b1-next", "GM->L1", b, 32, writes=(b1,), gm_offset=12288),
        copy("load-a0-next", "L1->L0A", a, 512, reads=(a1,), writes=(a0,)),
        copy("load-b0-next", "L1->L0B", b, 512, reads=(b1,), writes=(b0,)),
        matmul("accumulate", (a0, b0, c0)),
        copy("store", "L0C->GM", c, 64, "float32", reads=(c0,), gm_offset=16384),
    )
    work = cost_model.WorkGroup(allocations, steps, tiles_per_core=4)
    return tuple(
        cost_model.OperatorPlan(
            f"cube/{slots}-slot",
            (
                cost_model.CasePlan(
                    "fp16-cube",
                    (
                        cost_model.Phase(
                            (replace(work, slots=slots),), core_type="Cube"
                        ),
                    ),
                ),
            ),
        )
        for slots in (1, 2)
    )


if __name__ == "__main__":
    plans = cube_plans()
    write_json_line(
        {
            "schema": "device-execution-plan-v1",
            "case_ids": ["fp16-cube"],
            "variants": [asdict(plan) for plan in plans],
        },
        sys.stdout,
        indent=2,
    )
