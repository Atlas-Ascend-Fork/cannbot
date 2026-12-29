#!/usr/bin/env python3
# ----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# ----------------------------------------------------------------------------------------------------------
"""
Documentation Gate Hook — enforces asc-devkit doc reading before kernel code edits.

Mode: --mode pre       (PreToolUse):  gates Edit/Write to kernel/**/*.{cpp,h}
      --mode post      (PostToolUse): tracks Read calls to asc-devkit/docs/ and asc-devkit/examples/
      --mode skill_post (PostToolUse): tracks precision Skill calls, grants precision edit budget

State files 按 session / 任务分片，写入走原子替换并加文件锁：
    <state_root>/doc_gate/session-<sid>.json            文档覆盖与文档编辑预算
    <state_root>/precision_gate/task-<task_dir>.json    精度门禁（按 output_dir 分片）
    <state_root>/precision_gate/session-<sid>.json      当前任务指针（供 Skill 调用定位分片）

<state_root> = $CANNBOT_STATE_DIR
               → $PROJECT_ROOT 或 $CLAUDE_PROJECT_DIR 下的 .cannbot/state
               （旧版 Claude Code 安装留下的 .claude/hooks/state 还在时沿用）
解析不出工程根时不回落到插件目录：前置门禁拒绝并说明原因，后置记录放行并提示。

Protocol: reads tool invocation JSON from stdin, outputs PreToolUse/PostToolUse response JSON to stdout.
"""

import json
import logging
import os
import sys

from gate_state import (
    active_precision_tasks,
    atomic_write_state,
    canonical_path,
    doc_state_path,
    load_state,
    locked as _locked,
    precision_state_path,
    session_pointer_path,
    try_state_root,
)


_protocol_logger = logging.getLogger("doc_gate.protocol")
_protocol_logger.propagate = False
_protocol_logger.setLevel(logging.INFO)
_protocol_handler = logging.StreamHandler(sys.stdout)
_protocol_handler.setFormatter(logging.Formatter("%(message)s"))
_protocol_logger.addHandler(_protocol_handler)


# ── constants ────────────────────────────────────────────────
# 文档编辑预算：4 类必备文档全部覆盖后授予；用尽后每次重新查阅文档都会补满。
EDIT_BUDGET = 50

# D 类精度门禁：D-1 最多 7 次、D-2 最多 5 次，合计 12 次。
PRECISION_DEBUG_SKILL = "ascendc-precision-debug"
PRECISION_TUNING_SKILL = "tilelang2ascend-precision-tuning"
DEBUG_MAX_CALLS = 7
TUNING_MAX_CALLS = 5
PRECISION_TOTAL_CALLS = DEBUG_MAX_CALLS + TUNING_MAX_CALLS
DEBUG_EDIT_BUDGET = 7
TUNING_EDIT_BUDGET = 5

DOC_STATE_DEFAULT = {"docs_read": [], "edits_remaining": 0}
PRECISION_STATE_DEFAULT = {"d_class_active": False, "edits_allowed": 0}

# 宿主没有注入工程根时的提示：前置门禁必须拒绝，否则状态会写进插件源码目录
_STATE_ROOT_UNRESOLVED_REASON = (
    "[Doc Gate] BLOCKED: 无法确定工程根，门禁状态无处记录\n"
    "\n"
    "宿主没有设置 PROJECT_ROOT / CLAUDE_PROJECT_DIR / CANNBOT_STATE_DIR 中的任何一个。\n"
    "请让宿主在调用 hook 时注入工程根（Claude Code 自带 CLAUDE_PROJECT_DIR，"
    "OpenCode 由 cannbot-gate.ts 注入），或手动 export PROJECT_ROOT=<工程根>。"
)
_STATE_ROOT_UNRESOLVED_CONTEXT = (
    "[Doc Gate] 无法确定工程根（PROJECT_ROOT / CLAUDE_PROJECT_DIR / CANNBOT_STATE_DIR 均未设置），"
    "本次调用未被记录。"
)

# Files under these path segments are considered kernel source code.
KERNEL_SEGMENTS = ("/kernel/", "/op_kernel/", "/op_host/")
KERNEL_EXTENSIONS = (".cpp", ".h", ".hpp", ".cc")

# Files under these path segments are considered documentation.
DOC_SEGMENTS = ("/asc-devkit/docs/", "/asc-devkit/examples/")

# ── foundational doc categories ──────────────────────────────
# Each category has patterns (path substrings) and a human-readable description.
# An agent must read at least ONE doc matching each category to unlock editing.
FOUNDATIONAL_CATEGORIES = {
    "矢量编程流水线指南": {
        # 英文文档目录是 vector_programming/，中文文档目录是 vector_programming_basic_api/
        "patterns": [
            "/simd_operator_impl/vector_programming/",
            "/simd_operator_impl/vector_programming_basic_api/",
        ],
        "desc": "CopyIn→Compute→CopyOut 正确流水线模式",
        "hint": (
            "asc-devkit/docs/zh/guide/operator_practice/simd_operator_impl/vector_programming_basic_api/"
            "basic_vector_operator.md（英文文档在 …/simd_operator_impl/vector_programming/ 下）"
        ),
    },
    "UB缓冲区/TBuf-TQue管理指南": {
        "patterns": [
            "/simd_operator_impl/vector_programming/tbuf_usage.md",
            "/simd_operator_impl/vector_programming_basic_api/tbuf_usage.md",
            "/tpipe_tque_programming/",
        ],
        "desc": "UB 临时缓冲区正确分配与 TQue/TBuf 使用模式",
        "hint": (
            "同目录下的 tbuf_usage.md，或 …/programming_model/ai_core_simd_programming/"
            "tpipe_tque_programming/ 下的文档"
        ),
    },
    "API参考文档": {
        "patterns": [
            "/api/SIMD-API/",
            "/SIMD-API/tensor_api/",
        ],
        "desc": "所用 API 的完整签名、dtype 支持矩阵、参数约束",
        "hint": (
            "asc-devkit/docs/zh/api/SIMD-API/basic_api/memory_vector_compute/data_move/"
            "DataCopyPad_GMToUB.md"
        ),
    },
    "官方示例代码": {
        "patterns": [
            "/asc-devkit/examples/01_simd_cpp_api/",
        ],
        "desc": "官方 CopyIn→Compute→CopyOut 完整 kernel 实现，验证 TQue 管道的正确用法",
        "hint": (
            "asc-devkit/examples/01_simd_cpp_api/02_features/99_acl_based/00_acl_compilation/"
            "parallel_ops_package/add_custom/add_custom_kernel.cpp"
        ),
    },
}


# ── state plumbing ───────────────────────────────────────────
# 路径解析、文件锁与原子写统一由 hooks/gate_state.py 提供。


def task_dir_from_file(file_path: str) -> str:
    """从 kernel 文件路径反推任务目录（output_dir 或 ops 仓库算子目录）。"""
    if not file_path:
        return ""
    normalized = canonical_path(file_path)
    for segment in KERNEL_SEGMENTS:
        index = normalized.find(segment)
        if index > 0:
            return normalized[:index]
    return os.path.dirname(normalized)


# ── doc coverage ─────────────────────────────────────────────
def is_kernel_file(file_path: str) -> bool:
    """Check whether file_path is a kernel source file under output_dir/kernel/."""
    if not file_path:
        return False
    if not file_path.endswith(KERNEL_EXTENSIONS):
        return False
    normalized = os.path.normpath(file_path)
    if not normalized.startswith("/"):
        normalized = "/" + normalized
    return any(seg in normalized for seg in KERNEL_SEGMENTS)


def is_doc_file(file_path: str) -> bool:
    """Check whether file_path is an asc-devkit documentation or example."""
    if not file_path:
        return False
    return any(seg in file_path for seg in DOC_SEGMENTS)


def get_covered_categories(docs_read: list) -> set:
    """Return the set of foundational category names that have at least one doc read."""
    covered = set()
    for name, cat in FOUNDATIONAL_CATEGORIES.items():
        for doc_path in docs_read:
            if any(pattern in doc_path for pattern in cat["patterns"]):
                covered.add(name)
                break
    return covered


def get_missing_categories(docs_read: list) -> dict:
    """Return {name: category_dict} for categories that have zero docs read."""
    covered = get_covered_categories(docs_read)
    return {
        name: cat
        for name, cat in FOUNDATIONAL_CATEGORIES.items()
        if name not in covered
    }


# ── precision gate ───────────────────────────────────────────
def _terminal_reason(state: dict) -> str:
    debug_count = int(state.get("debug_call_count", 0) or 0)
    tune_count = int(state.get("tune_call_count", 0) or 0)
    return (
        "[Precision Gate] TERMINAL: Phase 4 D 类精度修复已耗尽全部 "
        f"{PRECISION_TOTAL_CALLS} 次机会\n"
        f"  D-1 ({PRECISION_DEBUG_SKILL}): {min(debug_count, DEBUG_MAX_CALLS)}/{DEBUG_MAX_CALLS} 次\n"
        f"  D-2 ({PRECISION_TUNING_SKILL}): {min(tune_count, TUNING_MAX_CALLS)}/{TUNING_MAX_CALLS} 次\n"
        "\nPhase 4 失败，请进入 Phase 7 记录 trace。"
    )


def _blocked_reason(state: dict) -> str:
    stage = state.get("stage", "D1")
    debug_count = int(state.get("debug_call_count", 0) or 0)
    tune_count = int(state.get("tune_call_count", 0) or 0)

    if stage == "D1":
        required_skill = PRECISION_DEBUG_SKILL
        budget = DEBUG_EDIT_BUDGET
        stage_info = (
            f"D-1 阶段: {PRECISION_DEBUG_SKILL}, "
            f"已用 {debug_count}/{DEBUG_MAX_CALLS} 次"
        )
        if debug_count >= DEBUG_MAX_CALLS:
            required_skill = PRECISION_TUNING_SKILL
            budget = TUNING_EDIT_BUDGET
            stage_info += (
                f"\n[D-1 已耗尽，请调用 {PRECISION_TUNING_SKILL} 进入 D-2 深度审计]"
            )
    else:
        required_skill = PRECISION_TUNING_SKILL
        budget = TUNING_EDIT_BUDGET
        stage_info = (
            f"D-2 阶段: {PRECISION_TUNING_SKILL}, "
            f"已用 {tune_count}/{TUNING_MAX_CALLS} 次"
        )
        if tune_count >= TUNING_MAX_CALLS and debug_count < DEBUG_MAX_CALLS:
            required_skill = PRECISION_DEBUG_SKILL
            budget = DEBUG_EDIT_BUDGET
            stage_info += (
                f"\n[D-2 已耗尽但 D-1 仍有 {DEBUG_MAX_CALLS - debug_count} 次余量，"
                f"可改调 {PRECISION_DEBUG_SKILL}]"
            )

    return (
        "[Precision Gate] BLOCKED: D 类精度失败禁止直接修改 kernel 代码\n"
        "\n"
        "evaluate_ascendc.sh 判定当前结果为 D 类（精度不匹配）。\n"
        f"{stage_info}\n"
        "\n"
        f"你必须先调用 {required_skill} Skill 进行结构化根因分析：\n"
        "  1. 使用 Skill 工具调用上述 skill\n"
        "  2. 等待 Skill 返回诊断结论和修复建议\n"
        f"  3. Skill 调用后自动授予 {budget} 次编辑预算用于实施修复\n"
        "\n"
        f"最近 D 类失败摘要:\n{state.get('failure_summary', '')}"
    )


def check_precision_gate(task_dir: str) -> tuple:
    """检查当前任务的精度门禁，未阻塞时消耗一次编辑预算。

    Returns (denied: bool, reason: str | None)。
    """
    if not task_dir:
        return False, None

    path = precision_state_path(task_dir)
    with _locked(path):
        state = load_state(path, PRECISION_STATE_DEFAULT)
        if not state.get("d_class_active", False):
            return False, None

        remaining = int(state.get("edits_allowed", 0) or 0)
        if remaining > 0:
            state["edits_allowed"] = remaining - 1
            atomic_write_state(path, state)
            return False, None

        debug_count = int(state.get("debug_call_count", 0) or 0)
        tune_count = int(state.get("tune_call_count", 0) or 0)
        if debug_count + tune_count >= PRECISION_TOTAL_CALLS:
            return True, _terminal_reason(state)
        return True, _blocked_reason(state)


# ── doc edit budget ──────────────────────────────────────────
def consume_doc_budget(session_id: str) -> tuple:
    """消耗一次文档编辑预算。Returns (allowed, remaining)。"""
    path = doc_state_path(session_id)
    with _locked(path):
        state = load_state(path, DOC_STATE_DEFAULT)
        remaining = int(state.get("edits_remaining", 0) or 0)
        if remaining <= 0:
            return False, 0
        state["edits_remaining"] = remaining - 1
        atomic_write_state(path, state)
        return True, remaining - 1


def refund_doc_budget(session_id: str) -> None:
    """归还一次文档编辑预算（用于精度门禁拒绝时的回滚）。"""
    path = doc_state_path(session_id)
    with _locked(path):
        state = load_state(path, DOC_STATE_DEFAULT)
        state["edits_remaining"] = int(state.get("edits_remaining", 0) or 0) + 1
        atomic_write_state(path, state)


# ── protocol ─────────────────────────────────────────────────
def emit(
    event: str, *, decision: str = "", reason: str = "", context: str = ""
) -> None:
    output = {"hookSpecificOutput": {"hookEventName": event}}
    if decision:
        output["hookSpecificOutput"]["permissionDecision"] = decision
    if reason:
        output["hookSpecificOutput"]["permissionDecisionReason"] = reason
    if context:
        output["hookSpecificOutput"]["additionalContext"] = context
    _protocol_logger.info(json.dumps(output, ensure_ascii=False))


def _deny(event: str, reason: str) -> None:
    emit(event, decision="deny", reason=reason)


def _allow(event: str, reason: str = "", context: str = "") -> None:
    emit(event, decision="allow", reason=reason, context=context)


def _emit_internal_error(event: str, mode: str, exc: Exception) -> None:
    """hook 自身异常时的兜底：pre 阶段阻断，post 阶段显式告警。

    Claude Code 只把退出码 2 当作阻塞；未捕获异常会以非 2 退出码结束，
    工具照常执行——门禁因此静默失效。这里主动给出可见结果。
    """
    detail = f"{type(exc).__name__}: {exc}"
    if mode == "pre":
        _deny(event, f"[Doc Gate] 内部错误，已阻止本次操作（避免门禁失效）: {detail}")
    else:
        _allow(event, context=f"[Doc Gate] 内部错误，本次记录未生效: {detail}")


# ── handlers ─────────────────────────────────────────────────
def handle_pre(tool_name: str, tool_input: dict, session_id: str) -> None:
    """PreToolUse: gate Edit/Write to kernel files.

    Enforces two independent gates:
    1. Doc Gate — foundational doc categories must be covered, and the edit
       budget must not be exhausted.
    2. Precision Gate — D-class precision failures require structured debugging.
    """
    event = "PreToolUse"
    if tool_name not in ("Edit", "Write"):
        _allow(event)
        return

    file_path = tool_input.get("file_path", "")
    if not is_kernel_file(file_path):
        _allow(event)
        return

    if try_state_root() is None:
        _deny(event, _STATE_ROOT_UNRESOLVED_REASON)
        return

    doc_path = doc_state_path(session_id)
    doc_state = load_state(doc_path, DOC_STATE_DEFAULT)
    docs_read = doc_state.get("docs_read", [])
    covered = get_covered_categories(docs_read)
    missing = get_missing_categories(docs_read)
    coverage = len(covered)
    total_categories = len(FOUNDATIONAL_CATEGORIES)

    if coverage < total_categories:
        _deny(event, _doc_gate_reason(coverage, total_categories, missing))
        return

    # 先占用文档预算，再查精度门禁；精度门禁拒绝时归还，避免白扣一次。
    allowed, remaining = consume_doc_budget(session_id)
    if not allowed:
        _deny(event, _budget_exhausted_reason())
        return

    denied, precision_reason = check_precision_gate(task_dir_from_file(file_path))
    if denied:
        refund_doc_budget(session_id)
        _deny(event, precision_reason)
        return

    covered_names = ", ".join(sorted(covered))
    _allow(
        event,
        (
            f"[Doc Gate] 全部 {coverage}/{total_categories} 类必备文档已覆盖 ({covered_names}), "
            f"剩余编辑预算: {remaining}"
        ),
    )


def _doc_gate_reason(coverage, total_categories, missing) -> str:
    lines = [
        "[Doc Gate] BLOCKED: 未完成必备文档查阅就尝试修改 kernel 代码",
        "",
        f"已覆盖 {coverage}/{total_categories} 类必备文档。缺少以下类别：",
        "",
    ]
    for i, (name, cat) in enumerate(missing.items(), 1):
        lines.append(f"  [{i}] {name} — {cat['desc']}")
        lines.append(f"      查找: {cat['hint']}")
        lines.append("")
    lines.append("请先完成上述文档的查阅，然后再修改 kernel 代码。")
    return "\n".join(lines)


def _budget_exhausted_reason() -> str:
    return (
        "[Doc Gate] BLOCKED: 文档编辑预算已用尽\n"
        "\n"
        f"当前剩余预算为 0。重新查阅任一 asc-devkit 文档（docs/ 或 examples/）即可补满 "
        f"{EDIT_BUDGET} 次编辑预算。\n"
        "如果正在做 D 类精度修复，请按 Precision Gate 提示调用对应 Skill。"
    )


def handle_post(tool_name: str, tool_input: dict, session_id: str) -> None:
    """PostToolUse: track doc reads, refill the edit budget at full coverage."""
    event = "PostToolUse"
    if tool_name != "Read":
        _allow(event)
        return

    file_path = tool_input.get("file_path", "")
    if not is_doc_file(file_path):
        _allow(event)
        return

    if try_state_root() is None:
        _allow(event, context=_STATE_ROOT_UNRESOLVED_CONTEXT)
        return

    path = doc_state_path(session_id)
    with _locked(path):
        state = load_state(path, DOC_STATE_DEFAULT)
        docs_read = list(state.get("docs_read", []))
        if file_path not in docs_read:
            docs_read.append(file_path)
            state["docs_read"] = docs_read

        covered = get_covered_categories(docs_read)
        coverage = len(covered)
        if coverage >= len(FOUNDATIONAL_CATEGORIES):
            state["edits_remaining"] = EDIT_BUDGET
        atomic_write_state(path, state)

    missing = get_missing_categories(docs_read)
    if coverage < len(FOUNDATIONAL_CATEGORIES):
        missing_lines = "\n".join(
            f"  - {name}: {cat['hint']}" for name, cat in missing.items()
        )
        msg = (
            f"[Doc Gate] 文档已记录 ({coverage}/{len(FOUNDATIONAL_CATEGORIES)} 类已覆盖)\n"
            f"\n还需查阅:\n{missing_lines}"
        )
    else:
        covered_names = ", ".join(sorted(covered))
        msg = (
            f"[Doc Gate] 全部 {coverage}/{len(FOUNDATIONAL_CATEGORIES)} 类必备文档已覆盖 "
            f"({covered_names})\n编辑预算: {EDIT_BUDGET} 次"
        )
    _allow(event, context=msg)


def _active_task_dirs() -> list:
    """扫描精度状态分片，返回处于 D 类锁定的任务目录。"""
    root = try_state_root()
    if root is None:
        return []
    return active_precision_tasks(root)


def _current_task_dir(session_id: str) -> str:
    """定位当前 D 类任务：优先 session 指针，缺失时回退到唯一活跃任务。"""
    pointer = load_state(session_pointer_path(session_id), {})
    task_dir = str(pointer.get("task_dir", "") or "")
    if task_dir:
        return task_dir
    active = _active_task_dirs()
    return active[0] if len(active) == 1 else ""


def _missing_task_msg(skill_name: str, active_count: int) -> str:
    if active_count > 1:
        detail = f"存在 {active_count} 个活跃 D 类任务且当前 session 无任务指针，无法确定目标"
    else:
        detail = "当前 session 没有记录到 D 类任务（缺少 evaluate_ascendc.sh 分片指针）"
    return f"[Precision Gate] 检测到 {skill_name} 调用，但{detail}，未授予编辑预算。"


def _debug_exhausted_context(total: int) -> str:
    if total >= PRECISION_TOTAL_CALLS:
        return _terminal_grant_msg()
    return _stage_exhausted_msg(
        PRECISION_DEBUG_SKILL, DEBUG_MAX_CALLS, PRECISION_TUNING_SKILL
    )


def _tuning_exhausted_context(total: int, debug_count: int) -> str:
    if total >= PRECISION_TOTAL_CALLS:
        return _terminal_grant_msg()
    return _tuning_exhausted_msg(debug_count)


def _consume_skill_call(state: dict, skill_name: str) -> tuple:
    """消耗一次 Skill 调用；返回 (budget, exhausted_context)。

    budget 大于 0 表示已授予编辑预算；exhausted_context 非空表示本次不再授予。
    """
    debug_count = int(state.get("debug_call_count", 0) or 0)
    tune_count = int(state.get("tune_call_count", 0) or 0)
    total = debug_count + tune_count

    if skill_name == PRECISION_DEBUG_SKILL:
        if debug_count >= DEBUG_MAX_CALLS:
            return 0, _debug_exhausted_context(total)
        state["debug_call_count"] = debug_count + 1
        if state["debug_call_count"] >= DEBUG_MAX_CALLS:
            state["stage"] = "D2"
        return DEBUG_EDIT_BUDGET, ""

    if tune_count >= TUNING_MAX_CALLS:
        return 0, _tuning_exhausted_context(total, debug_count)
    state["tune_call_count"] = tune_count + 1
    state["stage"] = "D2"
    return TUNING_EDIT_BUDGET, ""


def _granted_msg(skill_name: str, task_dir: str, budget: int) -> str:
    return (
        f"[Precision Gate] 检测到 {skill_name} Skill 调用完成，"
        f"已为任务 {task_dir} 授予 {budget} 次 kernel 编辑预算。"
        "请根据 Skill 的修复建议修改代码。"
    )


def handle_skill_post(tool_name: str, tool_input: dict, session_id: str) -> None:
    """PostToolUse for Skill: grant precision edit budget to the current task."""
    event = "PostToolUse"
    skill_name = tool_input.get("skill", "")
    if tool_name != "Skill" or skill_name not in (
        PRECISION_DEBUG_SKILL,
        PRECISION_TUNING_SKILL,
    ):
        _allow(event)
        return

    if try_state_root() is None:
        _allow(event, context=_STATE_ROOT_UNRESOLVED_CONTEXT)
        return

    task_dir = _current_task_dir(session_id)
    if not task_dir:
        _allow(event, context=_missing_task_msg(skill_name, len(_active_task_dirs())))
        return

    path = precision_state_path(task_dir)
    with _locked(path):
        state = load_state(path, PRECISION_STATE_DEFAULT)
        if not state.get("d_class_active", False):
            _allow(event)
            return
        budget, exhausted = _consume_skill_call(state, skill_name)
        if exhausted:
            _allow(event, context=exhausted)
            return
        state["skill_just_called"] = True
        state["edits_allowed"] = budget
        atomic_write_state(path, state)

    _allow(event, context=_granted_msg(skill_name, task_dir, budget))


def _stage_exhausted_msg(skill_name: str, max_calls: int, next_skill: str) -> str:
    return (
        f"[Precision Gate] {skill_name} 已用完 {max_calls} 次机会，本次调用不再授予编辑预算。\n"
        f"请改调 {next_skill} 进入下一阶段；D-1 + D-2 合计 {PRECISION_TOTAL_CALLS} 次用尽后"
        "门禁将进入 TERMINAL，需按 Phase 7 记录 trace。"
    )


def _tuning_exhausted_msg(debug_count: int) -> str:
    remaining = max(DEBUG_MAX_CALLS - debug_count, 0)
    return (
        f"[Precision Gate] {PRECISION_TUNING_SKILL} 已用完 {TUNING_MAX_CALLS} 次机会，"
        "本次调用不再授予编辑预算。\n"
        + (
            f"D-1 ({PRECISION_DEBUG_SKILL}) 仍有 {remaining} 次余量，可改调该 Skill 获取预算。"
            if remaining
            else "D-1/D-2 均无余量，请按 Phase 7 记录 trace 并上报人工介入。"
        )
    )


def _terminal_grant_msg() -> str:
    return (
        f"[Precision Gate] TERMINAL: D 类精度修复 {PRECISION_TOTAL_CALLS} 次机会已全部用尽，"
        "本次调用不再授予编辑预算。\n"
        "Phase 4 判定失败，请进入 Phase 7 记录 trace，并向用户上报需要人工介入。"
    )


# ── main ─────────────────────────────────────────────────────
_MODE_EVENTS = {"pre": "PreToolUse", "post": "PostToolUse", "skill_post": "PostToolUse"}


def main() -> None:
    args = sys.argv[1:]
    mode = "pre"
    for index, arg in enumerate(args):
        if arg.startswith("--mode="):
            mode = arg.split("=", 1)[1]
        elif arg in ("--mode", "-m") and index + 1 < len(args):
            mode = args[index + 1]

    event = _MODE_EVENTS.get(mode, "PreToolUse")
    raw = sys.stdin.read()
    if not raw or not raw.strip():
        _allow(event)
        return

    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        _allow(event)
        return

    if not isinstance(data, dict):
        _allow(event)
        return

    tool_name = data.get("tool_name", "")
    tool_input = data.get("tool_input") or {}
    if not isinstance(tool_input, dict):
        tool_input = {}
    session_id = str(data.get("session_id") or "default")

    try:
        if mode == "post":
            handle_post(tool_name, tool_input, session_id)
        elif mode == "skill_post":
            handle_skill_post(tool_name, tool_input, session_id)
        else:
            handle_pre(tool_name, tool_input, session_id)
    except Exception as exc:  # noqa: BLE001 - 崩溃必须可见，不能静默放行
        _emit_internal_error(event, mode, exc)


if __name__ == "__main__":
    main()
