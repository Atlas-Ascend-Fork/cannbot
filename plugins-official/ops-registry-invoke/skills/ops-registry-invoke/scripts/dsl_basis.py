#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Validate implementation references and bind branch evidence to the frozen plan."""

import argparse
import hashlib
import json
import re
from pathlib import Path

import yaml
from dsl_api import CORE_TYPES, UNITS, probe, review, table
from dsl_common import (
    GATE_ERRORS,
    digest,
    emit,
    hashes,
    load,
    require,
    unique,
)
from dsl_release import kernel_files, published_package
from dsl_replay import case_ids, verify_log
from dsl_subgraph import branch_keys, read_plan

HEADER = "ID 实现模块 关联范式 算法依据 DSL实现依据 执行单元 关键API或机制 适用分支 确认状态 验证方式".split()
STATES = {"DOC_CONFIRMED", "SAMPLE_CONFIRMED", "UNVERIFIED"}


def field(text, name):
    lines = re.findall(rf"^{name}:[ \t]*(.*)$", text, re.M)
    require(len(lines) == 1, f"expected one {name} line")
    return lines[0]


def citation(root, skills, value, installed=False):
    path, _, anchor = value.partition("#")
    prefix, _, relative = path.partition("/")
    base = {"skills": skills, "work": root}.get(prefix)
    require(base and anchor.strip() and relative, f"invalid citation {value}")
    target = (base / relative).resolve()
    # Individual skill directories may be symlinks into the active skill store.
    parts = Path(relative).parts
    require(
        not Path(relative).is_absolute() and ".." not in parts, f"invalid path {value}"
    )
    if prefix == "skills":
        require(
            len(parts) > 1 and target.is_relative_to((skills / parts[0]).resolve()),
            value,
        )
    else:
        require(target.is_relative_to(root), value)
    if prefix == "work" and not installed:
        require(
            target.relative_to(root).parts[0]
            in {"spec", "requirements", "cannbot-knowledge", "design"}
            and target.name != "DESIGN.md",
            f"cite stable upstream documents only: {value}",
        )
    if installed:
        require(
            not re.search(r"\b(?:FAIL|FAILED|SKIP|UNSUPPORTED)\b", anchor, re.I),
            f"negative AOT evidence: {value}",
        )
        require(
            prefix == "work"
            and target.is_relative_to(root / "op/build")
            and target.suffix in {".log", ".json", ".csv", ".txt"},
            f"expected raw AOT evidence: {value}",
        )
    require(target.is_file(), f"missing source {value}")
    require(
        anchor in target.read_text(encoding="utf-8", errors="replace"),
        f"missing anchor {value}",
    )
    return digest(target)


def design(root, skills):
    op = yaml.safe_load((root / "spec/spec.yaml").read_text(encoding="utf-8"))["op"]
    expected = {op["category"], *op["paradigms"]}
    text = (root / "design/DESIGN.md").read_text(encoding="utf-8")
    refs = {}
    for row in table(text, "实现参考依据表", HEADER):
        ref, module, row_tags, algorithm, source, unit, api, scope, state, method = row
        require(unit in UNITS, f"{ref}: invalid execution unit")
        require(
            ref not in refs and re.fullmatch(r"REF-[0-9]{2,}", ref),
            f"invalid or duplicate {ref}",
        )
        require(state in STATES, f"{ref}: unsupported or unknown design status {state}")
        phase = method.split(maxsplit=1)
        require(
            len(phase) == 2 and phase[0] in {"JIT", "AOT", "JIT+AOT"},
            f"{ref}: missing verification method",
        )
        sources = {algorithm: citation(root, skills, algorithm)}
        if source == "-":
            require(state == "UNVERIFIED", f"{ref}: missing confirmed source")
        else:
            sources[source] = citation(root, skills, source)
        refs[ref] = {
            "module": module,
            "unit": unit,
            "tags": row_tags,
            "api": api,
            "scope": scope,
            "design_status": state,
            "method": method,
            "algorithm": algorithm,
            "dsl": source,
            "sources": sources,
            "phases": phase[0].split("+"),
        }
    check_coverage(refs, expected)
    return refs


def tags(refs):
    return {tag.strip() for r in refs.values() for tag in r["tags"].split(",")}


def check_coverage(refs, expected):
    covered = tags(refs)
    require(expected == covered, f"category/paradigm mismatch: {expected ^ covered}")
    require(
        any("AOT" in r["phases"] and r["scope"] == "*" for r in refs.values()),
        "a shared AOT publication or interface reference is required",
    )


def catalog(root, refs):
    """Bind only selected mechanisms to the paths that actually exercise them."""
    text = (root / "design/BranchCatalog.md").read_text(encoding="utf-8")
    keys = branch_keys(text)
    common = {ref for ref, entry in refs.items() if entry["scope"] == "*"}
    rows = {}
    for line in text.splitlines():
        key, sep, cells = line.strip().lstrip("|").partition("|")
        key = key.strip().strip("`")
        if not sep or key not in keys:
            continue
        require(key not in rows, f"{key}: duplicate branch in catalog")
        assigned = set(
            re.findall(r"(?<![A-Za-z0-9_-])REF-[0-9]+(?![A-Za-z0-9_-])", cells)
        )
        require(
            assigned and common <= assigned <= refs.keys(),
            f"{key}: missing shared or excluded REF in catalog",
        )
        rows[key] = assigned
    require(rows.keys() == set(keys), "missing branch rows in catalog")
    missing = refs.keys() - set().union(*rows.values())
    require(not missing, f"orphan references: {missing}")
    return {key: sorted(rows[key]) for key in keys}


def plan(root, refs):
    registered = catalog(root, refs)
    text = (root / "design/WhiteboxPlan.md").read_text(encoding="utf-8")
    ids = read_plan(text, list(registered))
    mapping = json.loads(field(text, "basis-cases"), object_pairs_hook=unique)
    require(
        isinstance(mapping, dict) and mapping.keys() == registered.keys(),
        "basis-cases branches differ from catalog",
    )
    for key, selected in mapping.items():
        require(
            isinstance(selected, dict) and selected.keys() == set(registered[key]),
            f"{key}: invalid references for this catalog branch",
        )
        for ref, cases in selected.items():
            require(
                isinstance(cases, list)
                and cases
                and len(cases) == len(set(cases))
                and set(cases) <= set(ids[key]),
                f"{key}/{ref}: invalid case IDs",
            )
    return ids, mapping


def check_branch(root, key, selected):
    path = root / f"design/branches/DESIGN-BRANCH-{key}.md"
    names = [
        part.strip()
        for part in field(path.read_text(encoding="utf-8"), "basis-refs").split(",")
    ]
    require(
        len(names) == len(set(names)) and set(names) == selected.keys(),
        f"{key}: branch references differ from plan",
    )


def _jit_dispositions(report, key, refs, selected):
    text = report.read_text(encoding="utf-8")
    required = {ref for ref in selected if "JIT" in refs[ref]["phases"]}
    dispositions = unique(re.findall(r"^(REF-[0-9]+) (\S.*)$", text, re.M))
    require(dispositions.keys() == required, f"{key}: wrong JIT disposition IDs")
    for ref, observation in dispositions.items():
        prefix = f"JIT_PASS {refs[ref]['unit']} "
        prefix_len = len(prefix)
        require(
            observation.startswith(prefix) and observation[prefix_len:].strip(),
            f"{key}/{ref}: missing JIT disposition",
        )
        for case in selected[ref]:
            require(
                re.search(
                    rf"(?<![\w.-]){re.escape(case)}(?![\w.-])",
                    observation[prefix_len:],
                ),
                f"{key}/{ref}: missing planned case {case}",
            )
    return dispositions


def _verify_branch_record(branch, key, record, write):
    dest = branch / "evidence/implementation-evidence.json"
    require(
        dest.resolve().is_relative_to(branch) and not dest.is_symlink(),
        f"{key}: evidence outside branch",
    )
    if write:
        dest.parent.mkdir(exist_ok=True)
        dest.write_text(
            json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    require(load(dest) == record, f"{key}: stale implementation evidence")
    return dest


def branch_record(root, key, refs, selected, ids, write):
    check_branch(root, key, selected)
    branch = root / "branches" / key
    tests = branch / "whitebox"
    modules = list((branch / "proto").glob("*_proto.py"))
    require(len(modules) == 1, f"{key}: expected a single prototype entry")
    require(case_ids(tests / "cases.csv") == ids, f"{key}: cases differ from plan")
    result = verify_log(tests / "full.log", modules[0], ids)
    report = tests / "REPORT.md"
    dispositions = _jit_dispositions(report, key, refs, selected)
    inputs = [
        root / "design/API.md",
        *sorted((branch / "proto").rglob("*.py")),
        *sorted(tests.rglob("*.py")),
        tests / "run.py",
        tests / "golden.py",
        tests / "cases.csv",
        report,
        root / "spec/spec.yaml",
        root / "design/WhiteboxPlan.md",
        root / f"design/branches/DESIGN-BRANCH-{key}.md",
    ]
    record = {
        "branch": key,
        "log": result,
        "inputs": hashes(root, set(inputs)),
        "basis_sha256": hashlib.sha256(
            json.dumps({ref: refs[ref] for ref in selected}, sort_keys=True).encode()
        ).hexdigest(),
        "cases": selected,
    }
    dest = _verify_branch_record(branch, key, record, write)
    return {
        "path": str(dest.relative_to(root)),
        "sha256": digest(dest),
        "jit": dispositions,
    }


def release(root, skills, refs, mapping, branches):
    build = root / "op/build"
    sha = digest(published_package(root))
    proof = load(build / "basis-aot.json")
    require(proof["package_sha256"] == sha, "stale AOT package")
    expected = set()
    for key, selected in mapping.items():
        for ref in selected:
            if "AOT" in refs[ref]["phases"]:
                expected.add(f"{key}/{ref}")
    require(
        proof["evidence"].keys() == expected, "missing or unexpected AOT references"
    )
    kernels = {}
    if any(refs[name.split("/")[1]]["unit"] in CORE_TYPES for name in expected):
        stem = yaml.safe_load((root / "spec/spec.yaml").read_text(encoding="utf-8"))[
            "op"
        ]["name"]
        folder = build / "install/vendors" / stem / "op_impl/ai_core/tbe/kernel"
        require(
            folder.resolve().is_relative_to(build / "install/vendors"),
            "invalid installed kernel folder",
        )
        _, metadata = kernel_files(folder)
        kernels = {}
        for p in metadata:
            kernels[str(p.relative_to(folder))] = load(p).get("coreType")
    for name, entry in proof["evidence"].items():
        require(entry["status"] == "AOT_PASS", f"{name}: unresolved AOT validation")
        ref = name.split("/")[1]
        unit = refs[ref]["unit"]
        require(entry.get("unit") == unit, f"{name}: wrong AOT execution unit")
        if unit in CORE_TYPES:
            require(
                kernels.get(entry.get("kernel")) in CORE_TYPES[unit],
                f"{name}: missing or incompatible installed coreType",
            )
        sha256 = citation(root, skills, entry["source"], installed=True)
        require(sha256 == entry["sha256"], f"{name}: stale AOT evidence")
    return {
        "package_sha256": sha,
        "branches": branches,
        "aot": proof["evidence"],
        "basis": refs,
        "cases": mapping,
    }


def run(args):
    root, skills = args.work_dir.resolve(), args.skills.resolve()
    refs = design(root, skills)
    if args.stage == "design":
        return refs
    if args.stage == "probe":
        return probe(root, args.ref, refs[args.ref], run=True)
    active = review(root, refs)
    check_coverage(active, tags(refs))
    refs = active
    if args.stage == "api":
        return refs
    if args.stage == "catalog":
        return catalog(root, refs)
    ids, mapping = plan(root, refs)
    if args.stage == "plan":
        return mapping
    if args.branch:
        require(args.branch in mapping, "unknown branch")
        if args.stage == "branch":
            check_branch(root, args.branch, mapping[args.branch])
            return {
                ref: {**refs[ref], "cases": cases}
                for ref, cases in mapping[args.branch].items()
            }
    keys = [args.branch] if args.branch else list(mapping)
    evidence = {}
    for k in keys:
        evidence[k] = branch_record(root, k, refs, mapping[k], ids[k], args.record)
    if args.stage == "release":
        return release(root, skills, refs, mapping, evidence)
    return evidence


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"""DESIGN.md (replace sample citations with real paths and exact text):
## 实现参考依据表
| {" | ".join(HEADER)} |
| {" | ".join(["---"] * len(HEADER))} |
| REF-01 | 统一入口 | LayoutTransform | work/design/Interface.md#输出 | skills/<skill>/<file>#<text> | Host | 参数绑定 | * | DOC_CONFIRMED | AOT 核对安装入口参数顺序 |

Use comma-separated tags covering exactly op.category and op.paradigms.
Cite skills/ or frozen work/ sources (spec, requirements, cannbot-knowledge,
upstream design files). Use DOC_CONFIRMED
or SAMPLE_CONFIRMED for verified sources, UNVERIFIED with - for missing DSL evidence.
Execution unit = Host, Vector, Cube, CV (cooperative), or DMA.
For API.md and decision-critical probes follow references/dsl-api-review.md.
Give a predicate or * for all branches. Include a shared AOT interface or publication row.
Start each observable check with JIT, AOT or JIT+AOT.""",
    )
    parser.add_argument(
        "stage",
        choices=[
            "design",
            "probe",
            "api",
            "catalog",
            "plan",
            "branch",
            "jit",
            "release",
        ],
    )
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--skills", type=Path, required=True)
    parser.add_argument("--branch")
    parser.add_argument("--ref")
    parser.add_argument("--record", action="store_true")
    args = parser.parse_args()
    if (args.stage == "probe") != bool(args.ref):
        parser.error("--ref is required only for the explicit probe command")
    if args.record and not (args.stage == "jit" and args.branch):
        parser.error("--record is only allowed on one JIT branch")
    missing_branch = args.stage == "branch" and not args.branch
    extra_branch = bool(args.branch) and args.stage not in {"branch", "jit"}
    if missing_branch or extra_branch:
        parser.error("invalid branch selection")
    try:
        # Catalog order is also the required case-ids order (B2 precedes B10).
        emit(json.dumps(run(args), ensure_ascii=False, indent=2))
    except GATE_ERRORS + (yaml.YAMLError,) as exc:
        parser.error(str(exc))
