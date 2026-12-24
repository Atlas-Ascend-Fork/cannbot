# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------


"""Match a freshly verified rendering to two immutable report files."""

import hashlib
import json
import os
from pathlib import Path

# Bump if replay or rendering semantics change even for identical output bytes.
PUBLICATION_VERSION = "parser=1 renderer=1"


def publication_marker(args):
    # Preserve selectors not otherwise encoded in older msopprof reports.
    # The parsed identity, conditions, evidence, and resulting rows are in JSON.
    keys = ("basic_info", "line", "device", "op_name", "capture", "occurrence")
    selectors = {
        k: getattr(args, k) for k in keys if getattr(args, k, None) is not None
    }
    if "basic_info" in selectors:
        selectors["basic_info"] = str(Path(selectors["basic_info"]).resolve())
    encoded = json.dumps(selectors, sort_keys=True, default=str).encode()
    return f"<!-- prof {PUBLICATION_VERSION} selectors={hashlib.sha256(encoded).hexdigest()} -->"


def _next_out(out):
    index = 2
    while True:
        candidate = out.with_name(f"{out.name}-{index}")
        if not os.path.lexists(candidate):
            return candidate
        index += 1


def _changes(before, after):
    if not isinstance(before, dict):
        return "unexpected JSON format"
    changed = sorted(
        k
        for k in before.keys() | after.keys()
        if k not in before or k not in after or before[k] != after[k]
    )
    # Even a formatting-only change is a manual edit and must be preserved.
    return "changed fields " + ", ".join(changed[:10]) if changed else "edited JSON"


def reuse_existing(files, report):
    """Only skip publication. The caller has re-parsed and verified all inputs."""
    if not any(os.path.lexists(path) for path, _ in files):
        return False
    differences = []
    for path, text in files:
        if not path.is_file() or path.is_symlink():
            differences.append(f"missing or non-regular {path.name}")
            continue
        data = path.read_bytes()
        if data == text.replace("\n", os.linesep).encode(
            "utf-8", errors="backslashreplace"
        ):
            continue
        if path.suffix == ".json":
            try:
                differences.append(_changes(json.loads(data), report))
            except (ValueError, RecursionError):
                differences.append("invalid JSON")
        elif text.splitlines()[-1].encode() not in data:
            differences.append(
                "missing or changed parser/renderer version or selectors"
            )
        else:
            differences.append("changed Markdown")
    if differences:
        candidate = _next_out(files[0][0].parent)
        raise ValueError(
            f"cannot reuse: {', '.join(differences)}. Use --out {candidate}"
        )
    return True
