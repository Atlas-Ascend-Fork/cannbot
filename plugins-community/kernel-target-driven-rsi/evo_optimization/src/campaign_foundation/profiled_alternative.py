# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Submit a measured, source-pinned alternative to the normal CRC ranking loop."""

import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from cost_model.profile import file_digest
from .realization import SCHEMA, source_hashes
from .state import _digest


PROFILED_STAGES = {"math", "dataflow", "tiling"}


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path, document):
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")


def _profile_buffers(case):
    items = []
    for phase_index, phase in enumerate(case["phases"]):
        for group_index, group in enumerate(phase["groups"]):
            for buf in group["allocations"]:
                items.append(
                    {
                        "phase": phase_index,
                        "group": group_index,
                        "name": buf["name"],
                        "space": buf["space"],
                        "dtype": buf["dtype"],
                        "elements": buf["elements"],
                        "slots": group["slots"],
                    }
                )
    return items


class _ProfiledCandidate:
    def __init__(self, directory, manifest, operator, case_ids, default_stage):
        self.stage = manifest.get("stage", default_stage)
        if self.stage not in PROFILED_STAGES:
            raise ValueError("invalid stage for a profiled alternative")
        proposal = (directory / manifest["proposal"]).resolve(strict=True)
        self.source = (directory / manifest["source"]).resolve(strict=True)
        self.operator = operator
        self.source_checks = manifest["source_checks"]
        self.proposal = _read(proposal)
        if not self.proposal["cases"] or any(
            not case.get("phases") for case in self.proposal["cases"]
        ):
            raise ValueError("a profiled alternative needs explicit execution phases")
        names = [case["name"] for case in self.proposal["cases"]]
        if len(names) != len(set(names)) or (
            case_ids is not None and set(names) != set(case_ids)
        ):
            raise ValueError(
                "profiled alternative must cover the campaign cases exactly once"
            )
        self.pins = {"proposal": file_digest(proposal), "source": _digest(self.source)}
        if any(
            self.pins[key] != manifest[f"{key}_sha256"]
            for key in ("source", "proposal")
        ):
            raise ValueError(
                "profiled alternative source or proposal differs from its pinned input"
            )

    def implement(self, workspace, selected, contract, variant):
        if _digest(self.source) != self.pins["source"]:
            raise ValueError(
                "profiled alternative source changed before implementation"
            )
        if (
            variant["name"] != self.proposal["id"]
            or variant["cases"] != self.proposal["cases"]
        ):
            raise ValueError("selected plan differs from the profiled alternative")
        realization = {
            "schema": SCHEMA,
            "selected_contract_sha256": file_digest(selected),
            "plan": contract["plan"],
            "files_sha256": source_hashes(self.source, self.operator),
            "cases": [
                {
                    "name": case["name"],
                    "source_checks": self.source_checks,
                    "buffers": _profile_buffers(case),
                }
                for case in variant["cases"]
            ],
        }
        with TemporaryDirectory(dir=workspace.parent) as temp:
            root = Path(temp)
            candidate = root / "candidate"
            shutil.copytree(self.source, candidate)
            if _digest(candidate) != self.pins["source"]:
                raise ValueError("candidate source differs from the profiled source")
            if (workspace / "CONTRACT.md").is_file() and not (
                candidate / "CONTRACT.md"
            ).exists():
                shutil.copyfile(workspace / "CONTRACT.md", candidate / "CONTRACT.md")
            _write(candidate / "implementation.json", realization)
            previous = workspace.rename(root / "previous")
            try:
                candidate.rename(workspace)
            except OSError:
                previous.rename(workspace)
                raise


class ProfiledAlternative:

    def __init__(
        self, path, operator, *, case_ids=None, baseline_source=None, standalone=False
    ):
        path = Path(path)
        manifest = _read(path)
        if manifest.get("operator", operator) != operator:
            raise ValueError("profiled alternatives name a different operator")
        if (
            "case_ids" in manifest
            and case_ids is not None
            and manifest["case_ids"] != list(case_ids)
        ):
            raise ValueError("profiled manifest case IDs differ from the campaign")
        if "baseline_source_sha256" in manifest and (
            baseline_source is None
            or _digest(Path(baseline_source)) != manifest["baseline_source_sha256"]
        ):
            raise ValueError(
                "profiled manifest baseline differs from the campaign source"
            )
        stage = manifest.get("stage", "dataflow")
        if stage not in PROFILED_STAGES:
            raise ValueError("invalid stage for a profiled alternative")
        rows = manifest.get("alternatives", [manifest])
        candidates = [
            _ProfiledCandidate(
                path.parent, row, None if standalone else operator, case_ids, stage
            )
            for row in rows
        ]
        self.candidates = {
            candidate.proposal["id"]: candidate for candidate in candidates
        }
        if not candidates or len(self.candidates) != len(candidates):
            raise ValueError("supply at least one uniquely named profiled alternative")
        self.pins = {
            "manifest": file_digest(path),
            "alternatives": {
                key: candidate.pins for key, candidate in self.candidates.items()
            },
        }

    def role(self, name, workspace, extra):
        if name == "explore":
            stage = json.loads(extra)["stage"]
            ideas = [
                candidate.proposal
                for candidate in self.candidates.values()
                if candidate.stage == stage
            ]
            _write(workspace / "handoff.json", {"ideas": ideas})
        elif name == "contract":
            (workspace / "CONTRACT.md").write_text(
                "Preserve the sealed campaign tensor interface and numerical tolerances.\n",
                encoding="utf-8",
            )
        elif name == "implement":
            selected = workspace.parent / "crc-selected-contract.json"
            contract = _read(selected)
            (variant,) = contract["plan"]["variants"]
            self.candidates[variant["name"]].implement(
                workspace, selected, contract, variant
            )
        else:
            raise ValueError(f"unsupported profiled alternative role: {name}")
