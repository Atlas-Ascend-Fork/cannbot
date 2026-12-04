# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Named cost model implementations for the CRC stage ranker."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Callable, TYPE_CHECKING

from cost_model.evaluate import CostModel, PlanCostModel
from cost_model.matmul import DenseMatmulModel
from cost_model.pointwise import PointwiseModel
from cost_model.profile import Profile
from cost_model.residual import ResidualModel

if TYPE_CHECKING:
    from .staged import OptimizationConfig


@dataclass(frozen=True)
class CostModelBackend:
    """Build an evaluator for each profile using the same pinned calibrations."""

    build: Callable[[Profile], PlanCostModel]
    calibration_files: dict[str, Path] = field(default_factory=dict)


def _crc(profile: Profile, config: OptimizationConfig) -> CostModelBackend:
    pointwise = (
        PointwiseModel.load(config.pointwise_model)
        if config.pointwise_model
        else PointwiseModel.default(profile)
    )
    matmul = (
        DenseMatmulModel.load(config.matmul_model)
        if config.matmul_model
        else DenseMatmulModel.default(profile)
    )
    build = partial(
        CostModel,
        residual_model=ResidualModel.load(config.residual_model),
        pointwise_model=pointwise,
        matmul_model=matmul,
    )
    files = {}
    if config.residual_model:
        files["residual_model"] = Path(config.residual_model)
    if pointwise is not None:
        files["pointwise_model"] = Path(
            config.pointwise_model or PointwiseModel.bundled
        )
    if matmul is not None:
        files["matmul_model"] = Path(config.matmul_model or DenseMatmulModel.bundled)
    return CostModelBackend(build, files)


DEFAULT_COST_MODEL = "crc"
COST_MODELS: dict[str, Callable[[Profile, OptimizationConfig], CostModelBackend]] = {
    DEFAULT_COST_MODEL: _crc,
}


def get_cost_model_factory(name: str):
    if not isinstance(name, str) or name not in COST_MODELS:
        raise ValueError(
            f"unknown cost_model {name!r}; available: {', '.join(sorted(COST_MODELS))}"
        )
    return COST_MODELS[name]
