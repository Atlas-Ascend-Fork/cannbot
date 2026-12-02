# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Check physical Cube–Vector instructions in the two branches of a mixed entry."""

import argparse
import hashlib
import json
import logging
from pathlib import Path
import re
import shutil
import subprocess
import sys

HEADER = re.compile(r"^[0-9a-fA-F]+ <(.*)>:\s*$")
BRANCH = re.compile(r"^(.*)_mix_(aic|aiv)(?:\$local)?$")
OPS = {
    "mmad": r"\bMMAD(?:\.|\b)",
    "fix_ub": r"\bFIX_L0C_TO_UB(?:\.|\b)",
    "fix_l1": r"\bFIX_L0C_TO_L1(?:\.|\b)",
    "ub_l1": r"\bMOV_UB_TO_L1\b",
}
LOGGER = logging.getLogger(__name__)


def _is_branch(name, entry):
    return entry in name and BRANCH.fullmatch(name) is not None


def _record_line(evidence, line):
    stripped = line.strip()
    for key, pattern in OPS.items():
        if re.search(pattern, line):
            evidence[key].append(stripped)


def _collect_symbols(text, entry):
    symbols = {}
    name = None
    for line in text.splitlines():
        header = HEADER.match(line)
        if header:
            name = header[1]
            if _is_branch(name, entry):
                symbols[name] = {key: [] for key in OPS}
            continue
        if name in symbols:
            _record_line(symbols[name], line)
    return symbols


def _group_branches(symbols):
    groups = {}
    for name, evidence in symbols.items():
        prefix, branch = BRANCH.fullmatch(name).groups()
        group = groups.setdefault(prefix, {})
        if branch not in group or not name.endswith("$local"):
            group[branch] = evidence
    return groups


def _has_cube_vector_path(group, min_mmads):
    if not {"aic", "aiv"} <= group.keys():
        return False
    aic, aiv = group["aic"], group["aiv"]
    return bool(len(aic["mmad"]) >= min_mmads and aic["fix_ub"] and aiv["ub_l1"])


def _verified_paths(groups, min_mmads):
    passed = []
    for prefix, group in groups.items():
        if _has_cube_vector_path(group, min_mmads):
            passed.append(prefix)
    return passed


def inspect(text, entry, min_mmads):
    groups = _group_branches(_collect_symbols(text, entry))
    passed = _verified_paths(groups, min_mmads)
    return dict(
        entry=entry,
        minimum_mmads=min_mmads,
        matching_mixed_entries=groups,
        verified_instruction_paths=passed,
        passed=bool(passed),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--object", type=Path)
    inputs.add_argument("--assembly", type=Path)
    parser.add_argument("--entry", required=True)
    parser.add_argument("--min-mmads", type=int, default=2)
    args = parser.parse_args()
    if args.min_mmads < 1:
        parser.error("--min-mmads must be positive")
    artifact = args.object or args.assembly
    if args.object:
        objdump = shutil.which("llvm-objdump")
        if objdump is None:
            raise RuntimeError("llvm-objdump is not available on PATH")
        text = subprocess.check_output([objdump, "-d", str(artifact)], text=True)
    else:
        text = artifact.read_text(encoding="utf-8")
    result = inspect(text, args.entry, args.min_mmads)
    result["artifact_sha256"] = hashlib.sha256(artifact.read_bytes()).hexdigest()
    LOGGER.info("%s", json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(message)s")
    raise SystemExit(main())
