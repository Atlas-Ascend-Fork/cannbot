# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Pinned reusable-idea catalog and deterministic concrete-action admission."""

import hashlib
import json
import re
from pathlib import Path, PurePosixPath

from .mechanisms import CPP_SUFFIXES, split_source_checks, ub_budget
from .operator_identity import operator_source_dir

SEARCH_AXES = {
    "tiling": {
        "decisions": ("tile_size", "core_count", "partition", "tail"),
        "instruction": (
            "Change work partitioning, tile size, active "
            "cores or tail policy. Preserve the arithmetic "
            "and dataflow."
        ),
        "foundation_types": ("shape_aware_host_tiling",),
    },
    "dataflow": {
        "decisions": (
            "copy",
            "layout",
            "buffering",
            "pipeline",
            "synchronization",
            "kernel_organization",
        ),
        "instruction": "Change data movement, layout, buffer lifetimes or scheduling. Preserve the arithmetic.",
        "foundation_types": ("dataflow", "kernel_organization"),
    },
    "math": {
        "decisions": ("algorithm", "expression", "precision", "specialization"),
        "instruction": (
            "Change the computation or its specialization. "
            "Check operation order, rounding and special "
            "values against the sealed contract."
        ),
        "foundation_types": ("algorithm",),
    },
}
DECISIONS = {
    decision for axis in SEARCH_AXES.values() for decision in axis["decisions"]
}
DECISION_ALIASES = {
    "tile_elements": "tile_size",
    "tile_length": "tile_size",
    "ub_factor": "tile_size",
    "block_dim": "core_count",
    "active_cores": "core_count",
    "core_limit": "core_count",
    "double_buffer": "buffering",
    "dma_copy": "copy",
    "copy_api": "copy",
}
VALUE_ALIASES = {"ping_pong": "double_buffer", "double_buffering": "double_buffer"}
DISPATCH_ALIASES = {
    "element_size_bytes": "input_element_bytes",
    "input_element_size_bytes": "input_element_bytes",
}


def _hash(value):
    return hashlib.sha256(
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()


def _symbol(value):
    value = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", value.strip())
    return re.sub(r"[\s_-]+", "_", value.casefold())


def _decision(value):
    name = _symbol(value)
    return DECISION_ALIASES.get(name, name)


def _axis_for(decision):
    return next(
        (name for name, axis in SEARCH_AXES.items() if decision in axis["decisions"]),
        None,
    )


def _setting(value, decision):
    if type(value) in (int, bool):
        return value
    if isinstance(value, str) and re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9 _-]{0,99}", value.strip()
    ):
        name = _symbol(value)
        return VALUE_ALIASES.get(name, name) if decision == "buffering" else name
    raise ValueError("semantic settings must be integers, booleans or symbolic names")


def _configuration(value, decision):
    if not isinstance(value, dict):
        return _setting(value, decision)
    settings = {}
    for key, item in value.items():
        if not isinstance(key, str) or not re.fullmatch(
            r"[A-Za-z][A-Za-z0-9 _-]{0,99}", key
        ):
            raise ValueError("configuration keys must be symbolic names")
        name = _decision(key)
        if name in settings:
            raise ValueError(f"duplicate semantic setting {name}")
        settings[name] = _setting(item, name)
    if not settings:
        raise ValueError("semantic configuration must contain settings")
    return settings


def normalize_change(change, axis):
    required = {"decision", "from", "to"}
    if (
        not isinstance(change, dict)
        or not required <= change.keys()
        or change.keys() - required - {"when"}
    ):
        raise ValueError("semantic change requires decision, from and to")
    decision = change["decision"]
    if (
        not isinstance(decision, str)
        or _decision(decision) not in SEARCH_AXES[axis]["decisions"]
    ):
        raise ValueError(f"semantic decision is outside the assigned {axis} axis")
    decision = _decision(decision)
    before, after = (
        _configuration(change["from"], decision),
        _configuration(change["to"], decision),
    )
    if type(before) is not type(after) or _hash(before) == _hash(after):
        raise ValueError("semantic change needs different settings of the same type")
    if isinstance(before, dict) and (
        before.keys() != after.keys()
        or any(type(before[key]) is not type(after[key]) for key in before)
    ):
        raise ValueError("semantic configuration must keep the same typed keys")
    if isinstance(before, dict):
        changed = [key for key in before if before[key] != after[key]]
        before, after = (
            {key: settings[key] for key in changed} for settings in (before, after)
        )
        if changed == [decision]:
            before, after = before[decision], after[decision]
    normalized = {"decision": decision, "from": before, "to": after}
    if "when" in change:
        if not isinstance(change["when"], dict):
            raise ValueError(
                "semantic applicability requires a map of dispatch conditions"
            )
        conditions = _configuration(change["when"], decision)
        dispatch = {}
        for name, value in conditions.items():
            key = DISPATCH_ALIASES.get(name, name)
            if key in dispatch:
                raise ValueError(f"duplicate dispatch condition {key}")
            dispatch[key] = value
        normalized["when"] = dispatch
    return normalized


def _identity_change(change):
    after = change["to"]
    if isinstance(after, dict) and set(after) in (
        {"transfer_tile_elements"},
        {"compute_chunk_elements"},
    ):
        return {**change, "decision": "tile_size"}
    return change


def semantic_key(action):
    """Recover a canonical key from a structured action or a recognized old decision."""
    change = action.get("change")
    if not isinstance(change, dict):
        return None
    if "decision" in change:
        axis = (
            _axis_for(_decision(change["decision"]))
            if isinstance(change["decision"], str)
            else None
        )
        if axis is None:
            return None
        try:
            change = normalize_change(change, axis)
        except ValueError:
            return None
        return _hash(_identity_change(change))
    path = change.get("path")
    if not isinstance(path, str):
        return None
    decision = _decision(path.rsplit(".", 1)[-1])
    if decision in ("tile", "tiling"):
        decision = "tile_size"
    if decision not in DECISIONS:
        return None
    axis = _axis_for(decision)
    try:
        return _hash(
            normalize_change(
                {"decision": decision, "from": change["from"], "to": change["to"]}, axis
            )
        )
    except (KeyError, ValueError):
        return None


def _is_valid_source_check(path, root, source, literal, check):
    if not isinstance(path, str) or "\\" in path:
        return False
    if PurePosixPath(path).is_absolute() or ".." in PurePosixPath(path).parts:
        return False
    if (
        Path(path).suffix not in CPP_SUFFIXES
        or root not in (source / path).resolve().parents
    ):
        return False
    if not isinstance(literal, str) or not 0 < len(literal.strip()) <= 256:
        return False
    if "\n" in literal or "\r" in literal:
        return False
    return isinstance(check["present"], bool)


def _source_checks(raw, parent, operator, *, field):
    if not isinstance(raw, list):
        raise ValueError(f"{field} must be a list")
    source = Path(parent["snapshot"]).resolve()
    root = operator_source_dir(source, operator)
    for check in raw:
        if not isinstance(check, dict) or set(check) != {"path", "contains", "present"}:
            raise ValueError("source check requires path, contains and present")
        path, literal = (check["path"], check["contains"])
        if not _is_valid_source_check(path, root, source, literal, check):
            raise ValueError(
                "source check needs an operator-relative file and a single code fragment"
            )
    return raw


def catalog_revision(directory):
    root = Path(directory)
    families = {
        path.stem: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.glob("*.md"))
        if path.name not in ("README.md", "DESIGN.md")
    }
    if not families:
        raise ValueError("ideas catalog has no family files")
    return _hash(families), set(families)


def _catalog_section(sections, *names):
    for name in names:
        for heading, lines in sections.items():
            if name not in heading:
                continue
            value = " ".join(" ".join(lines).split())
            if value:
                return value[:2500]
    return ""


def _catalog_headings(content):
    sections = {}
    key = "overview"
    for line in content.splitlines():
        match = re.match(r"^\*\*([^*]+)\.\*\*\s*(.*)$|^#{1,3}\s+(.+)$", line)
        if match:
            key = (match.group(1) or match.group(3)).strip().casefold()
            sections.setdefault(key, [])
            if match.group(2):
                sections[key].append(match.group(2))
        else:
            sections.setdefault(key, []).append(line)
    return sections


def catalog_records(directory):
    """Extract controller-owned guidance from the pinned family files."""
    root = Path(directory)
    revision, families = catalog_revision(root)
    records = []
    for family in sorted(families):
        path = root / f"{family}.md"
        content = path.read_text(encoding="utf-8")
        sections = _catalog_headings(content)

        records.append(
            {
                "family_id": family,
                "source": str(path.resolve()),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "mechanism": _catalog_section(sections, "mechanism"),
                "possible_actions": _catalog_section(
                    sections,
                    "possible actions",
                    "strategy choices",
                    "scope and admission",
                ),
                "prerequisites_and_risks": _catalog_section(
                    sections, "prerequisites", "preconditions", "lifetime and capacity"
                ),
                "falsification": _catalog_section(
                    sections, "falsification", "verification"
                ),
            }
        )
    return revision, records


def _is_valid_field_change(change):
    if not isinstance(change, dict) or set(change) != {"path", "from", "to"}:
        return False
    if not isinstance(change["path"], str) or not change["path"].strip():
        return False
    return not (
        change["from"] == change["to"] or type(change["from"]) is not type(change["to"])
    )


def _is_catalog_value(value):
    if type(value) not in (int, str, bool):
        return False
    return not (isinstance(value, str) and (not value or len(value) > 100))


def _verify_action_bindings(axis, config, parent, raw, families, revision):
    bindings = {
        "schema_version": 2 if axis else 1,
        "operator": config.operator,
        "contract_sha256": config.task_hashes["proto.yaml"],
        "bench_commit": config.bench_commit,
        "soc": config.soc,
        "cann_version": config.cann_version,
        "parent_candidate": parent["id"],
        "parent_source_sha256": parent["sha256"],
    }
    for key, value in bindings.items():
        if raw.get(key) != value:
            raise ValueError(f"action {key} differs from pinned campaign")
    family = raw.get("family_id")
    if family not in families and family != "custom":
        raise ValueError("action family is not in pinned catalog")
    if raw.get("catalog_revision") != revision:
        raise ValueError("action catalog revision differs from pin")
    scope = raw.get("scope")
    if scope not in ("local", "foundation"):
        raise ValueError("action scope must be local or foundation")
    return scope


def _normalize_axis_change(axis, scope, parent, config, raw, change):
    change = normalize_change(change, axis)
    if (
        scope == "local"
        and isinstance(change["to"], dict)
        and any(key in DECISIONS and _axis_for(key) != axis for key in change["to"])
    ):
        raise ValueError(
            f"local action changes decisions outside the assigned {axis} axis"
        )
    checks = _source_checks(
        raw.get("source_checks"), parent, config.operator, field="source_checks"
    )
    invariants = _source_checks(
        raw.get("source_invariants", []),
        parent,
        config.operator,
        field="source_invariants",
    )
    changes, retained = split_source_checks(Path(parent["snapshot"]), checks)
    if retained and "source_invariants" in raw:
        raise ValueError(
            f"source_checks must change parent code; move retained {retained[0]['contains']!r} to source_invariants"
        )
    if not changes:
        raise ValueError("semantic action needs at least one source transition")
    mismatched, _ = split_source_checks(Path(parent["snapshot"]), invariants)
    if mismatched:
        raise ValueError(
            f"source invariant does not match parent: {mismatched[0]['contains']!r}"
        )
    raw = {
        **raw,
        "source_checks": changes,
        "source_invariants": invariants + retained,
    }
    return raw, change


def _normalize_action_change(axis, scope, parent, config, cases, raw):
    change = raw.get("change")
    if axis:
        raw, change = _normalize_axis_change(axis, scope, parent, config, raw, change)
    elif not _is_valid_field_change(change):
        raise ValueError("action needs one typed semantic change")
    if not axis:
        value = change["to"]
        if not _is_catalog_value(value):
            raise ValueError("action change needs one source-checkable scalar value")
        change = {**change, "path": change["path"].strip().casefold()}
    try:
        _hash(change)
    except (TypeError, ValueError) as exc:
        raise ValueError("action change must be JSON serializable") from exc
    if (
        not isinstance(cases, list)
        or not cases
        or any(case not in config.case_ids for case in cases)
    ):
        raise ValueError("action case IDs differ from pinned open cases")
    return raw, change


def _source_precondition(check, parent, valid, detail):
    # A check must name a concrete computational file and literal text.
    # Agent-supplied "observed" is deliberately ignored.
    rel = check.get("path")
    literal = check.get("contains")
    observed = None
    valid = (
        valid
        and isinstance(check["expected"], bool)
        and isinstance(rel, str)
        and rel.startswith("csrc/ops/")
        and ".." not in Path(rel).parts
        and isinstance(literal, str)
        and 0 < len(literal) <= 256
        and bool(parent.get("snapshot"))
    )
    if valid:
        source = Path(parent["snapshot"]).resolve()
        file = (source / rel).resolve()
        if file.is_relative_to(source) and file.is_file():
            try:
                observed = literal in file.read_text(encoding="utf-8")
                detail = {"source_file": rel}
            except UnicodeError:
                pass
        else:
            valid = False
    return valid, observed, detail


def _hardware_precondition(check, hardware, valid):
    valid = (
        valid
        and isinstance(check["expected"], bool)
        and ub_budget(check.get("ub_plan"), 1) is not None
    )
    capacity = (hardware or {}).get("ub_capacity_bytes")
    detail = ub_budget(check.get("ub_plan"), capacity)
    observed = detail["fits"] if detail else None
    return valid, observed, detail


def _resolve_action_preconditions(raw, parent, config, hardware):
    checks = raw.get("preconditions", [])
    if not isinstance(checks, list) or any(
        not isinstance(c, dict)
        or not isinstance(c.get("name"), str)
        or not c["name"]
        or not isinstance(c.get("kind"), str)
        for c in checks
    ):
        raise ValueError("action preconditions need named controller checks")
    observed_values = {
        "parent_source_sha256": parent["sha256"],
        "bench_commit": config.bench_commit,
        "soc": config.soc,
        "cann_version": config.cann_version,
        "contract_sha256": config.task_hashes["proto.yaml"],
    }
    resolved = []
    for check in checks:
        kind = check["kind"]
        detail = None
        valid = "expected" in check
        if kind == "source_property":
            valid, observed, detail = _source_precondition(check, parent, valid, detail)
        elif kind == "hardware_check":
            valid, observed, detail = _hardware_precondition(check, hardware, valid)
        else:
            valid = valid and kind in observed_values
            observed = observed_values.get(kind)
        status = (
            "invalid"
            if not valid
            else "unresolved"
            if observed is None
            else "passed"
            if type(check["expected"]) is type(observed)
            and check["expected"] == observed
            else "failed"
        )
        resolved.append(
            {
                **check,
                "observed": observed,
                "status": status,
                "controller_evidence": detail,
            }
        )
    return resolved


def _build_action_identity(
    config, scope, change, cases, parent, axis, measurement_protocol, resolved, raw
):
    identity = {
        "operator": config.operator,
        "contract_sha256": config.task_hashes["proto.yaml"],
        "bench_commit": config.bench_commit,
        "soc": config.soc,
        "cann_version": config.cann_version,
        "scope": scope,
        "change": change,
        "case_ids": sorted(cases),
    }
    context = {"parent_sha256": parent["sha256"]}
    if axis:
        del identity["scope"], identity["case_ids"]
        identity["task_hashes"] = config.task_hashes
        identity["bench_version"] = config.bench_version
        identity["change"] = _identity_change(change)
        context.update(
            {"device": config.device, "measurement_protocol": measurement_protocol}
        )
    action_id = _hash(identity)
    trial_key = _hash({"action_id": action_id, **context})
    status = (
        "invalid"
        if any(c["status"] in ("failed", "invalid") for c in resolved)
        else "blocked"
        if any(c["status"] == "unresolved" for c in resolved)
        else "available"
    )
    return {
        **raw,
        "change": change,
        "action_id": action_id,
        "trial_key": trial_key,
        "identity": identity,
        "preconditions": resolved,
        "status": status,
    }


def admit_action(
    raw,
    config,
    parent,
    cases,
    revision,
    families,
    *,
    hardware=None,
    axis=None,
    measurement_protocol=None,
):
    if not isinstance(raw, dict):
        raise ValueError("proposal requires a typed action")
    scope = _verify_action_bindings(axis, config, parent, raw, families, revision)
    raw, change = _normalize_action_change(axis, scope, parent, config, cases, raw)
    resolved = _resolve_action_preconditions(raw, parent, config, hardware)
    return _build_action_identity(
        config, scope, change, cases, parent, axis, measurement_protocol, resolved, raw
    )
