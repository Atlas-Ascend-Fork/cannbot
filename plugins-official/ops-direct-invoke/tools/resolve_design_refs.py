#!/usr/bin/env python3
# ----------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# ----------------------------------------------------------------------------
"""Resolve semantic anchors in DESIGN.md and flag raw position/hash references.

Anchors: spec#R<n> (rule id in REQUIREMENTS.md or spec.yaml), case:<id>
(testcase.csv case_id), 【R<n>】 (DESIGN rule definition, must be unique).
Raw file:line or 40-hex references inside DESIGN.md are violations.
"""

import argparse
import csv
import hashlib
import logging
import re
from pathlib import Path
import sys

import yaml

LOGGER = logging.getLogger(__name__)
ERROR_LOGGER = logging.getLogger(__name__ + ".errors")

SPEC_ANCHOR = re.compile(r"spec#(R\d+)")
CASE_ANCHOR = re.compile(r"case:([A-Za-z0-9_.\-]+)")
RULE_DEF = re.compile(r"【(R\d+)】")
RAW_LINE = re.compile(r"[\w./\-]+\.(?:md|yaml|yml|csv|py|json|txt):\d+")
RAW_SHA = re.compile(r"\b[0-9a-fA-F]{40}\b")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def find_token(paths, token):
    hits = []
    for path in paths:
        if not path.is_file():
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(rf"(?<![\w]){re.escape(token)}(?![\w])", line):
                hits.append(f"{path.name}:{number}")
    return hits


def case_ids(work, op):
    csv_path = work / "test" / "testcase.csv"
    if not csv_path.is_file():
        return csv_path, {}
    with csv_path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if "case_id" not in (reader.fieldnames or ()):
            raise ValueError(f"testcase.csv missing required case_id column: {csv_path}")
        return csv_path, {row["case_id"]: number + 2 for number, row in enumerate(reader)}


def op_name(work):
    spec = yaml.safe_load((work / "req-specs/spec.yaml").read_text(encoding="utf-8"))
    op = spec.get("op") if isinstance(spec, dict) else None
    name = op.get("name") if isinstance(op, dict) else None
    if not isinstance(name, str) or not name:
        raise ValueError("spec.op.name must be one directory name")
    if "/" in name or "\\" in name:
        raise ValueError("spec.op.name must be one directory name")
    return name


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    ERROR_LOGGER.addHandler(logging.StreamHandler(sys.stderr))
    ERROR_LOGGER.propagate = False
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", required=True, type=Path)
    args = parser.parse_args()
    work = args.work_dir.resolve()
    design = work / "design/doc/DESIGN.md"
    if not design.is_file():
        ERROR_LOGGER.error("resolve-refs: missing %s", design)
        return 1
    try:
        body = design.read_text(encoding="utf-8")
        errors, resolved = [], []

        for anchor in sorted(set(SPEC_ANCHOR.findall(body))):
            hits = find_token([work / "req-specs/REQUIREMENTS.md", work / "req-specs/spec.yaml"], anchor)
            if hits:
                resolved.append(f"spec#{anchor} -> {', '.join(hits)}")
            else:
                errors.append(f"dangling anchor: spec#{anchor}")

        csv_path, ids = case_ids(work, op_name(work))
        for anchor in sorted(set(CASE_ANCHOR.findall(body))):
            if anchor in ids:
                resolved.append(f"case:{anchor} -> {csv_path.name}:{ids[anchor]}")
            else:
                errors.append(f"dangling anchor: case:{anchor}")

        counts = {}
        for token in RULE_DEF.findall(body):
            counts[token] = counts.get(token, 0) + 1
        for token, count in sorted(counts.items()):
            if count != 1:
                errors.append(f"rule id 【{token}】 defined {count} times; exactly one definition required")

        for match in RAW_LINE.findall(body):
            errors.append(f"raw position reference in DESIGN.md: {match}")
        for match in RAW_SHA.findall(body):
            errors.append(f"raw hash reference in DESIGN.md: {match}")

        for line in resolved:
            LOGGER.info("resolved %s", line)
        LOGGER.info("design sha256: %s", digest(design))
        for item in errors:
            ERROR_LOGGER.error("resolve-refs: %s", item)
        if errors:
            return 1
        LOGGER.info("resolve-refs: all anchors resolved")
        return 0
    except (OSError, ValueError, TypeError, KeyError, yaml.YAMLError) as error:
        ERROR_LOGGER.error("resolve-refs: %s", error)
        return 1


if __name__ == "__main__":
    sys.exit(main())
