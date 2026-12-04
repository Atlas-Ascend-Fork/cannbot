# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Opt-in calibration of single-launch task durations on an identified profile."""

from collections import defaultdict
from dataclasses import asdict, dataclass, replace
import json
from math import isfinite, log2
from pathlib import Path
from statistics import median


def _has_valid_core_grid(model):
    if model.core_type not in ("Vector", "Cube"):
        return False
    if type(model.blocks) is not int or type(model.active_cores) is not int:
        return False
    return 1 <= model.active_cores <= model.blocks


@dataclass(frozen=True)
class Features:
    soc: str
    profile: str
    core_type: str
    blocks: int
    active_cores: int
    body_ns: float
    startup_ns: float
    floor_ns: float = 0.0  # Lower bound on the body alone.

    def __post_init__(self):
        if not all(isinstance(s, str) and s for s in (self.soc, self.profile)):
            raise ValueError(
                "residual calibration requires a named SoC and profile fingerprint"
            )
        if not _has_valid_core_grid(self):
            raise ValueError("invalid residual launch topology")
        if (
            not all(
                type(t) in (float, int) and isfinite(t)
                for t in (self.body_ns, self.startup_ns, self.floor_ns)
            )
            or self.body_ns <= 0
            or min(self.floor_ns, self.startup_ns) < 0
        ):
            raise ValueError("invalid body, start or floor in ns")

    @property
    def regime(self):
        return self.soc, self.profile, self.core_type, self.blocks, self.active_cores

    @property
    def total_ns(self):
        return self.body_ns + self.startup_ns


def _has_execution_features(fingerprint, case):
    if (
        not fingerprint
        or case.status != "estimated"
        or case.timing_scope != "task_duration"
    ):
        return False
    if len(case.phase_resources) != 1 or case.startup_ns is None:
        return False
    return not (case.execution_ns is None or case.execution_ns <= 0)


def features(soc, fingerprint, case):
    if not _has_execution_features(fingerprint, case):
        return None
    launches = [use for use in case.costs if use.primitive.op == "TaskStart"]
    if len(launches) != 1 or launches[0].count != 1:
        return None
    phase = case.phase_resources[0]
    return Features(
        soc,
        fingerprint,
        phase["core_type"],
        launches[0].primitive.elements,
        phase["active_cores"],
        case.execution_ns,
        case.startup_ns,
        max(phase["gm_bandwidth_ns"] or 0, case.physical_lower_bound_ns or 0),
    )


def _is_valid_observation(model):
    if not isinstance(model.operator, str) or not model.operator:
        return False
    return (
        type(model.observed_ns) in (int, float)
        and bool(isfinite(model.observed_ns))
        and (not model.observed_ns <= 0)
    )


@dataclass(frozen=True)
class Example:
    operator: str
    features: Features
    observed_ns: float

    def __post_init__(self):
        if not _is_valid_observation(self):
            raise ValueError("expected an operator and positive observed task duration")


class ResidualModel:
    schema = "crc-task-residual-v1"

    def __init__(self, examples):
        self.regimes = defaultdict(list)
        for e in examples:
            self.regimes[e.features.regime].append(e)

    @classmethod
    def load(cls, path):
        if path is None:
            return None
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        if raw["schema"] != cls.schema:
            raise ValueError("unsupported residual calibration schema")
        return cls(
            Example(e["operator"], Features(**e["features"]), e["observed_ns"])
            for e in raw["examples"]
        )

    def estimate(self, query):
        """Shrink the operator-balanced median log body ratio towards the analytical model."""
        groups = defaultdict(list)
        sizes = []
        for e in self.regimes.get(query.regime, ()):
            size = e.features.body_ns
            observed_body = e.observed_ns - e.features.startup_ns
            if observed_body > 0 and 0.5 <= size / query.body_ns <= 2:
                sizes.append(size)
                groups[e.operator].append(log2(observed_body / size))
        if len(groups) < 3 or not min(sizes) <= query.body_ns <= max(sizes):
            return None
        log_ratio = median(median(values) for values in groups.values())
        factor = 2 ** (0.5 * max(-1, min(1, log_ratio)))
        return query.startup_ns + max(query.floor_ns, query.body_ns * factor)

    def apply(self, profile, case):
        query = features(profile.device.soc, profile.fingerprint, case)
        prediction = self.estimate(query) if query else None
        if prediction is None:
            return case
        factor = (prediction - query.startup_ns) / query.body_ns
        bounds = (
            tuple(
                query.startup_ns + max(query.floor_ns, (t - query.startup_ns) * factor)
                for t in case.overlap_range_ns
            )
            if case.overlap_range_ns
            else None
        )
        return replace(
            case,
            analytic_time_ns=case.time_ns,
            time_ns=prediction,
            device_time_ns=prediction,
            overlap_range_ns=bounds,
            timing_source="residual",
        )

    def document(self):
        return {
            "schema": self.schema,
            "examples": [asdict(e) for values in self.regimes.values() for e in values],
        }
