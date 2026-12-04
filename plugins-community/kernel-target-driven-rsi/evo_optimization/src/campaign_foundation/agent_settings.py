# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Load and resolve agent resources from a pinned runtime JSON document."""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from .config import StandaloneConfig

DEFAULT_SETTINGS = (
    Path(__file__).resolve().parents[3] / "config" / "agent_settings.json"
)
ROLE_NAMES = (
    "contract",
    "implement",
    "diagnose",
    "performance",
    "hypothesis",
    "candidate",
    "diagnosis",
    "architecture",
    "foundation",
)


def _is_official_target(target):
    if not isinstance(target, dict) or set(target) != {
        "metric",
        "threshold_source",
        "require_all_open_cases",
        "description",
    }:
        return False
    if (
        target.get("metric") != "official_score"
        or target.get("threshold_source") != "campaign_config.target_score"
        or target.get("require_all_open_cases") is not True
    ):
        return False
    return isinstance(target.get("description"), str) and bool(
        target["description"].strip()
    )


def _has_role_resources(role, resources):
    if not isinstance(role, str) or not role:
        return False
    return isinstance(resources, dict) and set(resources) == {
        "skills",
        "code_references",
    }


def _verify_settings_fields(require_scaffold, data):
    required = {"target_result", "roles"}
    if require_scaffold:
        required.add("baseline_scaffold")
    if (
        not isinstance(data, dict)
        or not required.issubset(data)
        or set(data)
        - required
        - {"baseline_scaffold", "ideas_directory", "tool_output_token_limit"}
    ):
        raise ValueError(f"agent settings require {', '.join(sorted(required))}")
    if (
        type(data.get("tool_output_token_limit", 32768)) is not int
        or data.get("tool_output_token_limit", 32768) <= 0
    ):
        raise ValueError("tool_output_token_limit must be a positive integer")
    if "ideas_directory" in data:
        ideas = data["ideas_directory"]
        if (
            not isinstance(ideas, str)
            or not Path(ideas).is_absolute()
            or not Path(ideas).is_dir()
        ):
            raise ValueError("ideas_directory must be an existing absolute directory")


def _verify_target_roles(data):
    target = data["target_result"]
    if not _is_official_target(target):
        raise ValueError(
            "agent target_result must use the official campaign score and all open cases"
        )
    roles = data.get("roles")
    if not isinstance(roles, dict) or not roles:
        raise ValueError("agent settings require role resources")
    for role, resources in roles.items():
        if not _has_role_resources(role, resources):
            raise ValueError(f"invalid agent role resources: {role!r}")
        for key in ("skills", "code_references"):
            paths = resources[key]
            if (
                not isinstance(paths, list)
                or any(not isinstance(p, str) or not p for p in paths)
                or len(paths) != len(set(paths))
            ):
                raise ValueError(f"invalid {role} {key}")


def _read_reference_evidence(path, evidence, reference):
    digest = hashlib.sha256()
    excerpt = b""
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
            if len(excerpt) < 4096:
                excerpt += chunk[: 4096 - len(excerpt)]
    evidence.append(
        {
            "path": reference,
            "sha256": digest.hexdigest(),
            "excerpt": excerpt.decode("utf-8", errors="replace"),
        }
    )


@dataclass(frozen=True)
class AgentSettings:
    source: Path
    data: dict

    @staticmethod
    def resolve_reference(ref, config):
        if isinstance(config, StandaloneConfig):
            roots = {"adapter": Path(config.adapter).parent}
        else:
            roots = {
                "bench": Path(config.bench_checkout).resolve(),
                "task": (
                    Path(config.bench_checkout) / "tasks" / config.rel_path
                ).resolve(),
                "skills": Path(config.skills_checkout).resolve(),
            }
        if ":" not in ref:
            raise ValueError(f"code reference needs a root prefix: {ref}")
        prefix, value = ref.split(":", 1)
        if prefix == "absolute":
            path = Path(value).resolve()
            if not Path(value).is_absolute():
                raise ValueError(f"absolute reference needs an absolute path: {ref}")
        elif prefix in roots:
            root = roots[prefix]
            path = (root / value).resolve()
            if root not in path.parents:
                raise ValueError(f"code reference escapes {prefix}: {ref}")
        else:
            raise ValueError(f"unknown code reference root: {ref}")
        if not path.exists():
            raise ValueError(f"missing code reference: {path}")
        return str(path)

    @classmethod
    def load(cls, path=DEFAULT_SETTINGS, *, require_scaffold=True):
        source = Path(path).resolve(strict=True)
        data = json.loads(source.read_text(encoding="utf-8"))
        _verify_settings_fields(require_scaffold, data)
        _verify_target_roles(data)
        if "baseline_scaffold" in data and (
            not isinstance(data["baseline_scaffold"], str)
            or not data["baseline_scaffold"]
        ):
            raise ValueError("baseline_scaffold must be a path reference")
        return cls(source, data)

    def target_result(self, config):
        return {
            "metric": "official_score",
            "minimum": config.target_score,
            "require_all_open_cases": True,
            "description": self.data["target_result"]["description"],
        }

    def scaffold(self, config):
        return Path(self.resolve_reference(self.data["baseline_scaffold"], config))

    def resources(self, role, config):
        try:
            entry = self.data["roles"][role]
        except KeyError as exc:
            raise ValueError(f"no agent settings for role {role}") from exc
        selected = set(getattr(config, "selected_skills", ()))
        if not set(entry["skills"]).issubset(selected):
            raise ValueError(
                f"{role} role requests skills outside campaign selected_skills"
            )
        skills = []
        for rel in entry["skills"]:
            skills_root = Path(config.skills_checkout).resolve()
            path = (skills_root / rel).resolve()
            if (
                skills_root not in path.parents
                or path.name != "SKILL.md"
                or not path.is_file()
            ):
                raise ValueError(f"invalid skill path for {role}: {rel}")
            skills.append(str(path))
        references = [
            self.resolve_reference(ref, config) for ref in entry["code_references"]
        ]
        evidence = []
        for reference in references:
            path = Path(reference)
            if path.is_file():
                _read_reference_evidence(path, evidence, reference)
            else:
                evidence.append({"path": reference, "directory": True})
        return {
            "skills": skills,
            "code_references": references,
            "reference_evidence": evidence,
            "ideas_directory": self.data.get("ideas_directory"),
        }
