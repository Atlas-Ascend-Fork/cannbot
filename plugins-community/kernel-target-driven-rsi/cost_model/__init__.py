# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Offline cost modeling for typed Ascend elementwise graphs."""

from .evaluate import CaseEstimate, CostModel, Evaluation, PlanCostModel, Variant
from .graph import Case, MathGraph, Node, TensorType, Unsupported
from .plan import (
    Buffer,
    CasePlan,
    OperatorPlan,
    Phase,
    PlanVariant,
    Slice,
    Step,
    WorkGroup,
)
from .profile import Device, Primitive, Profile, Record, ResourceRate
from .selection import measurement_queue
from .matmul import DenseMatmul, DenseMatmulModel

__all__ = [
    "Case",
    "CaseEstimate",
    "CostModel",
    "Device",
    "Evaluation",
    "MathGraph",
    "Node",
    "PlanCostModel",
    "Primitive",
    "Profile",
    "Record",
    "ResourceRate",
    "TensorType",
    "Unsupported",
    "Variant",
    "measurement_queue",
    "Buffer",
    "CasePlan",
    "OperatorPlan",
    "Phase",
    "PlanVariant",
    "Slice",
    "Step",
    "WorkGroup",
    "DenseMatmul",
    "DenseMatmulModel",
]
