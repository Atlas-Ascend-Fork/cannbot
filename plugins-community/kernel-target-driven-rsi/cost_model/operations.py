# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Built-in plan rules and supported msKPP operation adapters."""

from math import lcm
import re

# Logical primitive: (msKPP API, number of UB tensor inputs).
VECTOR_APIS = {
    "Cast": ("vconv", 1),
    "Add": ("vadd", 2),
    "Mul": ("vmul", 2),
    "Exp": ("vexp", 1),
    "Sub": ("vsub", 2),
    "Div": ("vdiv", 2),
    "Min": ("vmin", 2),
    "Max": ("vmax", 2),
    "Abs": ("vabs", 1),
    "Log": ("vln", 1),
    "Relu": ("vrelu", 1),
    "Sqrt": ("vsqrt", 1),
    "Rsqrt": ("vrsqrt", 1),
    "Reciprocal": ("vrec", 1),
    "Adds": ("vadds", 1),
    "Muls": ("vmuls", 1),
    "Mins": ("vmins", 1),
    "Maxs": ("vmaxs", 1),
    "Transpose16": ("vtranspose", 1),
    "BitwiseAnd": ("vand", 2),
    "BitwiseOr": ("vor", 2),
    "BitwiseNot": ("vnot", 1),
    "AddRelu": ("vaddrelu", 2),
    "SubRelu": ("vsubrelu", 2),
}
ELEMENTWISE = {
    op: arity for op, (_, arity) in VECTOR_APIS.items() if op != "Transpose16"
}
SCALAR_OPS = {"Adds", "Muls", "Mins", "Maxs"}
FLOAT_OPS = {"Exp", "Log", "Div", "Sqrt", "Rsqrt", "Reciprocal"}
BITWISE_OPS = {"BitwiseAnd", "BitwiseOr", "BitwiseNot"}

REDUCTION_APIS = {"ReduceSum": "vcadd", "ReduceMax": "vcmax", "ReduceMin": "vcmin"}
SHAPED_VECTOR_APIS = {
    "VBRCB": "vbrcb",
    "VBITSORT": "vbitsort",
    "VCONVDEQ": "vconv_deq",
    "VMRGSORT": "vmrgsort",
    "VREDUCE": "vreduce",
    "VECTORDUP": "vector_dup",
    "VCOPY": "vcopy",
    "VGATHER": "vgather",
    "VGATHERB": "vgatherb",
}
TRANSFERS = {
    "GM->UB": "MTE2",
    "UB->GM": "MTE3",
    "GM->L1": "MTE2",
    "L1->L0A": "MTE1",
    "L1->L0B": "MTE1",
    "L0C->GM": "Fixpipe",
    "L0C->L1": "Fixpipe",
}
PAYLOAD_TRANSFERS = {"TensorLoadIn": "GM->UB", "TensorLoadOut": "UB->GM"}
PIPES = {
    **TRANSFERS,
    **dict.fromkeys((*VECTOR_APIS, *REDUCTION_APIS, *SHAPED_VECTOR_APIS), "Vector"),
    "MMAD": "Cube",
    "ScalarControl": "Scalar",
}
CORE_PIPES = {
    "Vector": {"Vector", "MTE2", "MTE3", "Scalar"},
    "Cube": {"Cube", "MTE1", "MTE2", "Fixpipe", "Scalar"},
}
PLAN_PIPES = set.union(*CORE_PIPES.values())
LOCAL_ALIGNMENT = {"L1": 32, "L0A": 512, "L0B": 512, "L0C": 64, "BT": 64, "FB": 128}
CUBE_SPACES = LOCAL_ALIGNMENT.keys()
CUBE_TILE_MK = {"float16": 16, "bfloat16": 16, "int8": 32}


def external_operation(op):
    if op.startswith("Custom:"):
        return bool(op.removeprefix("Custom:"))
    return re.fullmatch(r"Ascend:[A-Za-z_][A-Za-z0-9_.-]*", op) is not None


def transfer_alignment(op, dma_alignment):
    spaces = op.split("->")
    return lcm(dma_alignment, *(LOCAL_ALIGNMENT.get(space, 1) for space in spaces))


def local_alignment(space, ub_alignment, dma_alignment):
    return lcm(ub_alignment, dma_alignment) if space == "UB" else LOCAL_ALIGNMENT[space]


def allocation_bytes(size, alignment):
    return (size + alignment - 1) // alignment * alignment


def tile_path(op):
    if op in VECTOR_APIS or op in {"VCOPY", "VECTORDUP"}:
        return "UB->UB"
    return op


def dimension_signature(path, prefix, count):
    pattern = "x".join([r"([1-9][0-9]*)"] * count)
    match = re.fullmatch(re.escape(prefix) + pattern, path)
    return tuple(map(int, match.groups())) if match else ()
