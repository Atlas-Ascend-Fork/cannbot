# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------
# Adapted from compiler-agent thin-agent, commit 7058eb0.

"""Compare saved function statistics without rerunning LLVM or guessing matches."""

import json
from pathlib import Path

from disasm_elf import DisassemblyError

MISSING = object()


def load_result(path):
    """Accept a complete summary or its standalone disasmbleResult object."""

    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise DisassemblyError(
                    "invalid_diff_input", f"{path}: duplicate JSON key {key!r}."
                )
            result[key] = value
        return result

    def invalid_constant(value):
        raise DisassemblyError(
            "invalid_diff_input", f"{path}: non-finite number {value}."
        )

    try:
        data = json.loads(
            Path(path).read_text(encoding="utf-8-sig"),
            object_pairs_hook=unique_keys,
            parse_constant=invalid_constant,
        )
    except json.JSONDecodeError as exc:
        raise DisassemblyError("invalid_diff_input", f"{path}: {exc}") from exc
    if not isinstance(data, dict):
        raise DisassemblyError("invalid_diff_input", f"{path}: expected a JSON object.")
    result = data.get("disasmbleResult", data)
    if not isinstance(result, dict) or not isinstance(result.get("functionData"), dict):
        raise DisassemblyError(
            "invalid_diff_input", f"{path}: expected disasmbleResult.functionData."
        )
    if type(result.get("totalinst")) is not int or result["totalinst"] < 0:
        raise DisassemblyError(
            "invalid_diff_input", f"{path}: totalinst must be a nonnegative integer."
        )
    for name, function in result["functionData"].items():
        if not name or not valid_instruction_count(function):
            raise DisassemblyError(
                "invalid_diff_input", f"{path}: invalid function {name!r}."
            )
        # Older summaries contain this retired metric; do not bring it back in diff.
        function.pop("registerBanks", None)
    return result


def valid_instruction_count(function):
    if not isinstance(function, dict):
        return False
    count = function.get("instnumber")
    return type(count) is int and count >= 0


def changed_fields(before, after):
    """Keep only changed leaves, preserving nesting and missing-versus-null.

    Lists are compared as whole values. A missing count is not assumed to be
    zero: it may mean that the older rules did not provide that category.
    """
    changes = {}
    for key in sorted(before.keys() | after.keys()):
        old, new = before.get(key, MISSING), after.get(key, MISSING)
        if old is MISSING:
            changes[key] = {"change": "added", "after": new}
        elif new is MISSING:
            changes[key] = {"change": "removed", "before": old}
        elif isinstance(old, dict) and isinstance(new, dict):
            nested = changed_fields(old, new)
            if nested:
                changes[key] = nested
        elif type(old) is not type(new) or old != new:
            item = {"change": "modified", "before": old, "after": new}
            # bool is an int subclass, but true -> false is not a count delta.
            if type(old) in (int, float) and type(new) in (int, float):
                item["delta"] = new - old
            changes[key] = item
    return changes


def diff_summaries(baseline, candidate):
    """Align exact ELF function names; never fuzzy-match renamed functions."""
    baseline, candidate = Path(baseline).resolve(), Path(candidate).resolve()
    before, after = load_result(baseline), load_result(candidate)
    old_functions, new_functions = before["functionData"], after["functionData"]
    summary_changes = changed_fields(
        {k: v for k, v in before.items() if k != "functionData"},
        {k: v for k, v in after.items() if k != "functionData"},
    )
    functions = {}
    counts = {"added": 0, "removed": 0, "modified": 0, "unchanged": 0}
    for name in sorted(old_functions.keys() | new_functions.keys()):
        if name not in old_functions:
            counts["added"] += 1
            functions[name] = {"change": "added", "after": new_functions[name]}
        elif name not in new_functions:
            counts["removed"] += 1
            functions[name] = {"change": "removed", "before": old_functions[name]}
        else:
            fields = changed_fields(old_functions[name], new_functions[name])
            if fields:
                counts["modified"] += 1
                functions[name] = {"change": "modified", "fields": fields}
            else:
                counts["unchanged"] += 1
    return {
        "baseline": str(baseline),
        "candidate": str(candidate),
        "hasDifferences": bool(summary_changes or functions),
        "functionSummary": counts,
        "summaryChanges": summary_changes,
        "functionChanges": functions,
    }
