# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Source-bound implementation handoff; static checks do not certify runtime overlap."""

from pathlib import Path
import json

from cost_model.graph import DTYPE_BYTES, specialize
from cost_model.operations import allocation_bytes
from cost_model.plan import CasePlan
from cost_model.profile import file_digest

from .mechanisms import CPP_SUFFIXES, _code_lines
from .operator_identity import operator_source_dir


SCHEMA = "crc-implementation-realization-v1"
PROJECT_SUFFIXES = CPP_SUFFIXES | {".c", ".hh", ".hxx", ".cuh"}


def source_hashes(source, operator, *, dsl="ascend-c"):
    """Hash the CANN Bench operator subtree or the entire standalone source project."""
    root = Path(source).resolve()
    files = {}
    suffixes = PROJECT_SUFFIXES if operator is None else CPP_SUFFIXES
    if operator is None and dsl != "ascend-c":
        suffixes = suffixes | {".py"}
    directory = root if operator is None else operator_source_dir(root, operator)
    for path in sorted(directory.rglob("*")):
        if path.is_symlink():
            raise ValueError("implementation source must not contain symlinks")
        if path.is_file() and path.suffix in suffixes:
            files[path.relative_to(root).as_posix()] = file_digest(path)
    if not files:
        raise ValueError("implementation has no computational source")
    return files


def request(contract, contract_sha256, budget, *, standalone=False):
    locations = (
        "Use paths relative to the project root."
        if standalone
        else "Allocation/graph/synchronization checks belong in op_kernel. "
        "Tiling belongs in op_host for ACLNN or in op_kernel/op_plugin for direct launch."
    )
    return {
        "schema": SCHEMA,
        "selected_contract_sha256": contract_sha256,
        "plan": contract["plan"],
        "resource_budget": budget,
        "instructions": (
            "Write implementation.json after editing source. Include schema, selected_contract_sha256, "
            "the actually realized complete plan, files_sha256 for all computational source files, "
            "and cases (one per plan case). Each case needs name, buffers (name/dtype/elements/slots "
            "for every reserved allocation), and source_checks. You may omit only files unchanged "
            "from the sealed reference hashes. Include new files and changes inherited from earlier cycles. "
            "For explicit plans, include zero-based phase and group (aliases phase_index and group_index) "
            "and space for every allocation, including Cube local memories. "
            "Each check has kind, path and contains. "
            "contains must be a single executable-line substring with no newline characters; "
            "split multiline blocks into separate checks instead of embedding a whole block. "
            "For exp_fixed name the buffers input, output, scratch0 and (when present) scratch1; "
            "provide graph, tiling, allocation and synchronization checks pointing to executable C++ lines, "
            f"not comments. {locations} "
            "Do not claim graph_liveness reuse while retaining fixed scratch or queue storage. "
            "The usable UB limit already includes the capacity fraction. The validator rejects any "
            "realized plan/resource mismatch before device evaluation. Static evidence cannot prove runtime overlap."
        ),
    }


def _allocation_signatures(case):
    values = set()
    for phase_id, phase in enumerate(case.phases):
        for group_id, group in enumerate(phase.groups):
            for buf in group.allocations:
                values.add(
                    (
                        phase_id,
                        group_id,
                        buf.name,
                        buf.space,
                        buf.dtype,
                        buf.elements,
                        group.slots,
                    )
                )
    return values


def _buffer_index(buffer, key, case_name):
    alias = key + "_index"
    value = buffer.get(key, buffer.get(alias))
    alias_value = buffer.get(alias, value)
    valid = isinstance(value, int) and not isinstance(value, bool) and value >= 0
    same_index = isinstance(alias_value, int) and not isinstance(alias_value, bool) and alias_value == value
    if not valid or not same_index:
        raise ValueError(f"{case_name}: missing, invalid or conflicting {key} index")
    return value


def _validate_explicit_buffers(case, buffers):
    fields = ("phase", "group", "name", "space", "dtype", "elements", "slots")
    expected = _allocation_signatures(case)
    actual = set()
    for buffer in buffers:
        if not isinstance(buffer, dict) or any(
            type(buffer.get(key)) is not int for key in ("elements", "slots")
        ):
            raise ValueError(f"{case.name}: invalid explicit buffer indices or extents")
        normalized = dict(buffer)
        for key in ("phase", "group"):
            normalized[key] = _buffer_index(buffer, key, case.name)
        actual.add(tuple(normalized[key] for key in fields))
    if len(actual) != len(buffers) or actual != expected:
        raise ValueError(
            f"{case.name}: explicit buffer inventory differs from the selected plan"
        )


def _validate_graph_buffers(case, buffers, estimate, device):
    if not buffers or len({b["name"] for b in buffers}) != len(buffers):
        raise ValueError(f"{case.name}: enumerate each reserved UB buffer exactly once")
    peak = 0
    for buffer in buffers:
        if any(
            type(buffer.get(k)) is not int or buffer[k] <= 0
            for k in ("elements", "slots")
        ):
            raise ValueError(f"{case.name}: invalid reserved buffer extent")
        size = buffer["elements"] * DTYPE_BYTES[buffer["dtype"]]
        peak += allocation_bytes(size, device.ub_alignment_bytes) * buffer["slots"]
    if case.buffer_policy == "exp_fixed":
        typed = specialize(case.graph, case.case).types
        expected = {
            "input": (
                typed[next(iter(case.graph.inputs))].dtype,
                case.tile_elements,
                case.slots,
            ),
            "output": (
                typed[case.graph.outputs[0]].dtype,
                case.tile_elements,
                case.slots,
            ),
            **{
                f"scratch{i}": ("float32", case.tile_elements, case.slots)
                for i in range(case.fp32_scratch_buffers)
            },
        }
        actual = {b["name"]: (b["dtype"], b["elements"], b["slots"]) for b in buffers}
        if actual != expected:
            raise ValueError(
                f"{case.name}: fixed buffer inventory differs from the modeled allocations"
            )
    if peak != estimate.peak_ub_bytes or peak > device.ub_bytes:
        raise ValueError(
            f"{case.name}: reserved UB {peak} differs from modeled UB {estimate.peak_ub_bytes}"
        )


def _source_matches_manifest(
    relative, target, source_root, operator, suffixes, expected
):
    if (
        Path(relative).is_absolute()
        or ".." in Path(relative).parts
        or (
            not target.is_relative_to(
                source_root if operator is None else source_root / "csrc/ops"
            )
        )
    ):
        return False
    if (
        target.suffix not in suffixes
        or not target.is_file()
        or (source_root / relative).is_symlink()
    ):
        return False
    return file_digest(target) == expected


def _has_source_evidence(relative, hashes, operator, locations, token, code):
    if relative not in hashes or (
        operator is not None
        and (not any((location in relative for location in locations)))
    ):
        return False
    if not isinstance(token, str) or len(token.strip()) < 8 or "\n" in token:
        return False
    return any((token.strip() in line for line in code.get(Path(relative), [])))


def _verify_source_manifest(source, operator, document, reference_hashes=None):
    hashes = source_hashes(source, operator)
    declared = document.get("files_sha256")
    if not isinstance(declared, dict):
        raise ValueError("implementation source hashes differ from realization")
    declared = {**(reference_hashes or {}), **declared}
    if not hashes.keys() <= declared.keys():
        raise ValueError("implementation source hashes differ from realization")
    # Shared dispatch/runtime helpers are legitimate computational inputs too.
    # Require the complete operator inventory, and verify any additional C/C++
    # files under csrc/ops rather than rejecting a more complete manifest.
    source_root = Path(source).resolve()
    suffixes = PROJECT_SUFFIXES if operator is None else CPP_SUFFIXES
    for relative, expected in declared.items():
        target = (source_root / relative).resolve()
        if not _source_matches_manifest(
            relative, target, source_root, operator, suffixes, expected
        ):
            raise ValueError(
                f"implementation source hashes differ from realization: {relative}"
            )
    hashes = declared
    return source_root, suffixes, hashes


def _verify_case_realizations(
    plan, estimates, by_name, model, direct_launch, hashes, operator, code
):
    for case, estimate in zip(plan.cases, estimates.cases, strict=True):
        row = by_name[case.name]
        buffers = row.get("buffers", [])
        if isinstance(case, CasePlan):
            _validate_explicit_buffers(case, buffers)
        else:
            _validate_graph_buffers(case, buffers, estimate, model.profile.device)
        checks = row.get("source_checks", [])
        if {c.get("kind") for c in checks} != {
            "graph",
            "tiling",
            "allocation",
            "synchronization",
        }:
            raise ValueError(
                f"{case.name}: graph, tiling, allocation and synchronization source checks required"
            )
        for check in checks:
            relative, token = check.get("path"), check.get("contains")
            if isinstance(relative, str):
                relative = Path(relative).as_posix()
            locations = ("/op_kernel/",)
            if check["kind"] == "tiling":
                locations = (
                    ("/op_kernel/", "/op_plugin/") if direct_launch else ("/op_host/",)
                )
            if not _has_source_evidence(
                relative, hashes, operator, locations, token, code
            ):
                raise ValueError(
                    f"{case.name}: realization check lacks executable source evidence: {check}"
                )


def _realized_cases(document, plan):
    rows = document.get("cases", [])
    by_name = {row["name"]: row for row in rows}
    if len(rows) != len(plan.cases) or set(by_name) != {c.name for c in plan.cases}:
        raise ValueError("implementation realization must cover every case exactly")
    return by_name


def validate(
    source, operator, contract, contract_sha256, model, identity, *, reference_hashes=None
):
    from .staged_plans import plan_from_contract

    path = Path(source) / "implementation.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError("implementation realization must be a JSON object")
    if (
        document.get("schema") != SCHEMA
        or document.get("selected_contract_sha256") != contract_sha256
    ):
        raise ValueError("implementation realization has a different selected contract")
    if document.get("plan") != contract["plan"]:
        raise ValueError(
            "realized plan differs from the selected plan; reprice it before evaluation"
        )
    source_root, suffixes, hashes = _verify_source_manifest(
        source, operator, document, reference_hashes
    )
    plan = plan_from_contract(contract, identity)
    estimates = model.evaluate_plans(
        (plan,), device_id=identity.identity["soc"]
    ).variants[0]
    if estimates.score_ns is None:
        raise ValueError("realized plan lacks a complete CostModel estimate")
    by_name = _realized_cases(document, plan)
    code = dict(
        _code_lines(
            source, directory="." if operator is None else "csrc/ops", suffixes=suffixes
        )
    )
    direct_launch = (
        operator is not None
        and not (operator_source_dir(source_root, operator) / "op_host").exists()
    )
    _verify_case_realizations(
        plan, estimates, by_name, model, direct_launch, hashes, operator, code
    )
    return {
        "path": str(path),
        "sha256": file_digest(path),
        "source_files": hashes,
        "cases": [
            dict(name=c.name, peak_ub_bytes=e.peak_ub_bytes)
            for c, e in zip(plan.cases, estimates.cases)
        ],
        "validation": (
            "source-bound plan, reserved memory and executable-line "
            "checks; runtime schedule requires profiling"
        ),
    }
