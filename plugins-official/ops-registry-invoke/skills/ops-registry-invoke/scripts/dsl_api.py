#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Resolve DSL execution choices before branch allocation, with optional device probes."""

import json
import math
import os
import re
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

import yaml
from dsl_common import digest, hashes, load, require, unique

CORE_TYPES = {
    "Cube": {"AiCore", "MIX"},
    "Vector": {"VectorCore", "MIX"},
    "CV": {"MIX"},
}
UNITS = set(CORE_TYPES) | {"Host", "DMA"}


def table(text, title, header):
    """Read one named evidence table, accepting any order of the specified columns."""
    blocks = re.findall(
        rf"^#{{1,6}} +{re.escape(title)}[ \t]*\n\s*((?:^[^\n|]*\|[^\n]+(?:\n|$))+)",
        text,
        re.M,
    )
    require(len(blocks) == 1, f"expected one {title}")
    rows = [
        [cell.strip() for cell in line.strip().strip("|").split("|")]
        for line in blocks[0].splitlines()
    ]
    require(
        len(rows) >= 3
        and sorted(rows[0]) == sorted(header)
        and len(rows[1]) == len(header)
        and all(re.fullmatch(r":?-+:?", cell) for cell in rows[1]),
        f"invalid {title} header",
    )
    order = [rows[0].index(key) for key in header]
    for row in rows[2:]:
        require(len(row) == len(header) and all(row), f"incomplete {title} row: {row}")
        yield [row[i] for i in order]


def quantity(value):
    """Exact nonnegative integer sums of products. No executable expressions."""
    require(re.fullmatch(r"[0-9]+(?:[+*][0-9]+)*", value), f"invalid quantity: {value}")
    return sum(math.prod(map(int, term.split("*"))) for term in value.split("+"))


def budgets(text):
    seen = set()
    for item, numerator, denominator, result, limit in table(
        text, "资源复算", "项目 分子 分母 结果 上限".split()
    ):
        require(item not in seen, f"duplicate budget: {item}")
        seen.add(item)
        total = quantity(numerator)
        if denominator == "-":
            require(result == str(total), f"{item}: expected {total} bytes")
            require(total <= quantity(limit), f"{item}: exceeds capacity {limit}")
        else:
            base = quantity(denominator)
            require(
                base > 0 and total >= base and limit == "-", f"{item}: invalid padding"
            )
            require(
                re.fullmatch(r"[0-9]+(?:\.[0-9]{2,})?", result),
                f"{item}: invalid ratio",
            )
            require(
                abs(Fraction(total, base) - Fraction(result)) <= Fraction(1, 200),
                f"{item}: padding ratio differs from {total}/{base}",
            )


def local_file(folder, name):
    key = Path(name)
    require(
        not key.is_absolute() and ".." not in key.parts,
        f"invalid probe path: {name}",
    )
    path = folder / name
    require(
        path.resolve().is_relative_to(folder)
        and path.is_file()
        and not path.is_symlink(),
        f"missing or external probe evidence: {name}",
    )
    return path


def check_cube_instruction(folder, instruction):
    """Do not accept a source snapshot, mode switch or plan as a lowered operation."""
    name, sep, op = instruction.partition("#")
    artifact = local_file(folder, name)
    mnemonic = r"\b(?:(?:asc_)?mmad|cannbotir\.matmul)\b"
    require(
        sep
        and artifact.suffix in {".asc", ".mlir", ".s", ".ll"}
        and re.search(mnemonic, op, re.I),
        "missing Cube operation anchor",
    )
    with artifact.open(encoding="utf-8") as stream:
        for line in stream:
            code = line.split("//", 1)[0].strip()
            if "source_snapshots" in code or code.startswith(("#", ";", "*", "/*")):
                continue
            if op in code and re.search(mnemonic, code, re.I):
                return artifact
    raise ValueError(f"missing Cube operation in {name}")


def _run_probe(folder, ref, env, script, log, receipt):
    require(
        Path(env["python"]).resolve() == Path(sys.executable).resolve(),
        "wrong probe interpreter",
    )
    require(not log.is_symlink() and not receipt.is_symlink(), "linked probe output")
    receipt.unlink(missing_ok=True)
    before = digest(script)
    log.unlink(missing_ok=True)
    with log.open("x", encoding="utf-8") as stream:
        subprocess.run(
            [sys.executable, str(script)],
            cwd=folder,
            env=dict(
                os.environ,
                ASCEND_DEVICE_ID=str(env["device_id"]),
                PYTHONSAFEPATH="1",
            ),
            stdout=stream,
            stderr=subprocess.STDOUT,
            timeout=180,
            check=True,
        )
    require(before == digest(script), f"{ref}: source changed during probe")


def _read_probe_result(folder, ref, entry, env):
    lines = re.findall(
        r"^API_PROBE (.+)$",
        local_file(folder, "run.log").read_text(encoding="utf-8"),
        re.M,
    )
    require(len(lines) == 1, f"{ref}: expected one API_PROBE result")
    data = json.loads(lines[0], object_pairs_hook=unique)
    require(
        data["ref"] == ref
        and data["unit"] == entry["unit"]
        and data["device_id"] == env["device_id"],
        f"{ref}: wrong probe target or device",
    )
    require(
        data["control"] == "PASS"
        and data["outcome"] in {"MATCH", "MISMATCH"}
        and isinstance(data["observation"], str)
        and data["observation"].strip(),
        f"{ref}: inconclusive probe",
    )
    return data


def probe(root, ref, entry, run=False):
    """Only the explicit probe command runs code. Later checks replay saved evidence."""
    folder = root / "design/probes" / ref
    require(folder.resolve() == folder, f"{ref}: linked probe directory")
    script = local_file(folder, "probe.py")
    env_path = root / "env/dsl-env.json"
    env = load(env_path)
    require(
        env.get("execution_mode") == "full" and env.get("jit_smoke") == "PASS",
        "device not ready for API probe",
    )
    log, receipt = folder / "run.log", folder / "receipt.json"
    if run:
        require(
            entry["design_status"] == "UNVERIFIED",
            f"{ref}: only probe unresolved capabilities",
        )
        _run_probe(folder, ref, env, script, log, receipt)
    data = _read_probe_result(folder, ref, entry, env)
    files = [script, log, env_path, root / "spec/spec.yaml"]
    if entry["unit"] in {"Cube", "CV"}:
        files.append(check_cube_instruction(folder, data["instruction"]))
    record = {"target": entry, "probe": data, "sha256": hashes(root, files)}
    if run:
        receipt.write_text(
            json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    require(load(local_file(folder, "receipt.json")) == record, f"{ref}: stale probe")
    return record


def _check_evidence(root, ref, entry, stage, decision, evidence):
    if evidence == "STATIC":
        require(
            entry["design_status"] != "UNVERIFIED",
            f"{ref}: unverified capability requires a probe",
        )
    else:
        require(
            evidence == "PROBE" and entry["design_status"] == "UNVERIFIED",
            f"{ref}: unexpected or missing probe evidence",
        )
        report = probe(root, ref, entry)["probe"]
        require(report["stage"] == stage, f"{ref}: wrong probe stage")
        require(
            decision == "EXCLUDE" or report["outcome"] == "MATCH",
            f"{ref}: failed probe on selected path",
        )


def _check_stage_coverage(selected, excluded, products, considered):
    missing = excluded - {entry["stage"] for entry in selected.values()}
    require(not missing, f"missing replacement for excluded stages: {missing}")
    require(products <= considered, f"missing Cube assessment: {products - considered}")
    implemented = set()
    for entry in selected.values():
        if entry["unit"] in {"Vector", "Cube", "CV"}:
            implemented.add(entry["stage"])
    require(products <= implemented, "missing implementation for matrix contraction")


def review(root, refs):
    """Exclude discarded candidates from both branch coverage and implementation credit."""
    doc = root / "design/API.md"
    text = doc.read_text(encoding="utf-8")
    selected, excluded, considered, checked = {}, set(), set(), set()
    spec = yaml.safe_load((root / "spec/spec.yaml").read_text(encoding="utf-8"))
    primitives = (spec.get("math_semantics", {}).get("composition") or {}).get(
        "primitives", []
    )
    ops = {"gemm", "matmul", "bmm"}
    products = {p["id"] for p in primitives if p["op"].lower() in ops}
    for ref, stage, decision, evidence, reason in table(
        text, "API 验证", "ID 阶段 决策 证据 说明".split()
    ):
        require(
            ref in refs and ref not in checked,
            f"unknown or duplicate API reference: {ref}",
        )
        checked.add(ref)
        entry = refs[ref]
        require(
            decision in {"USE", "EXCLUDE"} and reason != "-" and stage != "-",
            f"{ref}: unresolved API decision",
        )
        _check_evidence(root, ref, entry, stage, decision, evidence)
        if entry["unit"] in {"Cube", "CV"}:
            considered.add(stage)
        if decision == "USE":
            selected[ref] = {**entry, "stage": stage, "evidence": evidence}
            # A prototype probe does not establish the deployed contraction path.
            if entry["unit"] in {"Cube", "CV"} or (
                stage in products and entry["unit"] == "Vector"
            ):
                selected[ref]["phases"] = list(dict.fromkeys([*entry["phases"], "AOT"]))
            if evidence == "PROBE":
                selected[ref]["receipt_sha256"] = digest(
                    root / "design/probes" / ref / "receipt.json"
                )
        else:
            excluded.add(stage)
    require(checked == refs.keys(), f"missing API decisions: {refs.keys() - checked}")
    _check_stage_coverage(selected, excluded, products, considered)
    budgets(text)
    return selected
