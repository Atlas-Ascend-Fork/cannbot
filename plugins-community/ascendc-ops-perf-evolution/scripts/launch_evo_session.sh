#!/usr/bin/env bash
# ----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# ----------------------------------------------------------------------------------------------------------
#
# launch_evo_session.sh — 启动一个 lingxi evo 会话，并自动注入知识召回所需环境：
#   - 从 prompt 的 strategy_combination / 策略组合 / sig=[...] 提取 CANNBOT_STRATEGY_SIG
#   - 设置 CANNBOT_KNOWLEDGE_EVENT_LOG（query/card_use/outcome JSONL）
#   - 设置 session/round/variant 与设备
#
# 用法:
#   bash scripts/launch_evo_session.sh \
#     --workdir /path/to/evo_workdir \
#     --prompt /path/to/prompt.txt \
#     --evo-dir /path/to/output/<op>_evo_<ts> \
#     --device 1 [--model 'deepseek-v4-flash[1m]'] [--round 1] [--variant parallel_0] \
#     [--session-id <uuid>] [--foreground]
#
# 注意: 所有带值选项要求值非空，且不能直接紧跟另一个已知选项（如 --foreground）。
#
# 已有 launcher 只需加两行：
#   eval "$(python3 .claude/skills/ascendc-evolution-strategies/scripts/knowledge_sig.py env --prompt "$PROMPT")"
#   export CANNBOT_KNOWLEDGE_EVENT_LOG="$EVO_DIR/knowledge_events.jsonl"

set -euo pipefail

WORKDIR=""
PROMPT=""
EVO_DIR=""
DEVICE="${ASCEND_RT_VISIBLE_DEVICES:-0}"
MODEL="${EVO_MODEL:-deepseek-v4-flash[1m]}"
ROUND="${CANNBOT_EVO_ROUND:-1}"
VARIANT="${CANNBOT_EVO_VARIANT:-parallel_0}"
SESSION_ID="${CANNBOT_SESSION_ID:-}"
FOREGROUND=0
CLAUDE_BIN="${CLAUDE_BIN:-claude}"

usage() {
    awk '/^# 用法:/{p=1} p && /^set -euo/{exit} p{sub(/^# ?/, ""); print}' "$0"
}

is_known_option() {
    case "$1" in
        --workdir|--prompt|--evo-dir|--device|--model|--round|--variant|--session-id|--foreground|-h|--help)
            return 0
            ;;
        *)
            return 1
            ;;
    esac
}

require_option_value() {
    local opt="$1"
    if [[ $# -lt 2 || -z "$2" ]] || is_known_option "$2"; then
        echo "error: ${opt} requires a non-empty value" >&2
        usage >&2
        exit 2
    fi
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --workdir) require_option_value "$@"; WORKDIR="$2"; shift 2 ;;
        --prompt) require_option_value "$@"; PROMPT="$2"; shift 2 ;;
        --evo-dir) require_option_value "$@"; EVO_DIR="$2"; shift 2 ;;
        --device) require_option_value "$@"; DEVICE="$2"; shift 2 ;;
        --model) require_option_value "$@"; MODEL="$2"; shift 2 ;;
        --round) require_option_value "$@"; ROUND="$2"; shift 2 ;;
        --variant) require_option_value "$@"; VARIANT="$2"; shift 2 ;;
        --session-id) require_option_value "$@"; SESSION_ID="$2"; shift 2 ;;
        --foreground) FOREGROUND=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "unknown arg: $1" >&2; usage >&2; exit 2 ;;
    esac
done

if [[ -z "$WORKDIR" || -z "$PROMPT" || -z "$EVO_DIR" ]]; then
    echo "error: --workdir, --prompt, --evo-dir are required" >&2
    usage >&2
    exit 2
fi
if [[ ! -f "$PROMPT" ]]; then
    echo "error: prompt file not found: $PROMPT" >&2
    exit 2
fi
if [[ ! -d "$WORKDIR" ]]; then
    echo "error: workdir not found: $WORKDIR" >&2
    exit 2
fi
# claude --session-id 只接受 UUID；提前失败，避免真正启动后才报错
if [[ -n "$SESSION_ID" && ! "$SESSION_ID" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]]; then
    echo "error: --session-id (or CANNBOT_SESSION_ID) must be a valid UUID, e.g. 123e4567-e89b-12d3-a456-426614174000" >&2
    exit 2
fi

if [[ "$PROMPT" != /* ]]; then
    PROMPT="$PWD/$PROMPT"
fi
if [[ "$EVO_DIR" != /* ]]; then
    EVO_DIR="$PWD/$EVO_DIR"
fi

cd -- "$WORKDIR"

# 1) 从 prompt 提取策略签名（可选；模板本身也会用 --sig，双重保障）
SIG_HELPER="$WORKDIR/.claude/skills/ascendc-evolution-strategies/scripts/knowledge_sig.py"
SIG=""
if [[ -f "$SIG_HELPER" ]]; then
    SIG="$(python3 "$SIG_HELPER" ids --prompt "$PROMPT" 2>/dev/null || true)"
fi
if [[ -n "$SIG" ]]; then
    export CANNBOT_STRATEGY_SIG="$SIG"
fi

# 2) 事件日志与会话上下文
mkdir -p -- "$EVO_DIR"
export CANNBOT_KNOWLEDGE_EVENT_LOG="$EVO_DIR/knowledge_events.jsonl"
export CANNBOT_SESSION_ID="${SESSION_ID:-$(basename -- "$EVO_DIR")}"
export CANNBOT_EVO_ROUND="$ROUND"
export CANNBOT_EVO_VARIANT="$VARIANT"
export CANNBOT_AGENT_ROLE="${CANNBOT_AGENT_ROLE:-lingxi-evo}"
export ASCEND_RT_VISIBLE_DEVICES="$DEVICE"
export CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0
touch -- "$CANNBOT_KNOWLEDGE_EVENT_LOG"

# 3) 启动
LOG="${EVO_DIR}/run.log"
CMD=("$CLAUDE_BIN" -p "$(cat -- "$PROMPT")" --permission-mode bypassPermissions --model "$MODEL" --output-format stream-json --verbose)
if [[ -n "$SESSION_ID" ]]; then
    CMD+=(--session-id "$SESSION_ID")
fi

echo "knowledge sig: ${SIG:-<none>}"
echo "event log:     $CANNBOT_KNOWLEDGE_EVENT_LOG"
echo "workdir:       $WORKDIR"
echo "device:        $ASCEND_RT_VISIBLE_DEVICES"
echo "model:         $MODEL"

if [[ "$FOREGROUND" == "1" ]]; then
    exec "${CMD[@]}"
else
    nohup setsid "${CMD[@]}" > "$LOG" 2>&1 &
    PID=$!
    echo "$PID" > "$EVO_DIR/run.pid"
    echo "run.log:       $LOG"
    echo "pid:           $PID"
fi
