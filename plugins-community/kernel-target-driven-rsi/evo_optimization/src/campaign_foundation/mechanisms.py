# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Conservative, deterministic evidence and source checks for proposal rounds."""

import hashlib
import math
import re
from pathlib import Path

CPP_SUFFIXES = frozenset({".cpp", ".cc", ".cxx", ".h", ".hpp", ".asc"})
PARENTHESIZED_TERNARY = re.compile(
    rb"^(\s*(?:static\s+)?constexpr\s+[\w:]+\s+\w+\s*=\s*)"
    rb"\((sizeof\(\w+\)\s*(?:==|!=)\s*\d+\s*\?\s*\d+\s*:\s*\d+)\)(\s*;)",
    re.MULTILINE,
)


def normalized_source_digest(root):
    """Recognize redundant outer parentheses in a simple constexpr initializer."""
    digest = hashlib.sha256()
    for path in sorted(Path(root).rglob("*")):
        if path.is_symlink():
            raise ValueError("symlinks are not allowed in candidate snapshots")
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix().encode()
        content = path.read_bytes()
        if path.suffix in CPP_SUFFIXES and not any(
            marker in content for marker in (b'R"', b"\\\n", b"\\\r\n", b"/*")
        ):
            content = PARENTHESIZED_TERNARY.sub(rb"\1\2\3", content)
        digest.update(len(relative).to_bytes(8, "big") + relative)
        digest.update(len(content).to_bytes(8, "big") + content)
    return digest.hexdigest()


def pipe_signal(simulator):
    """Summarize the busiest simulated pipe; idle time remains a structural clue."""
    cases = []
    for case in (simulator or {}).get("cases", []):
        shares = case.get("critical_pipe_share") or {}
        if not shares or any(
            not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0 or v > 1
            for v in shares.values()
        ):
            continue
        pipe, share = sorted(shares.items(), key=lambda item: (-item[1], item[0]))[0]
        cases.append(
            {
                "case_id": case["case_id"],
                "dominant_pipe": pipe,
                "dominant_share": share,
                "unaccounted_share": round(max(0.0, 1.0 - sum(shares.values())), 3),
                "structural_trigger": 1.0 - sum(shares.values()) > 0.35,
                "shape_is_sampled": case.get("shape_is_sampled", False),
            }
        )
    return {
        "cases": cases,
        "note": "Simulated pipe activity is diagnostic, not an official bottleneck or score.",
    }


def _structural_signals(signal, affected, proposal):
    for row in signal["cases"]:
        if not (
            row["case_id"] in affected
            and row["structural_trigger"]
            and proposal.get("structural_change")
        ):
            continue
        yield 1


def proposal_pipe_rank(proposal, signal, priorities, recipes=()):
    """Rank admitted proposals by score headroom, then matching pipe evidence."""
    affected = set(proposal.get("expected_affected_cases", ()))
    headroom = sum(
        row["score_headroom"] for row in priorities if row["case_id"] in affected
    )
    targets = {str(p).upper() for p in proposal.get("targets_pipe", [])}
    matched = sum(
        1
        for row in signal["cases"]
        if row["case_id"] in affected and row["dominant_pipe"].upper() in targets
    )
    structural = sum(_structural_signals(signal, affected, proposal))
    change = proposal.get("action", {}).get("change")
    recipe_hits = sum(1 for row in recipes if change and row.get("change") == change)
    return (recipe_hits, matched + structural, headroom, proposal["proposal_id"])


def _code_lines(root, *, directory="csrc/ops", suffixes=CPP_SUFFIXES):
    for path in sorted((Path(root) / directory).rglob("*")):
        if path.suffix not in suffixes or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
        yield (
            path.relative_to(root),
            [line.split("//", 1)[0].strip() for line in text.splitlines()],
        )


def _present(lines, check):
    return any(
        check["contains"].strip() in line for line in lines.get(Path(check["path"]), ())
    )


def split_source_checks(parent, checks):
    """Classify older checks using the pinned parent, independent of the candidate."""
    lines = dict(_code_lines(parent))
    transitions, invariants = [], []
    for check in checks:
        (
            invariants if _present(lines, check) == check["present"] else transitions
        ).append(check)
    return transitions, invariants


def _check_source_invariants(parent, after, before, source_checks, source_invariants):
    if source_invariants is None:
        source_checks, source_invariants = split_source_checks(parent, source_checks)
    if not source_checks:
        return {
            "status": "failed",
            "reason": "at least one source transition is required",
        }
    for check in source_checks:
        if (
            _present(after, check) != check["present"]
            or _present(before, check) == check["present"]
        ):
            return {
                "status": "failed",
                "reason": f"expected source change in {check['path']}: {check['contains']!r}",
            }
    for check in source_invariants:
        if any(_present(lines, check) != check["present"] for lines in (before, after)):
            return {
                "status": "failed",
                "reason": f"violated source invariant in {check['path']}: {check['contains']!r}",
            }
    return {
        "status": "passed",
        "evidence": source_checks,
        "invariants": source_invariants,
    }


def static_conformance(
    parent, candidate, change, *, source_checks=None, source_invariants=None
):
    """Check a changed code line for the claimed typed value; unknown forms need review."""
    before = dict(_code_lines(parent))
    after = dict(_code_lines(candidate))
    if source_checks is not None:
        return _check_source_invariants(
            parent, after, before, source_checks, source_invariants
        )
    _old, new = change["from"], change["to"]
    if type(new) not in (int, str, bool):
        return {"status": "unresolved", "reason": "unsupported semantic value type"}
    token = str(new).lower() if isinstance(new, bool) else str(new)
    if not token or len(token) > 100:
        return {"status": "unresolved", "reason": "unsupported semantic value"}
    pattern = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(token) + r"(?![A-Za-z0-9_])")
    additions = []
    for path, lines in after.items():
        previous = set(before.get(path, []))
        additions.extend(
            (str(path), line) for line in lines if line and line not in previous
        )
    hits = [
        {"file": path, "line": line[:240]}
        for path, line in additions
        if pattern.search(line)
    ]
    return (
        {"status": "passed", "evidence": hits[:8]}
        if hits
        else {
            "status": "failed",
            "reason": f"no changed computational code line implements {token!r}",
        }
    )


def ub_budget(plan, capacity):
    """Validate an explicit per-core live-buffer plan against an independently supplied limit."""
    if type(capacity) is not int or capacity <= 0 or not isinstance(plan, dict):
        return None
    buffers = plan.get("buffers")
    if not isinstance(buffers, list) or not buffers:
        return None
    total = 0
    for buffer in buffers:
        if not isinstance(buffer, dict):
            return None
        elements, element_bytes, slots = (
            buffer.get("elements"),
            buffer.get("element_bytes"),
            buffer.get("slots", 1),
        )
        if any(type(v) is not int or v <= 0 for v in (elements, element_bytes, slots)):
            return None
        size = elements * element_bytes
        total += ((size + 31) // 32) * 32 * slots
    overhead = plan.get("overhead_bytes", 0)
    if type(overhead) is not int or overhead < 0:
        return None
    total += overhead
    return {"peak_bytes": total, "capacity_bytes": capacity, "fits": total <= capacity}
