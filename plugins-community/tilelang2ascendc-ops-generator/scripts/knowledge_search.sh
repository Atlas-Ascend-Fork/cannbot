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
# 固定知识检索封装（cannbot-knowledge）。
#
# 统一负责：定位项目级/全局 knowledge.env、解析平台、discover 一次、检索、
# 去重、限流。无命中或知识不可用时只打印状态并以 0 退出，不阻断主流程。
# --save-platform 把 Phase 0 解析出的平台写回 knowledge.env：每次 Bash 调用都是新 shell，
# 靠 export 传不到后面的检索。
set -euo pipefail

usage() {
    cat <<'EOF'
Usage: knowledge_search.sh --query <text> --profile <profile> [options]
       knowledge_search.sh --save-platform <id> [options]

Required (unless --save-platform is used):
  --query <text>          检索词（Phase 4 报错用精确报错原文或 API 名）
  --profile <profile>     路径 Profile：guides|runbooks|optimizations|apis|operators|concepts|examples

Options:
  --technology <name>     默认 ascendc；TileLang 设计检索传 tilelang
  --domain <name>         默认 ops
  --match <text|literal>  默认 text；精确报错/API 名用 literal
  -k, --limit <1-5>       默认 5，超过 5 按 5 处理
  --platform <id>         覆盖 knowledge.env 中的 CANNBOT_KNOWLEDGE_PLATFORM
  --status <state>        stable|draft|deprecated|all，默认 stable
  --include-shared        同时召回 shared 跨技术卡
  --allow-unlocated       主查询无命中时补查缺 platforms 的卡（平台待核验）
  --project-root <dir>    从该目录向上查找 .cannbot/knowledge.env，默认 $PWD
  --knowledge-root <dir>  覆盖知识仓根

Save the platform resolved in Phase 0 (run once, right after detecting the SoC):
  --save-platform <id>    把平台 ID 写入 .cannbot/knowledge.env 的 CANNBOT_KNOWLEDGE_PLATFORM，
                          之后的检索不必再传 --platform；平台必须是知识仓注册值
EOF
}

QUERY=""
PROFILE=""
TECHNOLOGY="ascendc"
DOMAIN="ops"
MATCH="text"
LIMIT=5
STATUS="stable"
PLATFORM=""
SET_PLATFORM=""
PROJECT_ROOT=""
KNOWLEDGE_ROOT=""
INCLUDE_SHARED=0
ALLOW_UNLOCATED=0
UNVERIFIED=0

is_known_option() {
    case "$1" in
        --query|--profile|--technology|--domain|--match|-k|--limit|--status|--platform|--project-root|--knowledge-root|--include-shared|--allow-unlocated|--save-platform|-h|--help)
            return 0
            ;;
        *)
            return 1
            ;;
    esac
}

require_option_value() {
    local opt="$1"
    if [ "$#" -lt 2 ] || [ -z "${2:-}" ] || is_known_option "$2"; then
        echo "knowledge: ${opt} requires a value" >&2
        usage >&2
        exit 2
    fi
}

while [ $# -gt 0 ]; do
    case "$1" in
        --query) require_option_value "$@"; QUERY="$2"; shift 2 ;;
        --profile) require_option_value "$@"; PROFILE="$2"; shift 2 ;;
        --technology) require_option_value "$@"; TECHNOLOGY="$2"; shift 2 ;;
        --domain) require_option_value "$@"; DOMAIN="$2"; shift 2 ;;
        --match) require_option_value "$@"; MATCH="$2"; shift 2 ;;
        -k|--limit) require_option_value "$@"; LIMIT="$2"; shift 2 ;;
        --status) require_option_value "$@"; STATUS="$2"; shift 2 ;;
        --platform) require_option_value "$@"; PLATFORM="$2"; shift 2 ;;
        --project-root) require_option_value "$@"; PROJECT_ROOT="$2"; shift 2 ;;
        --knowledge-root) require_option_value "$@"; KNOWLEDGE_ROOT="$2"; shift 2 ;;
        --include-shared) INCLUDE_SHARED=1; shift ;;
        --allow-unlocated) ALLOW_UNLOCATED=1; shift ;;
        --save-platform) require_option_value "$@"; SET_PLATFORM="$2"; shift 2 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "knowledge: unknown argument: $1" >&2; usage >&2; exit 2 ;;
    esac
done

if [ -z "$SET_PLATFORM" ] && { [ -z "$QUERY" ] || [ -z "$PROFILE" ]; }; then
    usage >&2
    exit 2
fi
case "$MATCH" in text|literal) ;; *) echo "knowledge: --match must be text or literal" >&2; exit 2 ;; esac
case "$LIMIT" in ''|*[!0-9]*) echo "knowledge: --limit must be a positive integer" >&2; exit 2 ;; esac
[ "$LIMIT" -ge 1 ] || { echo "knowledge: --limit must be >= 1" >&2; exit 2; }
[ "$LIMIT" -le 5 ] || LIMIT=5

PROJECT_ROOT="${PROJECT_ROOT:-$PWD}"
PYTHON_BIN="${PYTHON_BIN:-python3}"

# 根解析顺序：--knowledge-root > 向上查找 .cannbot/knowledge.env > 全局 knowledge.env。
env_file=""
if [ -z "$KNOWLEDGE_ROOT" ]; then
    if ! dir="$(CDPATH= cd -- "$PROJECT_ROOT" 2>/dev/null && pwd)"; then
        echo "knowledge: cannot access project root: $PROJECT_ROOT" >&2
        exit 2
    fi
    while :; do
        if [ -f "$dir/.cannbot/knowledge.env" ]; then
            env_file="$dir/.cannbot/knowledge.env"
            break
        fi
        [ "$dir" = "/" ] && break
        dir="$(dirname "$dir")"
    done
    if [ -z "$env_file" ] && [ -f "$HOME/.cannbot/knowledge.env" ]; then
        env_file="$HOME/.cannbot/knowledge.env"
    fi
fi
if [ -n "$env_file" ]; then
    # shellcheck disable=SC1090
    . "$env_file"
fi

KNOWLEDGE_ROOT="${KNOWLEDGE_ROOT:-${CANNBOT_KNOWLEDGE_ROOT:-}}"
if [ -z "$KNOWLEDGE_ROOT" ]; then
    echo "knowledge: unavailable (no knowledge root)"
    exit 0
fi

KQ="$KNOWLEDGE_ROOT/.agents/skills/knowledge-query/scripts/knowledge_query.py"
if [ ! -f "$KQ" ]; then
    echo "knowledge: unavailable (knowledge-query missing)"
    exit 0
fi

PLATFORM="${PLATFORM:-${CANNBOT_KNOWLEDGE_PLATFORM:-}}"
if [ -z "$PLATFORM" ] && [ -z "$SET_PLATFORM" ]; then
    echo "knowledge: unavailable (platform unresolved; resolve SoC first)"
    exit 0
fi

# 与 init.sh 一致：只接受 knowledge 仓注册的平台 ID。
platform_registered() {
    local registry="$1" platform="$2"
    [ -f "$registry" ] || return 1
    awk '
        /^platforms:[[:space:]]*$/ { in_platforms = 1; next }
        in_platforms && /^[^[:space:]]/ { in_platforms = 0 }
        in_platforms && /^  [^[:space:]].*:/ {
            line = $0
            sub(/^  /, "", line)
            sub(/:.*/, "", line)
            gsub(/"/, "", line)
            print line
        }
    ' "$registry" | grep -Fxq -- "$platform"
}

if [ -n "$SET_PLATFORM" ]; then
    # 写错平台会让之后的每次检索都静默返回 unavailable，所以这里直接失败
    if ! platform_registered "$KNOWLEDGE_ROOT/governance/schemas/registries.yaml" "$SET_PLATFORM"; then
        echo "knowledge: unknown platform: $SET_PLATFORM" >&2
        exit 2
    fi
    # 显式传了 --knowledge-root 时上面不会查找 env 文件：这里补一次，
    # 避免父目录已有配置时另建一份，或者把工程里已有的配置文件覆盖掉
    if [ -z "$env_file" ]; then
        dir="$(CDPATH= cd -- "$PROJECT_ROOT" 2>/dev/null && pwd)" \
            || { echo "knowledge: cannot access project root: $PROJECT_ROOT" >&2; exit 2; }
        while :; do
            if [ -f "$dir/.cannbot/knowledge.env" ]; then
                env_file="$dir/.cannbot/knowledge.env"
                break
            fi
            [ "$dir" = "/" ] && break
            dir="$(dirname "$dir")"
        done
    fi
    if [ -z "$env_file" ]; then
        env_file="$PROJECT_ROOT/.cannbot/knowledge.env"
        mkdir -p "$(dirname "$env_file")"
        printf 'export CANNBOT_KNOWLEDGE_ROOT=%q\n' "$KNOWLEDGE_ROOT" > "$env_file"
    fi
    # env 文件是符号链接（dotfiles 管理）时写到它指向的文件，mv 不会把链接换成普通文件
    if [ -L "$env_file" ]; then
        env_file="$(realpath -m "$env_file" 2>/dev/null || echo "$env_file")"
    fi
    # 同目录临时文件 + mv 原子替换：并发保存时别的会话不会读到半写文件，写失败也不会留下截断的配置
    tmp_env="$(mktemp "$(dirname "$env_file")/.knowledge.env.XXXXXX")" || {
        echo "knowledge: cannot create a temp file next to $env_file" >&2
        exit 2
    }
    save_failed() {
        rm -f "$tmp_env"
        echo "knowledge: cannot update $env_file" >&2
        exit 2
    }
    if grep -q '^export CANNBOT_KNOWLEDGE_PLATFORM=' "$env_file"; then
        # 平台 ID 只含字母数字，直接拼进 sed 是安全的
        sed 's|^export CANNBOT_KNOWLEDGE_PLATFORM=.*|export CANNBOT_KNOWLEDGE_PLATFORM='"$SET_PLATFORM"'|' "$env_file" > "$tmp_env" || save_failed
    else
        cat "$env_file" > "$tmp_env" || save_failed
        # 末行没有换行符时先补一个，否则两条 export 会被拼在一起
        if [ -n "$(tail -c 1 "$tmp_env")" ]; then
            printf '\n' >> "$tmp_env" || save_failed
        fi
        printf 'export CANNBOT_KNOWLEDGE_PLATFORM=%q\n' "$SET_PLATFORM" >> "$tmp_env" || save_failed
    fi
    mv -f "$tmp_env" "$env_file" || save_failed
    echo "knowledge: platform saved ($SET_PLATFORM) -> $env_file"
    exit 0
fi

if ! platform_registered "$KNOWLEDGE_ROOT/governance/schemas/registries.yaml" "$PLATFORM"; then
    echo "knowledge: unavailable (unknown platform: $PLATFORM)"
    exit 0
fi

if ! "$PYTHON_BIN" "$KQ" --knowledge-root "$KNOWLEDGE_ROOT" discover >/dev/null 2>&1; then
    echo "knowledge: unavailable (discover failed)"
    exit 0
fi

tmp="$(mktemp "${TMPDIR:-/tmp}/knowledge-search.XXXXXX")"
trap 'rm -f "$tmp" "${tmp2:-}"' EXIT

run_search() {
    local out="$1"
    shift
    "$PYTHON_BIN" "$KQ" --knowledge-root "$KNOWLEDGE_ROOT" search "$@" >"$out" 2>/dev/null
}

base_args=(
    --query "$QUERY"
    --domain "$DOMAIN"
    --technology "$TECHNOLOGY"
    --type "$PROFILE"
    --match "$MATCH"
    -k "$LIMIT"
    --status "$STATUS"
)
[ "$INCLUDE_SHARED" -eq 1 ] && base_args+=(--include-shared)

if ! run_search "$tmp" "${base_args[@]}" --platform "$PLATFORM"; then
    echo "knowledge: unavailable (search failed)"
    exit 0
fi

count=$("$PYTHON_BIN" - "$tmp" <<'PY'
import json, sys

with open(sys.argv[1], encoding="utf-8") as fh:
    print(len(json.load(fh).get("hits") or []))
PY
)

if [ "$count" -eq 0 ] && [ "$ALLOW_UNLOCATED" -eq 1 ]; then
    tmp2="$(mktemp "${TMPDIR:-/tmp}/knowledge-search.XXXXXX")"
    # --include-unlocated 只返回缺少 platforms 的卡，且不能与 --platform 同时使用。
    unlocated_args=(
        --query "$QUERY"
        --domain "$DOMAIN"
        --technology "$TECHNOLOGY"
        --type "$PROFILE"
        --match "$MATCH"
        -k "$LIMIT"
        --status all
        --include-unlocated
    )
    [ "$INCLUDE_SHARED" -eq 1 ] && unlocated_args+=(--include-shared)
    if run_search "$tmp2" "${unlocated_args[@]}"; then
        if "$PYTHON_BIN" - "$tmp2" <<'PY'
import json, sys

with open(sys.argv[1], encoding="utf-8") as fh:
    data = json.load(fh)
raise SystemExit(0 if data.get("hits") else 1)
PY
        then
            UNVERIFIED=1
            mv "$tmp2" "$tmp"
            count=$("$PYTHON_BIN" - "$tmp" <<'PY'
import json, sys

with open(sys.argv[1], encoding="utf-8") as fh:
    print(len(json.load(fh).get("hits") or []))
PY
)
        else
            rm -f "$tmp2"
        fi
    else
        rm -f "$tmp2"
    fi
fi

if [ "$count" -eq 0 ]; then
    echo "knowledge: no-hit profile=$PROFILE technology=$TECHNOLOGY platform=$PLATFORM"
    exit 0
fi

if [ "$UNVERIFIED" -eq 1 ]; then
    echo "knowledge: hits=$count profile=$PROFILE technology=$TECHNOLOGY platform=$PLATFORM (platform-unverified; cards without platforms)"
else
    echo "knowledge: hits=$count profile=$PROFILE technology=$TECHNOLOGY platform=$PLATFORM"
fi
"$PYTHON_BIN" - "$tmp" "$LIMIT" <<'PY'
import json
import signal
import sys

signal.signal(signal.SIGPIPE, signal.SIG_DFL)

with open(sys.argv[1], encoding="utf-8") as fh:
    data = json.load(fh)

seen = set()
shown = 0
for hit in data.get("hits") or []:
    path = hit.get("path") or ""
    if path in seen:
        continue
    seen.add(path)
    title = (hit.get("title") or "").strip()
    desc = (hit.get("description") or "").strip().replace("\n", " ")
    if len(desc) > 160:
        desc = desc[:157] + "..."
    print(f"- {path} — {title}")
    if desc:
        print(f"  {desc}")
    shown += 1
    if shown >= int(sys.argv[2]):
        break
PY
