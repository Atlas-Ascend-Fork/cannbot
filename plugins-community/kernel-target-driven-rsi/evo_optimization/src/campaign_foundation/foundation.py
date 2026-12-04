# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Sealed foundation handoff and isolated computational-path preparation."""

import hashlib
import json
import shutil
from pathlib import Path

from .operator_identity import operator_source_dir
from .state import _digest


def _has_complete_operator_source(paths, source):
    if (
        not any(("/op_kernel/" in p for p in paths))
        or not any(("/op_host/" in p for p in paths))
        or (not any(("/op_api/" in p for p in paths)))
    ):
        return False
    return not any((not (source / p).is_file() for p in paths))


def computational_files(source, operator):
    source = Path(source)
    root = operator_source_dir(source, operator)
    manifest = root / "foundation_files.json"
    if manifest.is_file():
        declared = json.loads(manifest.read_text(encoding="utf-8"))
        if not isinstance(declared, dict) or not isinstance(
            declared.get("regenerated_files"), list
        ):
            raise ValueError("invalid foundation source manifest")
        paths = declared["regenerated_files"]
        if (
            any(not isinstance(p, str) for p in paths)
            or len(paths) != len(set(paths))
            or any(
                not isinstance(p, str)
                or not p
                or Path(p).is_absolute()
                or ".." in Path(p).parts
                or not (source / p).is_file()
                or root not in (source / p).resolve().parents
                for p in paths
            )
        ):
            raise ValueError("foundation source manifest names invalid files")
        paths = sorted(Path(p).as_posix() for p in paths)
    else:
        kernel = sorted(
            p.relative_to(source).as_posix()
            for p in (root / "op_kernel").rglob("*")
            if p.is_file()
        )
        host = sorted(
            p.relative_to(source).as_posix()
            for p in (root / "op_host").glob("*.cpp")
            if "tiling" in p.stem.lower()
        )
        api = sorted(
            p.relative_to(source).as_posix()
            for p in (root / "op_api").glob("*.cpp")
            if not p.stem.lower().startswith("aclnn_")
        )
        paths = kernel + host + api
    if not _has_complete_operator_source(paths, source):
        raise ValueError("foundation scaffold lacks complete computational path")
    return paths


def sealed_contract(config):
    task = Path(config.bench_checkout) / "tasks" / config.rel_path
    files = {}
    for name in ("proto.yaml", "cases.yaml", "cases.csv", "golden.py", "desc.md"):
        raw = (task / name).read_bytes()
        if hashlib.sha256(raw).hexdigest() != config.task_hashes[name]:
            raise ValueError(f"sealed contract changed: {name}")
        files[name] = raw.decode("utf-8")
    return {
        "operator": config.operator,
        "case_ids": config.case_ids,
        "task_files": files,
        "task_hashes": config.task_hashes,
        "soc": config.soc,
        "cann": config.cann_version,
    }


def _is_identity_shortcut(summary):
    if "identity" not in summary:
        return False
    return ("omit" in summary or "skip" in summary) and (
        not any(
            (
                word in summary
                for word in ("dataflow", "algorithm", "organization", "shape-aware")
            )
        )
    )


def _canonical_foundation_change(decision):
    change_type = decision.get("change_type")
    allowed_types = (
        "algorithm",
        "dataflow",
        "kernel_organization",
        "shape_aware_host_tiling",
    )
    if change_type not in allowed_types:
        description = str(change_type or "").lower()
        if "dataflow" in description or "buffer lifetime" in description:
            canonical = "dataflow"
        elif "organization" in description:
            canonical = "kernel_organization"
        elif "tiling" in description:
            canonical = "shape_aware_host_tiling"
        elif "algorithm" in description:
            canonical = "algorithm"
        else:
            raise ValueError("foundation decision needs a supported change_type")
        decision = {
            **decision,
            "change_type_detail": change_type,
            "change_type": canonical,
        }
    return decision


def _validate_foundation_files(decision):
    files = decision.get("affected_computational_files")
    if (
        not isinstance(files, list)
        or not files
        or any(not isinstance(p, str) or not p for p in files)
    ):
        raise ValueError("foundation decision needs affected computational files")
    classes = decision.get("affected_case_classes")
    if not isinstance(classes, list) or not classes:
        raise ValueError("foundation decision needs affected case classes")
    if any(
        not decision.get(k)
        for k in ("host_tiling_changes", "kernel_changes", "launch_changes")
    ):
        raise ValueError("foundation decision lacks complete path plan")
    summary = decision.get("architectural_change", "").lower()
    if _is_identity_shortcut(summary):
        raise ValueError("identity-attribute arithmetic shortcut is local")


def _validate_exploratory_effects(decision, priority_cases):
    if decision.get("evidence_status") != "inference":
        raise ValueError("exploratory foundation must label its mechanism as inference")
    for key in ("measurement_limitations", "novelty_against_prior"):
        value = decision.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"exploratory foundation requires {key}")
    effects = decision.get("predicted_case_effects")
    if not isinstance(effects, (str, dict)) or not effects:
        raise ValueError("exploratory foundation requires predicted_case_effects")
    effects_text = (
        json.dumps(effects).lower() if isinstance(effects, dict) else effects.lower()
    )
    if priority_cases and not all(
        case_id.lower() in effects_text for case_id in priority_cases
    ):
        raise ValueError(
            "exploratory foundation must predict effects for priority cases"
        )


def validate_architecture(
    decision, parent_id, *, foundation_only=False, exploratory=False, priority_cases=()
):
    if not isinstance(decision, dict) or decision.get("parent_candidate") != parent_id:
        raise ValueError("architecture parent mismatch")
    kind = decision.get("kind")
    if kind not in ("local", "foundation", "no_go"):
        raise ValueError("architecture kind must be local, foundation, or no_go")
    if kind == "no_go":
        if (
            not isinstance(decision.get("reason"), str)
            or not decision["reason"].strip()
        ):
            raise ValueError("no_go requires a reason")
        return decision
    if kind == "local" and foundation_only:
        if not (decision.get("reason") or decision.get("architectural_change")):
            raise ValueError("local decision requires a description")
        return decision
    common = (
        "architectural_change",
        "affected_case_classes",
        "expected_mechanism",
        "risks",
        "falsification_condition",
        "supporting_evidence",
    )
    if any(not decision.get(k) for k in common):
        raise ValueError("incomplete architecture decision")
    if kind == "foundation":
        decision = _canonical_foundation_change(decision)
        _validate_foundation_files(decision)
        if exploratory:
            _validate_exploratory_effects(decision, priority_cases)
    return decision


def prepare_fresh_source(parent, destination, operator):
    """Copy only the fixed scaffold; remove every computational file before agent entry."""
    parent, destination = Path(parent), Path(destination)
    paths = computational_files(parent, operator)
    if destination.exists():
        raise FileExistsError(destination)
    shutil.copytree(parent, destination)
    # Prior implementation notes are not part of the sealed task or build scaffold.
    for note in ("IMPLEMENTATION.md", "CONTRACT.md", "handoff.json"):
        (destination / note).unlink(missing_ok=True)
    fixed = {}
    for p in paths:
        (destination / p).unlink()
    for p in destination.rglob("*"):
        if p.is_file():
            fixed[p.relative_to(destination).as_posix()] = hashlib.sha256(
                p.read_bytes()
            ).hexdigest()
    return {"regenerated_files": paths, "fixed_sha256": fixed}


def verify_generated(source, boundary):
    source = Path(source)
    for p in boundary["regenerated_files"]:
        if not (source / p).is_file() or not (source / p).read_bytes():
            raise ValueError(f"foundation agent omitted {p}")
    for p, digest in boundary["fixed_sha256"].items():
        if p == "handoff.json":
            # Earlier local snapshots included this agent artifact. It is never build scaffold.
            continue
        if (
            not (source / p).is_file()
            or hashlib.sha256((source / p).read_bytes()).hexdigest() != digest
        ):
            raise ValueError(f"foundation agent changed fixed scaffold: {p}")
    if (source / "handoff.json").exists():
        raise ValueError("foundation handoff artifact must be removed before snapshot")
    expected = (set(boundary["fixed_sha256"]) - {"handoff.json"}) | set(
        boundary["regenerated_files"]
    )
    actual = {
        p.relative_to(source).as_posix() for p in source.rglob("*") if p.is_file()
    }
    if actual != expected:
        raise ValueError("foundation agent changed file boundary")
    return _digest(source)
