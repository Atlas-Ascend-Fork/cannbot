#!/usr/bin/env python3
# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Read local run records; check consistency, not model behavior or OS isolation."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

REQUIRED = (
    "execution.json",
    "input-snapshot.json",
    "prompt.txt",
    "events.jsonl",
    "stderr.txt",
    "actions.txt",
)
OPTIONAL = ("answer.txt", "cli-version.txt", "cli-exec-help.txt")
HASHABLE = ("answer.txt", "events.jsonl", "stderr.txt", "actions.txt")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def local_path(directory, name):
    path = directory / name
    if not path.resolve().is_relative_to(directory):
        raise ValueError("record file escapes run directory: " + name)
    return path


def parse_event(raw):
    event = json.loads(raw)
    if (
        not isinstance(event, dict)
        or not isinstance(event.get("type"), str)
        or not event["type"]
    ):
        raise ValueError("event requires a nonempty type")
    return event


def scan_events(path):
    """Preserve every event's location, including unfamiliar event/item types."""
    counts = Counter()
    errors, notices, invalid, index = [], [], [], []
    last_terminal = None
    with path.open(encoding="utf-8", errors="strict") as stream:
        for number, raw in enumerate(stream, 1):
            try:
                event = parse_event(raw)
            except (ValueError, TypeError):
                invalid.append(number)
                index.append({"line": number, "type": "unparsed", "item_type": None})
                continue
            kind = event["type"]
            counts[kind] += 1
            item = event.get("item")
            item_type = item.get("type") if isinstance(item, dict) else None
            index.append({"line": number, "type": kind, "item_type": item_type})
            if kind in ("turn.completed", "turn.failed", "turn.cancelled"):
                last_terminal = kind
            if kind in ("error", "turn.failed", "turn.cancelled"):
                errors.append({"line": number, "type": kind})
            if item_type == "error":
                notices.append({"line": number, "type": kind, "item_type": "error"})
    return {
        "event_counts": dict(sorted(counts.items())),
        "event_index": index,
        "turn_completed": last_terminal == "turn.completed",
        "error_events": errors,
        "item_notices": notices,
        "invalid_event_lines": invalid,
    }


def declared_configuration(command):
    def pair(flag, value):
        return (flag, value) in zip(command, command[1:])

    return {
        "sandbox_read_only": pair("--sandbox", "read-only"),
        "approval_never": pair("-a", "never"),
        "web_search_disabled": pair("-c", 'web_search="disabled"'),
        "user_config_ignored": "--ignore-user-config" in command,
        "ephemeral": "--ephemeral" in command,
        "disabled_features": [
            command[i + 1]
            for i, value in enumerate(command[:-1])
            if value == "--disable"
        ],
        "enforcement_verified": False,
    }


def verify_outputs(execution, paths, present, problems, warnings):
    hashes = execution.get("output_hashes", {})
    if not isinstance(hashes, dict):
        problems.append("execution.output_hashes is not an object")
        hashes = {}
    hash_check = {}
    for name, expected in hashes.items():
        if name not in HASHABLE:
            problems.append("unsupported output hash path: " + name)
            continue
        actual = digest(paths[name]) if present.get(name) else None
        match = isinstance(expected, str) and actual is not None and actual == expected
        hash_check[name] = {"expected": expected, "actual": actual, "match": match}
        if not match:
            problems.append("output hash mismatch: " + name)
    for name in HASHABLE:
        if present[name] and name not in hashes:
            warnings.append("output has no recorded hash: " + name)
    return hash_check


def verify_inputs(execution, snapshot, paths, present, problems, warnings):
    if present["prompt.txt"]:
        prompt_hash = snapshot.get("prompt_sha256")
        if not prompt_hash:
            problems.append("missing prompt_sha256")
        elif digest(paths["prompt.txt"]) != prompt_hash:
            problems.append("prompt hash mismatch")
    snapshot_hash = execution.get("input_snapshot_sha256")
    if (
        snapshot_hash
        and present["input-snapshot.json"]
        and digest(paths["input-snapshot.json"]) != snapshot_hash
    ):
        problems.append("input snapshot hash mismatch")
    elif not snapshot_hash:
        warnings.append(
            "input snapshot has no execution-recorded hash (legacy or incomplete record)"
        )
    resources = snapshot.get("resources", {})
    if not isinstance(resources, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in resources.items()
    ):
        problems.append("snapshot.resources must map resource names to hashes")
        resources = {}
    shared_paths = (
        "TOOL.md",
        "docs/framework/shared-rules.md",
        "framework/shared-rules.md",
    )
    if not any(path in resources for path in shared_paths):
        warnings.append(
            "shared rules absent from snapshot (legacy or incomplete assembly); do not rewrite old runs"
        )
    return resources


def read_events(paths, present, problems, warnings):
    trace = (
        scan_events(paths["events.jsonl"])
        if present["events.jsonl"]
        else {
            "event_counts": {},
            "event_index": [],
            "turn_completed": False,
            "error_events": [],
            "item_notices": [],
            "invalid_event_lines": [],
        }
    )
    if trace["invalid_event_lines"]:
        problems.append(
            "invalid JSONL events at lines "
            + ",".join(map(str, trace["invalid_event_lines"]))
        )
    if not trace["event_counts"]:
        warnings.append("events.jsonl has no parseable events")
    if trace["error_events"]:
        warnings.append("error/failure events present; inspect raw event lines")
    if trace["item_notices"]:
        warnings.append("item-level error notices present; inspect raw event lines")
    return trace


def verify_execution(execution, trace, paths, present, problems, warnings):
    # Even a complete declaration is not verified by this reader.
    warnings.append(
        "CLI events are not a full OS audit; action coverage cannot be verified here"
    )
    if execution.get("status") in ("timeout", "cancelled"):
        warnings.append(
            "stop was requested; this record does not prove remote work was cancelled"
        )
    if execution.get("status") in ("preflight", "running") or not execution.get(
        "ended_at"
    ):
        warnings.append("record is unfinished or has no end timestamp")
    command = execution.get("command", [])
    if not isinstance(command, list) or not all(
        isinstance(value, str) for value in command
    ):
        problems.append("execution.command must be a string array")
        command = []
    answer_present = present["answer.txt"] and bool(
        paths["answer.txt"].read_text(encoding="utf-8").strip()
    )
    valid_completion = all(
        (
            execution.get("returncode") == 0,
            trace["turn_completed"],
            answer_present,
            not trace["error_events"],
            not trace["invalid_event_lines"],
        )
    )
    if execution.get("status") == "completed_not_reviewed" and not valid_completion:
        problems.append("completed status contradicts exit/answer/events")
    return command, answer_present


def inspect_run(directory):
    directory = directory.resolve()
    if not directory.is_dir():
        raise ValueError("run directory does not exist")
    problems, warnings = [], []
    paths = {name: local_path(directory, name) for name in REQUIRED + OPTIONAL}
    present = {name: path.is_file() for name, path in paths.items()}
    for name in REQUIRED:
        if not present[name]:
            problems.append("missing " + name)
    execution = load(paths["execution.json"]) if present["execution.json"] else {}
    snapshot = (
        load(paths["input-snapshot.json"]) if present["input-snapshot.json"] else {}
    )
    if not isinstance(execution, dict):
        problems.append("execution.json is not an object")
        execution = {}
    if not isinstance(snapshot, dict):
        problems.append("input-snapshot.json is not an object")
        snapshot = {}
    hash_check = verify_outputs(execution, paths, present, problems, warnings)
    resources = verify_inputs(execution, snapshot, paths, present, problems, warnings)
    trace = read_events(paths, present, problems, warnings)
    command, answer_present = verify_execution(
        execution, trace, paths, present, problems, warnings
    )
    return {
        "schema": 1,
        "status": "invalid" if problems else "warning",
        "directory": str(directory),
        "execution_status": execution.get("status", "unknown"),
        "semantic_grade": "not_assessed_by_this_checker",
        "recorded_semantic_grade": execution.get("semantic_grade", "unknown"),
        "action_coverage": execution.get("action_coverage", "unknown"),
        "declared_configuration": declared_configuration(command),
        "resources": resources,
        "observed_events": {**trace, "answer_present": answer_present},
        "event_counts": trace["event_counts"],
        "present": present,
        "hash_check": hash_check,
        "problems": problems,
        "warnings": warnings,
    }


def escape_markdown(value):
    # Escape untrusted field text instead of interpreting it as Markdown.
    return (
        json.dumps(value, ensure_ascii=False)
        .replace("`", "\\`")
        .replace("<", "&lt;")
        .replace("]", "\\]")
        .replace("[", "\\[")
    )


def render_overview(result):
    lines = [
        "# 运行概览（自动生成，不是评测结论）",
        "",
        "- 记录检查：" + escape_markdown(result["status"]),
        "- 实际执行状态：" + escape_markdown(result.get("execution_status", "unknown")),
        "- 动作覆盖声明：" + escape_markdown(result.get("action_coverage", "unknown")),
        "- 模型语义：本检查器不评判；成功退出不是行为通过。",
        "",
        "## 实际装配资源（准备时哈希，不证明模型遵守）",
        "",
    ]
    lines += [
        "- " + escape_markdown(name) + " — " + escape_markdown(value)
        for name, value in result.get("resources", {}).items()
    ]
    lines += ["", "## 请求的宿主配置（不证明执行限制已生效）", ""]
    lines += [
        "- " + key + ": " + escape_markdown(value)
        for key, value in result.get("declared_configuration", {}).items()
    ]
    lines += [
        "",
        "## 已观察事件",
        "",
        "类型计数：" + escape_markdown(result.get("event_counts", {})),
        "",
    ]
    observed = result.get("observed_events", {})
    for key in (
        "turn_completed",
        "answer_present",
        "error_events",
        "item_notices",
        "invalid_event_lines",
    ):
        lines.append("- " + key + ": " + escape_markdown(observed.get(key)))
    lines += ["", "## 缺失、变化和限制", ""]
    lines += ["- 问题：" + escape_markdown(item) for item in result.get("problems", [])]
    lines += ["- 提醒：" + escape_markdown(item) for item in result.get("warnings", [])]
    lines += [
        "",
        "详细动作与来源看同目录 events.jsonl / actions.txt；具体错误看 stderr.txt。",
        "本页可重建；原始文件与 execution.json 不因查看而修改。",
        "",
    ]
    return "\n".join(lines)


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="one host run directory (read only)")
    parser.add_argument(
        "--json", action="store_true", help="emit machine-readable JSON"
    )
    args = parser.parse_args(argv)
    try:
        result = inspect_run(args.run)
    except (OSError, ValueError) as exc:
        result = {"status": "invalid", "problems": [str(exc)]}
    if args.json:
        sys.stdout.writelines((json.dumps(result, ensure_ascii=False, indent=2), "\n"))
    else:
        sys.stdout.writelines((render_overview(result), "\n"))
    return 1 if result["status"] == "invalid" else 2


if __name__ == "__main__":
    sys.exit(main())
