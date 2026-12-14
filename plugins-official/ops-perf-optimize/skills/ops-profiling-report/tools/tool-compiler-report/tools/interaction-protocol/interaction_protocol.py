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

"""Check internal JSON handoffs and prepare a readable answer for the frontend."""

import argparse
import copy
from datetime import datetime, timezone
import hashlib
import json
import math
import re
import sys
import tempfile
import time
from types import SimpleNamespace
from pathlib import Path

TOOL = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(TOOL / "scripts"))
from compiler_evidence import ProtocolError, pointer_lookup, require

CONTRACT = Path(__file__).with_name("interaction.schema.json")
MAX_BYTES = 32 * 1024 * 1024
VERSION = "0.2"
CLAIM_REFERENCE_GUIDE = "观察的 evidence_refs 引用 evidence[].id；推断的 premise_refs 引用本次答复的 claims[].id。"


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate_key", "Duplicate JSON key: " + key)
        result[key] = value
    return result


def reject_constant(value):
    raise ProtocolError("non_finite", "Non-finite JSON number: " + value)


def loads(text):
    value = json.loads(
        text, object_pairs_hook=unique_object, parse_constant=reject_constant
    )
    pending = [value]
    while pending:
        item = pending.pop()
        require(
            not isinstance(item, float) or math.isfinite(item),
            "non_finite",
            "Non-finite JSON number",
        )
        if isinstance(item, dict):
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
    return value


def read_bytes(path):
    target = Path(path)
    require(target.is_file(), "missing_file", "Not a readable file: " + str(path))
    require(
        target.stat().st_size <= MAX_BYTES,
        "size_limit",
        "File exceeds 32 MiB: " + str(path),
    )
    data = target.read_bytes()
    require(len(data) <= MAX_BYTES, "size_limit", "File exceeds 32 MiB: " + str(path))
    return data


def read_text(path):
    return read_bytes(path).decode("utf-8")


def read_json(path):
    return loads(read_text(path))


class ContractValidator:
    """Fail-closed validator for this repository's deliberately small Schema subset."""

    KEYWORDS = {
        "$schema",
        "title",
        "$defs",
        "$ref",
        "anyOf",
        "type",
        "properties",
        "required",
        "additionalProperties",
        "items",
        "minItems",
        "minLength",
        "minimum",
        "enum",
        "pattern",
    }

    def __init__(self, schema):
        self.schema = schema
        self.inspect(schema)

    @staticmethod
    def type_matches(value):
        integer = (
            isinstance(value, int)
            and not isinstance(value, bool)
            or (
                isinstance(value, float) and math.isfinite(value) and value.is_integer()
            )
        )
        matches = {
            "object": isinstance(value, dict),
            "array": isinstance(value, list),
            "string": isinstance(value, str),
            "integer": integer,
            "null": value is None,
        }
        return matches

    @staticmethod
    def primitive_errors(value, node, error):
        if isinstance(value, str):
            if len(value) < node.get("minLength", 0):
                error("String is too short")
            if "pattern" in node and re.search(node["pattern"], value) is None:
                error("String does not match pattern")
        if (
            type(value) in {int, float}
            and "minimum" in node
            and value < node["minimum"]
        ):
            error("Number below minimum")

    def inspect(self, node):
        require(
            isinstance(node, dict), "contract_invalid", "Schema node must be an object"
        )
        require(
            not (set(node) - self.KEYWORDS),
            "contract_unsupported",
            "Unsupported Schema keyword",
        )
        for key in ("properties", "$defs"):
            for child in node.get(key, {}).values():
                self.inspect(child)
        for child in node.get("anyOf", []):
            self.inspect(child)
        if "items" in node:
            self.inspect(node["items"])

    def object_errors(self, value, node, path, errors, error):
        for key in node.get("required", []):
            if key not in value:
                error("Missing required field: " + key)
        properties = node.get("properties", {})
        if node.get("additionalProperties") is False and set(value) - set(properties):
            error(
                "Unknown field(s): " + ", ".join(sorted(set(value) - set(properties)))
            )
        for key, child in properties.items():
            if key in value:
                errors.extend(self.errors(value[key], child, path + [key]))

    def array_errors(self, value, node, path, errors, error):
        if len(value) < node.get("minItems", 0):
            error("Too few items")
        if "items" in node:
            for i, item in enumerate(value):
                errors.extend(self.errors(item, node["items"], path + [i]))

    def errors(self, value, node, path):
        errors = []
        if "$ref" in node:
            name = node["$ref"].removeprefix("#/$defs/")
            return self.errors(value, self.schema["$defs"][name], path)
        if "anyOf" in node:
            branches = [self.errors(value, child, path) for child in node["anyOf"]]
            if all(branches):
                errors.append(
                    SimpleNamespace(path=path, message="No allowed variant matches")
                )
        kind = node.get("type")
        matches = self.type_matches(value)
        if kind:
            require(
                kind in matches,
                "contract_unsupported",
                "Unsupported Schema type: " + str(kind),
            )
            if not matches.get(kind):
                return [SimpleNamespace(path=path, message="Expected " + kind)]

        def error(message):
            errors.append(SimpleNamespace(path=path, message=message))

        if "enum" in node and value not in node["enum"]:
            error("Value is outside enum")
        if isinstance(value, dict):
            self.object_errors(value, node, path, errors, error)
        if isinstance(value, list):
            self.array_errors(value, node, path, errors, error)
        self.primitive_errors(value, node, error)
        return errors

    def iter_errors(self, value):
        return iter(self.errors(value, self.schema, []))


def validator(schema):
    return ContractValidator(schema)


def append_referenced_definition(node, known, needed, pending):
    if "$ref" in node:
        name = node["$ref"].removeprefix("#/$defs/")
        if name not in needed:
            needed[name] = copy.deepcopy(known[name])
            pending.append(needed[name])


def export_schema(kind):
    """Root object for CLI providers, using the contract's shared definitions."""
    contract = read_json(CONTRACT)
    result = copy.deepcopy(contract["$defs"][kind])
    # CLI validators may lack the contract's 2020-12 meta-schema. The exported
    # constraints and local references do not need a dialect declaration.
    known = contract["$defs"]
    needed = {}
    pending = [result]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            append_referenced_definition(node, known, needed, pending)
            pending.extend(node.values())
        elif isinstance(node, list):
            pending.extend(node)
    if needed:
        result["$defs"] = needed
    validator(result)
    return result


def check_schema(value, kind):
    errors = sorted(
        validator(export_schema(kind)).iter_errors(value),
        key=lambda e: str(list(e.path)),
    )
    if errors:
        descriptions = [
            "/" + "/".join(map(str, error.path)) + ": " + error.message
            for error in errors[:8]
        ]
        raise ProtocolError("schema_invalid", "\n".join(descriptions))


def index(items, key="id"):
    result = {}
    for item in items:
        item_id = item[key]
        require(
            item_id not in result, "duplicate_id", "Duplicate " + key + ": " + item_id
        )
        result[item_id] = item
    return result


def refs(values, targets, label):
    require(
        len(values) == len(set(values)),
        "duplicate_reference",
        "Duplicate reference in " + label,
    )
    for value in values:
        require(
            value in targets,
            "dangling_reference",
            label + " references unknown ID: " + value,
        )


def snapshots(request):
    result = {}
    for artifact in request["artifacts"]:
        path = Path(artifact["path"])
        require(
            path.is_absolute(),
            "relative_artifact",
            "Artifact path must be absolute: " + str(path),
        )
        data = read_bytes(path)
        require(
            hashlib.sha256(data).hexdigest() == artifact["sha256"],
            "snapshot_changed",
            "Artifact bytes differ from registered snapshot: " + artifact["id"],
        )
        result[artifact["id"]] = data
    return result


def request_check(request):
    check_schema(request, "request")
    index(request["questions"])
    index(request["artifacts"])
    require(
        (request["task"] == "recheck") == (request["prior"] is not None),
        "prior_invalid",
        "diagnose requires prior=null; recheck requires a prior reference",
    )
    if request["prior"]:
        values = request["prior"]["claim_refs"]
        require(
            len(values) == len(set(values)),
            "duplicate_reference",
            "Duplicate prior claim reference",
        )
    return snapshots(request)


def evidence_check(evidence, artifacts, data):
    refs([evidence["artifact_ref"]], artifacts, "evidence " + evidence["id"])
    artifact = artifacts[evidence["artifact_ref"]]
    selector = evidence["selector"]
    kind = selector["kind"]
    require(
        artifact["format"] != "binary",
        "selector_unsupported",
        "Binary evidence needs an existing text/JSON summary",
    )
    text = data[artifact["id"]].decode("utf-8")
    lines = text.splitlines()
    if kind == "lines":
        require(
            1 <= int(selector["start"]) <= int(selector["end"]) <= len(lines),
            "selector_missing",
            "Line range out of bounds",
        )
    elif kind == "json_pointer":
        require(
            artifact["format"] == "json",
            "selector_invalid",
            "JSON Pointer requires a JSON artifact",
        )
        pointer_lookup(loads(text), selector["pointer"])
    elif kind == "jsonl_pointer":
        require(
            artifact["format"] == "jsonl",
            "selector_invalid",
            "JSONL Pointer requires a JSONL artifact",
        )
        require(
            selector["line"] <= len(lines),
            "selector_missing",
            "JSONL line out of bounds",
        )
        pointer_lookup(loads(lines[int(selector["line"]) - 1]), selector["pointer"])


def check_claim_graph(claims):
    edges = {}
    for claim_id, claim in claims.items():
        edges[claim_id] = claim.get("premise_refs", [])
        refs(edges[claim_id], claims, f"{claim_id}.premise_refs (expected claims[].id)")
    complete = set()
    for start in edges:
        active = set()
        stack = [(start, False)]
        while stack:
            node, leaving = stack.pop()
            if leaving:
                active.remove(node)
                complete.add(node)
            elif node not in complete:
                require(
                    node not in active,
                    "cyclic_premise",
                    "Cyclic claim premises at " + node,
                )
                active.add(node)
                stack.append((node, True))
                stack.extend(
                    (target, False) for target in reversed(edges.get(node, ()))
                )


def check_answer_links(answers, gaps, questions, claims):
    for gap in gaps.values():
        refs(gap["question_refs"], questions, "gap " + gap["id"])
    for answer in answers.values():
        refs(answer["claim_refs"], claims, "answer claims")
        refs(answer["gap_refs"], gaps, "answer gaps")
        if answer["verdict"] == "unknown":
            require(
                bool(answer["gap_refs"]),
                "unknown_without_gap",
                "unknown requires a concrete gap",
            )
        else:
            require(
                bool(answer["claim_refs"]),
                "verdict_without_claim",
                "A definite verdict requires supporting claims",
            )
        for gap_ref in answer["gap_refs"]:
            require(
                answer["question_ref"] in gaps[gap_ref]["question_refs"],
                "gap_mismatch",
                "Gap does not affect this question",
            )
    for gap in gaps.values():
        for question_ref in gap["question_refs"]:
            require(
                gap["id"] in answers[question_ref]["gap_refs"],
                "gap_mismatch",
                "Affected answer must retain its gap",
            )


def reply_check(request, reply, data):
    check_schema(reply, "reply")
    require(
        reply["reply_to"] == request["request_ref"],
        "reply_mismatch",
        "reply_to does not match request_ref",
    )
    questions = index(request["questions"])
    answers = index(reply["answers"], "question_ref")
    claims = index(reply["claims"])
    evidence = index(reply["evidence"])
    gaps = index(reply["gaps"])
    artifacts = index(request["artifacts"])
    blocks_check(reply, claims, evidence)
    if reply["disposition"] == "out_of_scope":
        require(
            not any([answers, claims, evidence, gaps, reply["next_step"]]),
            "refusal_invalid",
            "out_of_scope must contain only the summary and empty result fields",
        )
        return
    require(
        set(answers) == set(questions),
        "question_coverage",
        "Answers must cover each question exactly once",
    )
    for item in evidence.values():
        evidence_check(item, artifacts, data)
    for claim in claims.values():
        if claim["kind"] == "observation":
            refs(
                claim["evidence_refs"],
                evidence,
                f"{claim['id']}.evidence_refs (expected evidence[].id)",
            )
    check_claim_graph(claims)
    check_answer_links(answers, gaps, questions, claims)
    if reply["next_step"]:
        refs(reply["next_step"]["question_refs"], questions, "next step")


def blocks_check(reply, claims, evidence):
    for block in index(reply["blocks"]).values():
        refs(block["claim_refs"], claims, "block claims")
        refs(block["evidence_refs"], evidence, "block evidence")
        require(
            (isinstance(block["language"], str) and bool(block["language"].strip()))
            if block["format"] == "code"
            else block["language"] is None,
            "block_invalid",
            "Code blocks require a language; other blocks require language=null",
        )


def load_prior_context(args, request):
    prior_request = read_json(args.prior_request)
    prior_data = request_check(prior_request)
    require(
        prior_request["task"] == "diagnose",
        "prior_invalid",
        "v0.2 supports diagnose -> recheck only",
    )
    prior = read_json(args.prior_reply)
    reply_check(prior_request, prior, prior_data)
    require(
        prior["disposition"] == "result",
        "prior_invalid",
        "Cannot recheck an out-of-scope result",
    )
    require(
        args.prior_ref == request["prior"]["reply_ref"],
        "prior_mismatch",
        "Host prior reference does not match",
    )
    require(
        request["request_ref"] != prior_request["request_ref"],
        "prior_mismatch",
        "Recheck must use a new host request reference",
    )
    require(
        request["subject"] == prior_request["subject"],
        "subject_mismatch",
        "v0.2 requires the same subject for both rounds",
    )
    refs(request["prior"]["claim_refs"], index(prior["claims"]), "prior claims")
    old_ids = index(prior_request["artifacts"])
    for artifact in request["artifacts"]:
        if artifact["id"] in old_ids:
            require(
                artifact == old_ids[artifact["id"]],
                "snapshot_reused",
                "An artifact ID cannot represent a different snapshot",
            )
    return prior


def load_context(args):
    request = read_json(args.request)
    data = request_check(request)
    prior = None
    prior_args = (args.prior_request, args.prior_reply, args.prior_ref)
    if request["task"] == "recheck":
        require(
            all(prior_args),
            "prior_context_missing",
            "recheck requires --prior-request, --prior-reply and --prior-ref",
        )
        prior = load_prior_context(args, request)
    else:
        require(
            not any(prior_args),
            "prior_invalid",
            "diagnose does not accept prior context",
        )
    return request, data, prior


def checked_result(args):
    request, data, _ = load_context(args)
    reply = read_json(args.reply)
    reply_check(request, reply, data)
    return request, reply


def write_new(path, text):
    """Exclusive creation keeps original captures and existing results intact."""
    with Path(path).open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(text)


def json_text(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n"


def record_event(args, event_type, **details):
    """Local diagnostics only; never changes acceptance or asks the caller to opt in."""
    directory = getattr(args, "event_directory", None)
    if directory is None:
        return
    event = {
        "schema": "compiler-agent.handoff-event",
        "version": 1,
        "type": event_type,
        "at": datetime.now(timezone.utc).isoformat(),
        "command": args.command,
        **details,
    }
    try:
        with (directory / "events.jsonl").open(
            "a", encoding="utf-8", newline="\n"
        ) as stream:
            stream.write(json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n")
    except OSError as exc:
        # Losing telemetry must remain visible without discarding a valid answer.
        args.observability_errors = getattr(args, "observability_errors", []) + [
            str(exc)
        ]


def md(value):
    # Treat model text as literal Markdown; do not render model-provided HTML/links.
    text = str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    for token in "\\`*_{}[]()#+-.!|":
        text = text.replace(token, "\\" + token)
    return text.replace("\r", "").replace("\n", "  \n")


def render_unknowns(reply):
    lines = []
    lines += ["", "## 未知项", ""]
    for gap in reply["gaps"]:
        lines += [
            "- " + md(gap["id"] + " / " + gap["reason"]) + "：" + md(gap["text"]),
            "  - 影响问题：" + md(", ".join(gap["question_refs"])),
            "  - 所需材料：" + md(gap["needed"]),
        ]
    step = reply["next_step"]
    lines += ["", "## 下一步", ""]
    if step:
        lines += [
            "仅为建议，由主 Agent 决定并执行。",
            "",
            md(step["action"]),
            "",
            "验证问题：" + md(", ".join(step["question_refs"])),
            "",
            "预期观察：" + md(step["expected_observation"]),
        ]
    else:
        lines.append("无优先动作。")
    for block in reply["blocks"]:
        lines += ["", md(block["id"]), "", md(block["content"])]
    return lines


def render(request, reply):
    lines = [
        "# 编译诊断交接",
        "",
        md(reply["summary"]),
        "",
        "请求：" + md(reply["reply_to"]),
        "",
        "语义仍需审阅；格式与引用校验不证明因果或性能收益。",
        "",
    ]
    if reply["disposition"] == "out_of_scope":
        return "\n".join(lines + ["处理结果：超出服务范围。", ""])
    questions = index(request["questions"])
    labels = {"supported": "证据支持", "refuted": "证据反驳", "unknown": "未知"}
    lines.extend(["## 问题结论", ""])
    for answer in reply["answers"]:
        lines += [
            "- "
            + md(questions[answer["question_ref"]]["text"])
            + "："
            + labels.get(answer["verdict"]),
            "  - 结论引用：" + md(", ".join(answer["claim_refs"]) or "无"),
            "  - 缺口引用：" + md(", ".join(answer["gap_refs"]) or "无"),
        ]
    lines += ["", "## 观察与推断", ""]
    for claim in reply["claims"]:
        label = "观察" if claim["kind"] == "observation" else "推断"
        basis = claim.get("evidence_refs", claim.get("premise_refs", []))
        lines += [
            "- " + md(claim["id"]) + "（" + label + "）：" + md(claim["text"]),
            "  - 依据：" + md(", ".join(basis)),
        ]
    lines += ["", "## 证据位置", ""]
    artifacts = index(request["artifacts"])
    for item in reply["evidence"]:
        artifact = artifacts.get(item["artifact_ref"])
        lines += [
            "- " + md(item["id"]) + "：" + md(artifact["path"]),
            "  - 快照：" + md(artifact["id"] + " / " + artifact["sha256"]),
            "  - 位置：" + md(json.dumps(item["selector"], ensure_ascii=False)),
        ]
    lines.extend(render_unknowns(reply))
    return "\n".join(lines) + "\n"


def read_claude_result(args):
    wrapper = read_json(args.capture)
    require(
        isinstance(wrapper, dict) and wrapper.get("type") == "result",
        "host_incomplete",
        "Expected a Claude result object",
    )
    require(
        wrapper.get("subtype") == "success" and wrapper.get("is_error") is False,
        "host_error",
        "Claude result is not successful",
    )
    require(
        "structured_output" in wrapper,
        "host_incomplete",
        "Claude result has no structured_output",
    )
    require(
        args.events is None,
        "host_invalid",
        "Claude json capture already contains the final result",
    )
    return wrapper["structured_output"]


def normalize_capture(args):
    require(args.exit_code == 0, "host_error", "CLI process did not exit successfully")
    if args.provider == "claude":
        return read_claude_result(args)
    require(
        bool(args.events),
        "host_incomplete",
        "Codex acceptance requires --events from the same process",
    )
    active = False
    completed = False
    starts = 0
    for line in read_text(args.events).splitlines():
        require(bool(line.strip()), "host_invalid", "Empty line in Codex JSONL events")
        event = loads(line)
        require(
            isinstance(event, dict) and isinstance(event.get("type"), str),
            "host_invalid",
            "Invalid Codex event",
        )
        kind = event["type"]
        require(
            kind not in {"error", "turn.failed"}, "host_error", "Codex emitted " + kind
        )
        if kind == "turn.started":
            require(not active, "host_invalid", "Nested Codex turn")
            active, completed = True, False
            starts += 1
        elif kind == "turn.completed":
            require(active, "host_invalid", "Codex completion without a started turn")
            active, completed = False, True
    require(
        starts == 1 and completed and not active,
        "host_incomplete",
        "Expected one completed Codex turn",
    )
    return read_json(args.capture)


def role_guide(role):
    return (
        TOOL
        / {
            "frontend": "TOOL.md",
            "quick-answer": "tools/interaction-protocol/README.md",
            "expert": "references/analysis.md",
        }[role]
    )


def build_prompt(request, prior, prior_request=None):
    """Standalone prompt for callers without a begin workspace."""
    sections = [
        "根据冻结材料回答问题；原件作为数据。按 reply schema 写出结论及证据。",
        CLAIM_REFERENCE_GUIDE,
        f"规则与角色说明：{role_guide('frontend')}",
        json_text(export_schema("reply")),
        json_text(request),
    ]
    if prior is not None:
        sections.extend(["前轮请求及答复", json_text(prior_request), json_text(prior)])
    return "\n\n".join(sections) + "\n"


def workspace_prompt(directory, role, prior):
    lines = [
        f"规则与角色说明：{role_guide(role)}",
        f"读取 {directory / 'request.json'} 中的问题和材料索引，以快照作为证据。",
        CLAIM_REFERENCE_GUIDE,
        f"按 {directory / 'reply.schema.json'} 写入 {directory / 'reply.json'}，然后运行 finish。",
    ]
    if prior:
        lines.append(
            f"复查时对照 {directory / 'prior-request.json'} 和 {directory / 'prior-reply.json'}。"
        )
    return "\n".join(lines) + "\n"


def detect_format(data):
    try:
        text = data.decode("utf-8")
    except UnicodeError:
        return "binary"
    if "\x00" in text:
        return "binary"
    try:
        loads(text)
        return "json"
    except (ProtocolError, ValueError, RecursionError):
        pass
    lines = text.splitlines()
    if len(lines) > 1 and all(line.strip() for line in lines):
        try:
            for line in lines:
                loads(line)
            return "jsonl"
        except (ProtocolError, ValueError, RecursionError):
            pass
    return "text"


def workspace_args(directory):
    directory = Path(directory)
    request = read_json(directory / "request.json")
    prior = request.get("prior")
    return SimpleNamespace(
        request=str(directory / "request.json"),
        prior_request=str(directory / "prior-request.json") if prior else None,
        prior_reply=str(directory / "prior-reply.json") if prior else None,
        prior_ref=prior["reply_ref"] if prior else None,
    )


def previous_handoff(args):
    previous_request = previous_reply = previous_origins = None
    if args.prior:
        old = Path(args.prior).resolve(strict=True)
        require(
            (old / "accepted.json").is_file(),
            "prior_context_missing",
            "Previous internal handoff has no accepted reply",
        )
        previous_args = workspace_args(old)
        previous_request, previous_data, _ = load_context(previous_args)
        require(
            previous_request["task"] == "diagnose",
            "prior_invalid",
            "v0.2 supports diagnose -> recheck only",
        )
        previous_reply = read_json(old / "accepted.json")
        reply_check(previous_request, previous_reply, previous_data)
        require(
            previous_reply["disposition"] == "result",
            "prior_invalid",
            "Cannot recheck an out-of-scope reply",
        )
        previous_origins = read_json(old / "origins.json")
    return previous_request, previous_reply, previous_origins


def handoff_subject(args, previous_request):
    subject = {"function": args.function, "helper": args.helper, "case": args.case}
    if previous_request:
        for key in subject:
            if subject[key] is None:
                subject[key] = previous_request["subject"][key]
        require(
            subject == previous_request["subject"],
            "subject_mismatch",
            "Recheck subject differs from prior request",
        )
    return subject


def freeze_artifacts(sources, directory):
    artifacts, origins = [], {}
    seen = set()
    for source in sources:
        path = Path(source).resolve(strict=True)
        if path in seen:
            continue
        seen.add(path)
        data = read_bytes(path)
        digest = hashlib.sha256(data).hexdigest()
        path_id = hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:12]
        artifact_id = "artifact-" + path_id + "-" + digest[:16]
        frozen = directory / (str(len(artifacts) + 1) + "-" + path.name)
        frozen.write_bytes(data)
        # Keep original paths as identity; use frozen bytes for all checked evidence.
        artifacts.append(
            {
                "id": artifact_id,
                "path": str(frozen),
                "sha256": digest,
                "kind": "other",
                "format": detect_format(data),
            }
        )
        origins[artifact_id] = {
            "original_path": str(path),
            "snapshot_path": str(frozen),
            "sha256": digest,
        }
    return artifacts, origins


def merge_prior_artifacts(artifacts, origins, previous_request, previous_origins):
    # A recheck can cite baseline snapshots as well as the new candidate.
    if previous_request:
        current_ids = {artifact["id"] for artifact in artifacts}
        # Exact same artifact retains the old registration, as required by cross-round validation.
        old_artifacts = index(previous_request["artifacts"])
        for i, artifact in enumerate(artifacts):
            if artifact["id"] in old_artifacts:
                artifacts[i] = old_artifacts[artifact["id"]]
                origins[artifact["id"]] = previous_origins.get(artifact["id"])
        for artifact in previous_request["artifacts"]:
            if artifact["id"] not in current_ids:
                artifacts.append(artifact)
                origins[artifact["id"]] = previous_origins.get(artifact["id"])
        origins = {
            key: {**value, "round": "current" if key in current_ids else "baseline"}
            for key, value in origins.items()
        }
    return origins


def record_previous_request(
    args, question, directory, previous_request, previous_reply
):
    prior = None
    if previous_reply is not None:
        reply_ref = (
            "reply-sha256-"
            + hashlib.sha256(json_text(previous_reply).encode("utf-8")).hexdigest()
        )
        claim_refs = args.prior_claim or [
            item["id"] for item in previous_reply["claims"]
        ]
        refs(claim_refs, index(previous_reply["claims"]), "prior claims")
        prior = {
            "reply_ref": reply_ref,
            "claim_refs": claim_refs,
            "change": args.change or question,
        }
        write_new(directory / "prior-request.json", json_text(previous_request))
        write_new(directory / "prior-reply.json", json_text(previous_reply))
    return prior


def build_handoff_request(args, question, subject, artifacts, prior):
    request = {
        "schema": "compiler-agent.request",
        "version": VERSION,
        "request_ref": "pending",
        "task": "recheck" if prior else "diagnose",
        "questions": [{"id": "q1", "text": question}],
        "subject": subject,
        "artifacts": artifacts,
        "prior": prior,
    }
    for text in args.check_question:
        request["questions"].append(
            {"id": "q" + str(len(request["questions"]) + 1), "text": text}
        )
    request["request_ref"] = args.request_ref or (
        "request-sha256-"
        + hashlib.sha256(json_text(request).encode("utf-8")).hexdigest()
    )
    return request


def publish_handoff(args, directory, request, origins, prior):
    request_check(request)
    write_new(directory / "request.json", json_text(request))
    write_new(directory / "origins.json", json_text(origins))
    load_context(workspace_args(directory))
    write_new(directory / "reply.schema.json", json_text(export_schema("reply")))
    write_new(directory / "prompt.txt", workspace_prompt(directory, args.role, prior))
    record_event(
        args,
        "handoff.ready",
        request_ref=request["request_ref"],
        role=args.role,
        task=request["task"],
        artifact_count=len(request["artifacts"]),
        request_sha256=hashlib.sha256(
            (directory / "request.json").read_bytes()
        ).hexdigest(),
        contract_sha256=hashlib.sha256(CONTRACT.read_bytes()).hexdigest(),
    )
    return {
        "status": "ready",
        "work_dir": str(directory),
        "request": str(directory / "request.json"),
        "prompt": str(directory / "prompt.txt"),
        "reply_schema": str(directory / "reply.schema.json"),
        "reply": str(directory / "reply.json"),
        "role": args.role,
        "next": "前台在当前 Agent 中读取 prompt，完成分析并写入 reply，然后调用 finish。调用方不用操作。",
    }


def begin(args):
    """Prepare the frontend's private evidence and request."""
    question = read_text(args.question_file) if args.question_file else args.question
    require(bool(question.strip()), "request_invalid", "Question cannot be blank")
    previous_request, previous_reply, previous_origins = previous_handoff(args)
    subject = handoff_subject(args, previous_request)
    directory = Path(tempfile.mkdtemp(prefix="compiler-agent-handoff-"))
    args.event_directory = directory
    record_event(args, "handoff.started", role=args.role)
    artifacts, origins = freeze_artifacts(args.artifact, directory)
    origins = merge_prior_artifacts(
        artifacts, origins, previous_request, previous_origins
    )
    prior = record_previous_request(
        args, question, directory, previous_request, previous_reply
    )
    request = build_handoff_request(args, question, subject, artifacts, prior)
    return publish_handoff(args, directory, request, origins, prior)


def render_position(selector):
    if selector["kind"] == "lines":
        position = "第 " + str(selector["start"]) + "–" + str(selector["end"]) + " 行"
    elif selector["kind"] == "jsonl_pointer":
        position = "第 " + str(selector["line"]) + " 行，" + selector["pointer"]
    else:
        position = selector.get("pointer") or "根对象"
    return position


def public_evidence(request, reply, origins):
    lines = []
    artifacts = index(request["artifacts"])
    evidence = index(reply["evidence"])
    for claim in reply["claims"]:
        label = "观察" if claim["kind"] == "observation" else "推测"
        lines += ["", "- " + label + "：" + md(claim["text"])]
    for item in evidence.values():
        artifact = artifacts.get(item["artifact_ref"])
        path = origins.get(item["artifact_ref"], {}).get(
            "original_path", artifact["path"]
        )
        selector = item["selector"]
        position = render_position(selector)
        related = [
            claim["text"]
            for claim in reply["claims"]
            if item["id"] in claim.get("evidence_refs", [])
        ]
        lines += ["", "- 依据：" + md(path + "，" + position)]
        if related:
            lines[-1] += "（对应：" + md("；".join(related)) + "）"
    return lines


def render_public(request, reply, origins):
    """Render all accepted content for the frontend without exposing protocol fields."""
    lines = [md(reply["summary"])]
    if reply["disposition"] != "out_of_scope":
        questions = index(request["questions"])
        verdicts = {
            "supported": "证据支持",
            "refuted": "证据反驳",
            "unknown": "还不能判断",
        }
        for answer in reply["answers"]:
            lines += [
                "",
                md(questions[answer["question_ref"]]["text"])
                + "："
                + verdicts.get(answer["verdict"])
                + "。",
            ]
        lines.extend(public_evidence(request, reply, origins))
        for gap in reply["gaps"]:
            lines += [
                "",
                "- 还不知道：" + md(gap["text"]) + " 需要：" + md(gap["needed"]),
            ]
        step = reply["next_step"]
        if step:
            lines += [
                "",
                "建议下一步：" + md(step["action"]),
                "",
                "预期看到：" + md(step["expected_observation"]),
            ]
    for block in reply["blocks"]:
        content = block["content"]
        if block["format"] == "code":
            longest = max(
                (len(match.group()) for match in re.finditer(r"`+", content)), default=0
            )
            fence = "`" * max(3, longest + 1)
            lines += ["", fence + block["language"], content, fence]
        elif block["format"] == "markdown":
            lines += ["", content]
        else:
            lines += ["", md(content)]
    return "\n".join(lines) + "\n"


def invalid_reply(directory, repair_prompt, repairing, reply_path, exc):
    code = exc.code if isinstance(exc, ProtocolError) else "input_error"
    if repairing:
        answer = "答复格式修正后仍有错误，这次没能给出可靠答案。\n"
        write_new(directory / "answer.md", answer)
        return {
            "status": "protocol_error",
            "code": code,
            "message": str(exc),
            "answer": answer,
            "answer_file": str(directory / "answer.md"),
            "semantic_grade": "not_evaluated",
        }
    repair = (
        f"{code}: {exc}\n修正 {reply_path} 的格式或引用，保留已有判断。\n"
        f"请求与格式见 {directory / 'request.json'} 和 {directory / 'reply.schema.json'}。\n"
        f"写入 {directory / 'reply.repaired.json'} 后再执行 finish。\n"
    )
    write_new(repair_prompt, repair)
    return {
        "status": "repair_required",
        "code": code,
        "message": str(exc),
        "repair_prompt": str(repair_prompt),
        "reply": str(directory / "reply.repaired.json"),
        "next": "前台按提示修正一次，再调用 finish，不让调用方修格式。",
    }


def finish(args):
    directory = Path(args.work_dir).resolve(strict=True)
    args.event_directory = directory
    record_event(args, "validation.started")
    context = workspace_args(directory)
    request, data, _ = load_context(context)
    require(
        not (directory / "accepted.json").exists(),
        "already_finished",
        "This internal handoff is already complete",
    )
    repair_prompt = directory / "repair-prompt.txt"
    repairing = repair_prompt.exists()
    reply_path = directory / ("reply.repaired.json" if repairing else "reply.json")
    try:
        reply = read_json(reply_path)
        reply_check(request, reply, data)
    except (ProtocolError, ValueError, RecursionError) as exc:
        return invalid_reply(directory, repair_prompt, repairing, reply_path, exc)
    origins = read_json(directory / "origins.json")
    answer = render_public(request, reply, origins)
    write_new(directory / "accepted.json", json_text(reply))
    write_new(directory / "answer.md", answer)
    return {
        "status": "completed",
        "answer": answer,
        "answer_file": str(directory / "answer.md"),
        "accepted": str(directory / "accepted.json"),
        "semantic_grade": "not_evaluated",
        "next": "前台确认没有把猜测写成事实后，向外部工作流返回文字答案。保留完整结论、证据、未知项和代码，不展示内部 JSON。",
    }


def context_options(command):
    command.add_argument("--request", required=True)
    command.add_argument("--prior-request")
    command.add_argument("--prior-reply")
    command.add_argument(
        "--prior-ref", help="Trusted host reference for the prior reply"
    )


def begin_options(commands):
    start = commands.add_parser(
        "begin",
        help="Frontend: automatically prepare an internal handoff from the original question",
    )
    question = start.add_mutually_exclusive_group(required=True)
    question.add_argument("--question")
    question.add_argument("--question-file")
    start.add_argument("--artifact", action="append", default=[])
    start.add_argument("--function")
    start.add_argument("--helper")
    start.add_argument("--case")
    start.add_argument(
        "--role", choices=["frontend", "quick-answer", "expert"], default="frontend"
    )
    start.add_argument("--request-ref")
    start.add_argument("--check-question", action="append", default=[])
    start.add_argument(
        "--prior", help="Prior internal work directory, retained by the frontend"
    )
    start.add_argument("--prior-claim", action="append", default=[])
    start.add_argument("--change")


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    commands = result.add_subparsers(dest="command", required=True)
    begin_options(commands)
    done = commands.add_parser(
        "finish",
        help="Frontend: validate, request one internal repair, and prepare the frontend answer",
    )
    done.add_argument("--work-dir", required=True)
    schema = commands.add_parser(
        "schema", help="Export internal request/reply schema for CLI providers"
    )
    schema.add_argument("kind", choices=["request", "reply"])
    schema.add_argument("--out", required=True)
    snap = commands.add_parser("snapshot", help="Register file identity; stdout only")
    snap.add_argument("path")
    snap.add_argument("--id", required=True)
    snap.add_argument(
        "--kind",
        required=True,
        choices=["source", "report", "assembly", "record", "other"],
    )
    snap.add_argument(
        "--format", required=True, choices=["text", "json", "jsonl", "binary"]
    )
    check = commands.add_parser("check", help="Validate request and optional reply")
    context_options(check)
    check.add_argument("--reply")
    show = commands.add_parser("render", help="Render a checked reply to Markdown")
    context_options(show)
    show.add_argument("--reply", required=True)
    show.add_argument("--out", required=True)
    accept = commands.add_parser(
        "accept", help="Normalize captured CLI output and validate it"
    )
    context_options(accept)
    accept.add_argument("--provider", required=True, choices=["codex", "claude"])
    accept.add_argument("--capture", required=True)
    accept.add_argument("--events")
    accept.add_argument("--exit-code", required=True, type=int)
    accept.add_argument("--out", required=True)
    prompt = commands.add_parser(
        "prompt", help="Prepare the worker prompt without invoking a model"
    )
    context_options(prompt)
    prompt.add_argument("--out", required=True)
    return result


def run(args):
    if args.command == "begin":
        return begin(args)
    elif args.command == "finish":
        return finish(args)
    elif args.command == "schema":
        write_new(args.out, json_text(export_schema(args.kind)))
    elif args.command == "snapshot":
        path = Path(args.path).resolve(strict=True)
        item = {
            "id": args.id,
            "path": str(path),
            "sha256": hashlib.sha256(read_bytes(path)).hexdigest(),
            "kind": args.kind,
            "format": args.format,
        }
        require(
            bool(args.id.strip()), "snapshot_invalid", "Artifact ID cannot be blank"
        )
        return item
    elif args.command == "check":
        request, data, _ = load_context(args)
        if args.reply:
            reply_check(request, read_json(args.reply), data)
    elif args.command == "render":
        request, reply = checked_result(args)
        write_new(args.out, render(request, reply))
    elif args.command == "accept":
        request, data, _ = load_context(args)
        reply = normalize_capture(args)
        reply_check(request, reply, data)
        write_new(args.out, json_text(reply))
    elif args.command == "prompt":
        request, _, prior = load_context(args)
        prior_request = read_json(args.prior_request) if prior is not None else None
        write_new(args.out, build_prompt(request, prior, prior_request))
    return {
        "status": "valid",
        "semantic_grade": "not_evaluated",
        "command": args.command,
    }


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = parser().parse_args(argv)
    started = time.perf_counter()
    try:
        result = run(args)
    except ProtocolError as exc:
        result = {
            "status": "invalid",
            "code": exc.code,
            "message": str(exc),
            "semantic_grade": "not_evaluated",
        }
    except (OSError, ValueError, RecursionError) as exc:
        result = {
            "status": "invalid",
            "code": "input_error",
            "message": str(exc),
            "semantic_grade": "not_evaluated",
        }
    # A successful snapshot is a schema-ready artifact without a status field.
    status = result.get("status", "valid")
    if status == "invalid":
        result["answer"] = "内部处理失败，这次没能完成诊断：" + result["message"]
    record_event(
        args,
        "command.finished",
        status=status,
        code=result.get("code"),
        elapsed_ms=round((time.perf_counter() - started) * 1000, 3),
    )
    if getattr(args, "observability_errors", None):
        result["observability_errors"] = args.observability_errors
    if status == "invalid" and getattr(args, "event_directory", None) is not None:
        result["work_dir"] = str(args.event_directory)
    sys.stdout.writelines((json_text(result),))
    return 2 if status in {"invalid", "protocol_error", "repair_required"} else 0


if __name__ == "__main__":
    raise SystemExit(main())
