# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Run-level goals and absolute resource roots supplied outside campaign state."""

from dataclasses import dataclass, replace
import json
import math
from pathlib import Path, PurePosixPath


def _is_valid_target_score(config):
    if isinstance(config.target_score, bool) or not isinstance(
        config.target_score, (int, float)
    ):
        return False
    return bool(math.isfinite(config.target_score)) and 0 <= config.target_score <= 100


@dataclass(frozen=True)
class RuntimeConfig:
    max_full_cycles: int
    target_score: float
    skills_directory: str
    code_reference_directory: str
    baseline_scaffold: str = "bench:examples/aclnn_launch_example"
    perf_batch_cases: bool = True

    def __post_init__(self):
        if type(self.max_full_cycles) is not int or self.max_full_cycles <= 0:
            raise ValueError("max_full_cycles must be a positive integer")
        if not _is_valid_target_score(self):
            raise ValueError("target_score must be finite in [0, 100]")
        for name in ("skills_directory", "code_reference_directory"):
            value = getattr(self, name)
            if not isinstance(value, str) or not (
                Path(value).is_absolute() or PurePosixPath(value).is_absolute()
            ):
                raise ValueError(f"{name} must be an absolute path")
        if not isinstance(self.baseline_scaffold, str) or not (
            self.baseline_scaffold.startswith("bench:")
            or self.baseline_scaffold.startswith("absolute:")
        ):
            raise ValueError(
                "baseline_scaffold must be a bench: or absolute: reference"
            )
        if not isinstance(self.perf_batch_cases, bool):
            raise ValueError("perf_batch_cases must be a boolean")

    @classmethod
    def load(cls, path):
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        required = {
            "max_full_cycles",
            "target_score",
            "skills_directory",
            "code_reference_directory",
        }
        if (
            not isinstance(raw, dict)
            or not required.issubset(raw)
            or set(raw) - set(cls.__dataclass_fields__)
        ):
            raise ValueError(
                "runtime config requires max_full_cycles, target_score, skills_directory and code_reference_directory"
            )
        return cls(**raw)

    def apply(self, campaign_config):
        # A full idea may need its first evaluation, target confirmation, and
        # two paired repeats of both parent and child. Reserve those cycles,
        # plus two for a baseline target confirmation, and a candidate slot for
        # every requested idea; a runtime goal must not inherit smaller limits
        # from an operator-specific campaign template.
        return replace(
            campaign_config,
            max_cycles=max(campaign_config.max_cycles, 2 + 6 * self.max_full_cycles),
            max_candidates=max(
                campaign_config.max_candidates, 1 + self.max_full_cycles
            ),
            target_score=self.target_score,
            skills_checkout=str(Path(self.skills_directory).resolve()),
        )

    def apply_search(self, search_config):
        """Use the runtime number as a distinct-idea goal for every operator."""
        from .search import SEARCH_DEFAULTS

        return replace(
            search_config,
            target_ideas=self.max_full_cycles,
            max_codex_tokens=SEARCH_DEFAULTS["runtime_max_codex_tokens"],
            max_role_calls=0,
            max_elapsed_s=0,
            parent_policy="best",
        )
