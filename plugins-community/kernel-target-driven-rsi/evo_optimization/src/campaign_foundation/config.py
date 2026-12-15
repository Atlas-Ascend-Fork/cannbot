# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Pinned campaign and runtime identity."""

import csv
import hashlib
import json
import math
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from campaign_foundation.executables import git_output

TASK_FILES = ("proto.yaml", "cases.yaml", "cases.csv", "golden.py", "desc.md")


def _is_valid_target_score(config):
    if isinstance(config.target_score, bool) or not isinstance(
        config.target_score, (int, float)
    ):
        return False
    return bool(math.isfinite(config.target_score)) and 0 <= config.target_score <= 100


def _validate_run_settings(config):
    if config.codex_model is not None and (
        not isinstance(config.codex_model, str) or not config.codex_model
    ):
        raise ValueError("codex_model must be a nonempty string")
    if any(
        type(n) is not int or n <= 0 for n in (config.max_candidates, config.max_cycles)
    ):
        raise ValueError("budgets must be positive integers")
    if not _is_valid_target_score(config):
        raise ValueError("target_score must be finite in [0, 100]")


def _case_names(config, op_dir):
    for n in re.findall(
        "^  case_id: ([0-9]+)$",
        (op_dir / "cases.yaml").read_text(encoding="utf-8"),
        re.M,
    ):
        yield f"{config.rel_path}_{n}"


@dataclass(frozen=True)
class CampaignConfig:
    campaign_id: str
    operator: str
    rel_path: str
    case_ids: tuple[str, ...]
    max_candidates: int
    max_cycles: int
    target_score: float
    bench_checkout: str
    bench_commit: str
    bench_version: str
    task_hashes: dict[str, str]
    soc: str
    cann_version: str
    device: str
    codex_model: str | None
    skills_checkout: str
    skills_commit: str
    selected_skills: tuple[str, ...]

    def __post_init__(self):
        strings = (
            self.campaign_id,
            self.operator,
            self.rel_path,
            self.bench_checkout,
            self.bench_commit,
            self.bench_version,
            self.soc,
            self.cann_version,
            self.device,
            self.skills_checkout,
            self.skills_commit,
            *self.case_ids,
            *self.selected_skills,
        )
        if not all(isinstance(s, str) and s for s in strings):
            raise ValueError("campaign identity fields must be nonempty strings")
        _validate_run_settings(self)
        if not self.case_ids or len(set(self.case_ids)) != len(self.case_ids):
            raise ValueError("case IDs must be unique and nonempty")
        if not self.selected_skills or len(set(self.selected_skills)) != len(
            self.selected_skills
        ):
            raise ValueError("selected skills must be unique and nonempty")
        if set(self.task_hashes) != set(TASK_FILES) or any(
            not isinstance(v, str) or len(v) != 64 for v in self.task_hashes.values()
        ):
            raise ValueError(f"task_hashes must contain {TASK_FILES}")

    @classmethod
    def load(cls, path: Path) -> "CampaignConfig":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    @classmethod
    def from_dict(cls, raw):
        raw = dict(raw)
        if raw.pop("evaluation_backend", "cannbench") != "cannbench":
            raise ValueError("this command requires a CANN Bench campaign")
        raw.setdefault("codex_model", None)
        for key in ("case_ids", "selected_skills"):
            if not isinstance(raw.get(key), list):
                raise ValueError(f"{key} must be a JSON list")
            raw[key] = tuple(raw[key])
        return cls(**raw)

    def verify_sources(self):
        """Verify open case IDs and the pinned source trees before execution."""
        bench = Path(self.bench_checkout).resolve()
        skills = Path(self.skills_checkout).resolve()
        self._verify_checkout_revisions(bench, skills)
        op_dir = bench / "tasks" / self.rel_path
        for name, expected in self.task_hashes.items():
            if hashlib.sha256((op_dir / name).read_bytes()).hexdigest() != expected:
                raise ValueError(f"task hash mismatch: {name}")
        self._verify_open_case_catalog(op_dir)
        for skill in self.selected_skills:
            path = (skills / skill).resolve()
            if (
                skills not in path.parents
                or path.name != "SKILL.md"
                or not path.is_file()
            ):
                raise ValueError(f"invalid selected skill: {skill}")

    def _verify_checkout_revisions(self, bench, skills):
        for root, expected in (
            (bench, self.bench_commit),
            (skills, self.skills_commit),
        ):
            actual = git_output(root, "rev-parse", "HEAD")
            if actual != expected:
                raise ValueError(f"checkout revision mismatch: {root}")
            dirty = git_output(root, "status", "--porcelain", "--untracked-files=no")
            if dirty:
                raise ValueError(f"tracked checkout files have local edits: {root}")
        if (bench / "VERSION").read_text(
            encoding="utf-8"
        ).strip() != self.bench_version:
            raise ValueError("CANN Bench version mismatch")

    def _verify_open_case_catalog(self, op_dir):
        with (op_dir / "cases.csv").open(newline="", encoding="utf-8") as stream:
            rows = list(csv.DictReader(stream))
        expected = tuple(
            f"{self.rel_path}_{row['case_id']}"
            for row in rows
            if row["operator"] == self.operator
        )
        if (
            not expected
            or len(set(expected)) != len(expected)
            or set(expected) != set(self.case_ids)
        ):
            raise ValueError(
                "campaign case_ids do not equal the complete open CANN Bench case set"
            )
        yaml_ids = tuple(_case_names(self, op_dir))
        if set(yaml_ids) != set(expected) or len(yaml_ids) != len(expected):
            raise ValueError("CANN Bench YAML and CSV case sets differ")


def _identity_fields(config):
    for s in (
        config.campaign_id,
        config.operator,
        config.description,
        config.soc,
        config.cann_version,
        config.device,
    ):
        yield (isinstance(s, str) and s.strip())


@dataclass(frozen=True)
class StandaloneConfig:
    campaign_id: str
    operator: str
    description: str
    soc: str
    cann_version: str
    device: str
    max_candidates: int
    max_cycles: int
    target_score: float
    cases: list[dict]
    adapter: str
    adapter_sha256: str
    codex_model: str | None = None
    dsl: str = "ascend-c"
    projection_310p3_platform: str | None = None

    def __post_init__(self):
        from cost_model.standalone import case_definitions, validate_projection_platform

        validate_projection_platform(self.projection_310p3_platform, self.soc, self.dsl)
        if not all(_identity_fields(self)):
            raise ValueError(
                "standalone campaign identity and description must be nonempty strings"
            )
        if not re.fullmatch(r"[a-f0-9]{64}", self.adapter_sha256):
            raise ValueError("adapter_sha256 must be a SHA256 hex digest")
        _validate_run_settings(self)
        case_definitions(self.cases)

    @property
    def case_ids(self):
        return tuple(case["case_id"] for case in self.cases)

    def verify_sources(self):
        if (
            hashlib.sha256(Path(self.adapter).read_bytes()).hexdigest()
            != self.adapter_sha256
        ):
            raise ValueError("standalone adapter SHA256 mismatch")


def load_optimization_campaign(path):
    path = Path(path)
    data = json.loads(path.read_bytes())
    if data.get("evaluation_backend") == "standalone":
        del data["evaluation_backend"]
        data["adapter"] = str((path.resolve().parent / data["adapter"]).resolve())
        platform = data.get("projection_310p3_platform")
        if isinstance(platform, str) and platform.strip():
            data["projection_310p3_platform"] = str((path.resolve().parent / platform).resolve())
        return StandaloneConfig(**data)
    return CampaignConfig.from_dict(data)


def full_support(soc: str, dsl: str, projection_310p3_platform=None) -> bool:
    """Use plan-based roles for native 910 or an explicitly projected 310P3 campaign."""
    return dsl == "ascend-c" and ("910" in soc or (soc == "Ascend310P3" and bool(projection_310p3_platform)))
