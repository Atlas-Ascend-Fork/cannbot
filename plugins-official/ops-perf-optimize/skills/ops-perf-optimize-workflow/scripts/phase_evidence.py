# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# SPDX-License-Identifier: CANN-2.0

"""Reuse existing phase evidence without requiring a second, Markdown rendering."""

import json
from pathlib import Path

from prepare_case_sets import case_ids_from_collection, identity, inventory_csv
from validate_execution_identity import (
    dependency_paths,
    file_identity,
    read_json,
    validate_execution_identity,
)
from validate_schedule_contract import require, verify_ref


def has_text(value):
    return isinstance(value, str) and bool(value.strip())


def has_report(files, name):
    path = files.get(name)
    return bool(path and path.is_file() and has_text(path.read_text(encoding="utf-8")))


def check_compatibility(files, targets):
    if has_report(files, "source-compatibility.md"):
        return
    details = read_json(files["workspace-manifest.json"]).get("source_compatibility")
    require(
        isinstance(details, dict)
        and isinstance(details.get("target_socs"), list)
        and set(details["target_socs"]) == set(targets)
        and has_text(details.get("public_interface"))
        and has_text(details.get("shared_routes")),
        "need source-compatibility.md or workspace-manifest.json source_compatibility "
        "covering target_socs, public_interface and shared_routes",
    )


def _execution_dependencies(phase, execution, files, manifest, manifest_path):
    if manifest["configuration"].get("backend") == "cannbot_dsl":
        # The phase gate already revalidates this exact compilation and loading chain.
        require(
            execution == files.get("dsl-compile-evidence.json"),
            "functional checks differ from the phase DSL execution evidence",
        )
        return []
    if phase == "baseline":
        if "execution-identity.json" in files:
            require(
                execution == files["execution-identity.json"],
                "functional checks differ from the registered baseline identity",
            )
        return dependency_paths(validate_execution_identity(manifest_path, execution))

    from validate_implementation_conformance import verify_gate

    evidence = verify_gate(execution)["evidence_identity"]
    require(
        evidence["manifest"] == file_identity(manifest_path),
        "functional checks belong to another run manifest",
    )
    return [
        evidence[key]["path"] for key in ("contract", "result", "isolation_scope")
    ] + list(evidence["feature_evidence"])


_CONTROL_FILES = {
    "workspace-manifest.json",
    "preflight-report.json",
    "performance-targets.json",
    "execution-identity.json",
    "dsl-compile-evidence.json",
    "acceptance-run-manifest.json",
    "source-compatibility.md",
    "functional-acceptance.md",
    "final-functional-regression.md",
    "final-performance-comparison.md",
}


def _non_comparator_digests(files, manifest, data, baseline):
    """Exclude known input and control documents even if copied or renamed.

    Never exclude the complete runtime dependency closure. A runner can write
    both the loader observation and the actual checker results to the same log.
    """
    refs = [
        manifest.get("request"),
        *manifest["inputs"].values(),
        *manifest["collections"].values(),
        data["manifest"],
        data["execution"],
        data.get("execution_identity"),
        data.get("checker"),
    ]
    for collection in manifest["collections"].values():
        if isinstance(collection, dict) and collection.get("kind") == "directory":
            refs.append(file_identity(inventory_csv(Path(collection["path"]))))
    for item in baseline:
        if Path(item["path"]).name in _CONTROL_FILES:
            refs.append(item)
    refs.extend(file_identity(files[name]) for name in _CONTROL_FILES & files.keys())
    if "performance-targets.json" in files:
        refs.append(read_json(files["performance-targets.json"]).get("evidence"))
    if manifest["configuration"].get("backend") == "cannbot_dsl":
        for variant in read_json(files["dsl-compile-evidence.json"])["variants"]:
            refs.extend(
                variant[key]
                for key in ("compile_config", "runtime_evidence", "build_log")
            )
            refs.extend(variant.get("generated_sources", []))
            refs.extend(variant["built_artifacts"])
    for row in data["results"]:
        require(isinstance(row, dict), "expected a functional result object")
        refs.extend(row.get(key) for key in ("input", "golden", "output"))
    return {
        ref["sha256"]
        for ref in refs
        if isinstance(ref, dict) and has_text(ref.get("sha256"))
    }


def _load_functional_report(phase, files, note):
    report = files.get("acceptance-run-manifest.json")
    data = json.loads(report.read_bytes()) if report else None
    if isinstance(data, dict) and {"execution", "results"} <= data.keys():
        return data
    if phase != "integration":
        require(has_report(files, note), f"need {note} or acceptance-run-manifest.json")
    return None


def _validate_functional_inventory(data, phase, files, manifest, manifest_path, baseline):
    if phase == "integration":
        compiled = files.get("dsl-compile-evidence.json")
        if not compiled or data.get("execution") != file_identity(compiled):
            return None, None
    name = "functional_acceptance" if baseline else "functional_full"
    inventory = manifest["collections"].get(name)
    require(
        has_text(data.get("command"))
        and data.get("manifest") == file_identity(manifest_path)
        and data.get("collection") == name
        and inventory
        and identity(Path(inventory["path"]))["sha256"] == inventory["sha256"],
        f"functional checks require a command, matching manifest and frozen {name}",
    )
    return name, inventory


def _validate_functional_rows(data, inventory, manifest, files, baseline_refs):
    deps = {}
    ids = case_ids_from_collection(inventory)
    pending = {(soc, case) for soc in manifest["configuration"]["target_socs"] for case in ids}
    rows = data.get("results")
    require(pending and isinstance(rows, list), "functional results required")
    reserved = _non_comparator_digests(files, manifest, data, baseline_refs)
    for row in rows:
        key = (row.get("target_soc"), row.get("case_id"))
        require(
            all(map(has_text, key)) and key in pending and row.get("status") == "PASS",
            f"unexpected, duplicate or failed functional result: {key}",
        )
        pending.remove(key)
        raw = row.get("raw_evidence")
        require(
            isinstance(raw, dict)
            and has_text(raw.get("path"))
            and has_text(raw.get("sha256"))
            and raw["sha256"] not in reserved,
            f"missing or misattributed comparator evidence: {key}",
        )
        path = raw["path"]
        if path in deps:
            require(raw == {"path": path, "sha256": deps[path]}, f"conflicting log: {key}")
            continue
        raw_path = verify_ref(raw, deps)
        require(raw_path.stat().st_size, f"missing comparator evidence: {key}")
    require(not pending, "missing functional case or SoC coverage")
    return deps


def functional_dependencies(phase, files, manifest, manifest_path, baseline_refs=()):
    """An alternative registration for a complete, successful checker run."""
    baseline = phase == "baseline"
    note = "functional-acceptance.md" if baseline else "final-functional-regression.md"
    data = _load_functional_report(phase, files, note)
    if data is None:
        return []
    name, inventory = _validate_functional_inventory(
        data, phase, files, manifest, manifest_path, baseline
    )
    if inventory is None:
        return []
    deps = _validate_functional_rows(data, inventory, manifest, files, baseline_refs)
    execution = verify_ref(data.get("execution"), deps)
    extra = _execution_dependencies(phase, execution, files, manifest, manifest_path)
    return [inventory["path"], *deps, *extra]
