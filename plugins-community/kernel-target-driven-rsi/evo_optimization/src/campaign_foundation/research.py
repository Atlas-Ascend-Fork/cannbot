# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Pinned, read-only KernelMax diagnostics for a passing operator snapshot."""

import hashlib
import json
import subprocess
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from campaign_foundation.executables import git_output

from .operator_identity import operator_source_dir
from .report import validate_success_report
from .state import _digest


def _matches_research_target(research, target, family_soc):
    if (
        target.get("soc_version") != research.exact_soc
        or target.get("device_track") != family_soc
    ):
        return False
    return not (
        target.get("resolution") != "exact"
        or target.get("profile_sha256") != research.profile_sha256
    )


@dataclass(frozen=True)
class ResearchConfig:
    checkout: str
    commit: str
    exact_soc: str
    profile_sha256: str
    role_skills: dict[str, list[str]]

    @classmethod
    def load(cls, path):
        return cls(**json.loads(Path(path).read_text(encoding="utf-8")))

    def verify(self, family_soc: str):
        root = self._verify_research_checkout()
        self._verify_role_skills(root)
        command = [
            sys.executable,
            "-B",
            str(root / "tools/target_resolver.py"),
            "--identity",
            self.exact_soc,
            "--require-exact",
        ]
        result = subprocess.run(
            command, cwd=root, capture_output=True, text=True, timeout=30
        )
        if result.returncode:
            raise ValueError(
                f"research target resolver failed: {result.stderr.strip()}"
            )
        target = json.loads(result.stdout)["resolved_target"]
        if not _matches_research_target(self, target, family_soc):
            raise ValueError("research target resolver identity differs from campaign")
        return target

    def _verify_research_checkout(self):
        root = Path(self.checkout).resolve(strict=True)
        actual = git_output(root, "rev-parse", "HEAD")
        if actual != self.commit:
            raise ValueError("research bundle revision mismatch")
        dirty = git_output(root, "status", "--porcelain", "--untracked-files=no")
        if dirty:
            raise ValueError("research bundle has tracked edits")
        if not self.exact_soc or len(self.profile_sha256) != 64:
            raise ValueError("research exact target and profile hash are required")
        for rel in (
            "tools/target_resolver.py",
            "tools/invariants/run_all.py",
            f"shared/hardware/intrinsic-support-matrix/{self.exact_soc}.json",
        ):
            path = (root / rel).resolve()
            if root not in path.parents or not path.is_file():
                raise ValueError(f"missing research tool or profile: {rel}")
        profile = (
            root / "shared/hardware/intrinsic-support-matrix" / f"{self.exact_soc}.json"
        )
        if hashlib.sha256(profile.read_bytes()).hexdigest() != self.profile_sha256:
            raise ValueError("research target profile changed")
        return root

    def _verify_role_skills(self, root):
        allowed_roles = {
            "performance",
            "hypothesis",
            "architecture",
            "candidate",
            "foundation",
            "diagnosis",
        }
        if not self.role_skills or not set(self.role_skills).issubset(allowed_roles):
            raise ValueError("invalid research role skill map")
        for skills in self.role_skills.values():
            if not isinstance(skills, list) or len(skills) != len(set(skills)):
                raise ValueError("research skill paths must be unique lists")
            for rel in skills:
                path = (root / rel).resolve()
                if (
                    root not in path.parents
                    or not path.is_file()
                    or path.name != "SKILL.md"
                ):
                    raise ValueError(f"invalid research skill: {rel}")


def _run_static_diagnostics(config, op_dir):
    root = Path(config.checkout).resolve()
    command = [
        sys.executable,
        "-B",
        str(root / "tools/invariants/run_all.py"),
        str(op_dir),
        "--soc-version",
        config.exact_soc,
    ]
    result = subprocess.run(
        command, cwd=root, capture_output=True, text=True, timeout=120
    )
    if result.returncode not in (0, 1, 2):
        raise RuntimeError(f"research static analysis failed: {result.stderr.strip()}")
    static = json.loads(result.stdout)
    if static.get("resolved_target", {}).get("soc_version") != config.exact_soc:
        raise ValueError("research static analysis used a different target")
    return root, static, result


def collect(campaign, candidate_id: str, config: ResearchConfig):
    """Run static diagnostics without changing score, source, or installation."""
    campaign.config.verify_sources()
    target = config.verify(campaign.config.soc)
    row = next((c for c in campaign.candidates() if c["id"] == candidate_id), None)
    if not row or row["state"] != "succeeded" or not row["report"]:
        raise ValueError("research requires a passing full-suite candidate")
    source = Path(row["snapshot"]).resolve(strict=True)
    if _digest(source) != row["sha256"]:
        raise ValueError("research source snapshot hash mismatch")
    report = Path(row["report"]).resolve(strict=True)
    if validate_success_report(report, campaign.config) != row["score"]:
        raise ValueError("research official score differs from campaign state")
    hardware = campaign.root / "hardware" / f"{candidate_id}.json"
    if hardware.exists():
        actual_device = json.loads(hardware.read_text()).get("device_name")
        if actual_device and actual_device != config.exact_soc:
            raise ValueError("research exact target differs from measured device")
    op_dir = operator_source_dir(source, campaign.config.operator)
    if not op_dir.is_dir():
        raise ValueError("research collector requires an operator source directory")
    root, static, result = _run_static_diagnostics(config, op_dir)
    output = campaign.root / "research" / candidate_id / uuid.uuid4().hex
    output.mkdir(parents=True)
    static_file = output / "invariants.json"
    static_file.write_text(json.dumps(static, indent=2))
    (output / "stderr.txt").write_text(result.stderr)
    evidence = {
        "at": datetime.now(timezone.utc).isoformat(),
        "candidate": candidate_id,
        "campaign_id": campaign.config.campaign_id,
        "bench_commit": campaign.config.bench_commit,
        "source_sha256": row["sha256"],
        "official_report": str(report),
        "official_report_sha256": hashlib.sha256(report.read_bytes()).hexdigest(),
        "official_score": row["score"],
        "research_checkout": str(root),
        "research_commit": config.commit,
        "exact_soc": config.exact_soc,
        "profile_sha256": config.profile_sha256,
        "target": target,
        "role_skills": config.role_skills,
        "static_summary": static["summary"],
        "static_exit_code": result.returncode,
        "static_report": str(static_file),
        "static_report_sha256": hashlib.sha256(static_file.read_bytes()).hexdigest(),
        "interpretation": "Static advisory only; CANN Bench remains the correctness and score gate.",
    }
    path = output / "research.json"
    path.write_text(json.dumps(evidence, indent=2))
    return path
