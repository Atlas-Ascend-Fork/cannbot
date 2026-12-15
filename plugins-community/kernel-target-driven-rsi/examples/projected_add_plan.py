# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Emit equal-work, one-core FP32 Add plans using either one or two UB slots."""

import sys
from dataclasses import asdict, replace
from pathlib import Path

from cost_model import OperatorPlan, Step
from cost_model.cli import read_handoff
from cost_model.cli_output import write_json_line


def add_plans(*, relu=False, mul=False):
    (template,) = read_handoff(Path(__file__).with_name("standalone_add_plan.json"))
    phase = template.cases[0].phases[0]
    (group,) = phase.groups
    name = "add"
    if relu or mul:
        add = group.steps[-2]
        op = "Mul" if mul else "Relu"
        name = f"add-{op.lower()}"
        key = replace(add.primitive, op=op)
        reads = (*add.writes, add.reads[1]) if mul else add.writes
        vector = Step(op.lower(), key, reads=reads, writes=add.writes)
        group = replace(group, steps=(*group.steps[:-1], vector, group.steps[-1]),
                        independent_io_queues=True)
    tile_elements = group.allocations[0].elements
    plans = []
    for slots in (1, 2):
        cases = []
        for elements in (32768, 262144):
            group_spec = replace(
                group, cores=1, tiles_per_core=elements // tile_elements, slots=slots
            )
            cases.append(
                replace(
                    template.cases[0], name=f"fp32-{elements}",
                    phases=(replace(phase, groups=(group_spec,)),),
                )
            )
        plans.append(OperatorPlan(f"{name}-{slots}-slot", tuple(cases)))
    return tuple(plans)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    operators = parser.add_mutually_exclusive_group()
    operators.add_argument("--relu", action="store_true", help="append in-place ReLU with independent IO queues")
    operators.add_argument("--mul", action="store_true", help="multiply the sum by the second input")
    args = parser.parse_args()
    plans = add_plans(relu=args.relu, mul=args.mul)
    write_json_line(
        {
            "schema": "device-execution-plan-v1",
            "case_ids": [c.name for c in plans[0].cases],
            "variants": [asdict(plan) for plan in plans],
        },
        sys.stdout,
        indent=2,
    )
