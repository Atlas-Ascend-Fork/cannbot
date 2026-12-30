#!/bin/bash
# ----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# ----------------------------------------------------------------------------------------------------------

set -e

# --- Color & output helpers ---
if [ -t 1 ]; then
  GREEN='\033[0;32m'; YELLOW='\033[0;33m'; RED='\033[0;31m'
  CYAN='\033[0;36m'; BOLD='\033[1m'; DIM='\033[2m'; NC='\033[0m'
else
  GREEN=''; YELLOW=''; RED=''; CYAN=''; BOLD=''; DIM=''; NC=''
fi

ok()   { echo -e "  ${DIM}${GREEN}✓${NC}${DIM} $*${NC}"; }
warn() { echo -e "  ${YELLOW}⚠${NC}${DIM} $*${NC}"; }
err()  { echo -e "  ${RED}✗${NC}${DIM} $*${NC}"; }
info() { echo -e "  ${DIM}${CYAN}→${NC}${DIM} $*${NC}"; }
step() { echo -e "${DIM}$*${NC}"; }

BRAND="cannbot"
VERSION="1.0.0"

# --- Plugin-specific filters ---
EXCLUDED_SKILL=""
# Triton plugin skills are excluded from installation
EXCLUDED_PATTERNS="triton"
# Agent whitelist (shell pattern) - uses local agents/
INCLUDED_AGENT_PATTERN="tilelang2ascendc-kernel-generator*"

show_banner() {
  echo ""
  echo -e "${CYAN}"
  cat << 'BANNER'
   ____    _    _   _ _   _ ____        _
  / ___|  / \  | \ | | \ | | __ )  ___ | |_
 | |     / _ \ |  \| |  \| |  _ \ / _ \| __|
 | |___ / ___ \| |\  | |\  | |_) | (_) | |_
  \____/_/   \_\_| \_|_| \_|____/ \___/ \__|

     ___  ___  ___   ___  _   _  ___ ___  ___
    / _ \| _ \/ __| | _ \ | | | || __| _ \/ __|
   | (_) |  _/\__ \ |  _/ | |_| || _||   /\__ \
    \___/|_|  |___/ |_|   \___/ |___|_|_\|___/
BANNER
  echo -e "${NC}"
  echo -e "  ${BOLD}Ascend C Ops Developer Team${NC}"
  echo ""
}

show_help() {
    cat << EOF
CANNBot - Ascend C Ops Developer Environment Installer

Usage: init.sh [level] [tool] [target-dir] [--target <dir>]

Arguments:
  level      - Installation level: "project" (default) or "global"
  tool       - Target tool: "opencode" (default), "claude", "codex", "dsh",
               "trae", "cursor", "copilot", or "codearts"
  target-dir - Project-level install destination (default: current directory).
               Can also be passed as --target <dir>. Ignored for global level.

Options:
  --help                       - Show this help message
  --knowledge-root <path>      - Use an existing (or clone a new) cannbot-knowledge
                                 checkout at <path>; default: <repo>/vendor/cannbot-knowledge
  --no-knowledge               - Skip fixed-knowledge installation entirely
  --knowledge-update           - Explicitly fast-forward an existing knowledge checkout
  --knowledge-platform <id>    - Default platform written to .cannbot/knowledge.env
                                 (default: $CANNBOT_KNOWLEDGE_PLATFORM)
  --strict-knowledge           - Exit 2 when fixed or staging knowledge is unavailable

Examples:
  init.sh                              # Project-level, OpenCode, 当前目录
  init.sh project codex                # Project-level, Codex, 当前目录
  init.sh project dsh /path/to/proj    # Project-level, DSH, 指定目录
  init.sh project claude --target /path/to/proj
  init.sh global claude                # Global-level, Claude Code
  init.sh project cursor               # Project-level, Cursor
  init.sh global cursor                # Global-level, Cursor
  init.sh project copilot              # Project-level, Copilot
  init.sh global copilot               # Global-level, Copilot
  init.sh project codearts             # Project-level, CodeArts
  init.sh project trae                 # Project-level, Trae

An existing project CLAUDE.md / AGENTS.md is kept; the plugin instructions are
rendered into the tool's config directory. At global level the plugin instructions
are merged into an existing user file as a managed block.

Existing user-owned symlinks, files and directories at install targets are always
preserved (the installer only replaces entries it created itself).
An existing Claude settings.json is merged instead of overwritten: only this
plugin's hooks are added (entries with the same hook commands are refreshed),
all other settings are kept, and a timestamped backup is written before the
first change.

Installation paths (CANNBot brand, project level installs into <target-dir>):
  OpenCode: .opencode/{skills,agents}/  (auto-discovered)
  Claude:   .claude/{skills,agents}/    (per-skill symlinks auto-created)
  Codex:    .agents/skills/ + .codex/agents/  (skill root and config root differ)
  DSH:      .dsh/{skills,agents}/       (project-dsh discovery root)
  Trae:     .trae/{skills,agents}/      (symlinks, project-level only)
  Cursor:   .cursor/{skills,agents}/    (per-skill symlinks auto-created)
  Copilot:  .github/{skills,agents}/    (per-skill symlinks auto-created)
  CodeArts: .codeartsdoer/{skills,agents}/ (per-skill symlinks auto-created)
  asc-devkit: linked into the project root by every project-level install
              (AGENTS.md refers to asc-devkit/docs/... relative to the project root)

Global installation roots:
  OpenCode: ~/.config/opencode        Claude:  ~/.claude
  Codex:    ~/.agents/skills + ~/.codex
  DSH:      $DSH_HOME (default ~/.dsh)
  Cursor:   ~/.cursor                 Copilot: ~/.copilot
  CodeArts: ~/.codeartsdoer

Project root for Codex/DSH: --target / $CANNBOT_PROJECT_ROOT if set, otherwise the
nearest .git ancestor of the current directory, otherwise the current directory.

Knowledge (two independent stores):
  Fixed    - cannbot-knowledge, cloned by default to vendor/cannbot-knowledge
             (read-only; override with --knowledge-root)
  Staging  - plugin knowledge/ bundle, mounted to <config>/knowledge; per-project
             drafts go to <project>/.tilelang2ascendc/knowledge/learned/
  If the fixed knowledge repo is unavailable the installer warns and continues;
  use --strict-knowledge to fail instead.

After installation, launch directly:
  OpenCode: opencode
  Claude:   claude
  Codex:    codex
  DSH:      dsh
  Trae:     通过 CLI 或 IDE 启动
  Cursor:   通过 Cursor IDE 启动
  Copilot:  通过 GitHub Copilot CLI / IDE 启动
  CodeArts: 通过 CodeArts CLI / IDE 启动
EOF
}

LEVEL="project"
TOOL="opencode"
TARGET_DIR=""
TARGET_GIVEN=0

# --- Knowledge configuration (fixed read-only knowledge + plugin staging bundle) ---
KNOWLEDGE_ROOT_ARG=""
KNOWLEDGE_ROOT_EXPLICIT=0
KNOWLEDGE_DISABLED=0
KNOWLEDGE_UPDATE=0
KNOWLEDGE_PLATFORM="${CANNBOT_KNOWLEDGE_PLATFORM:-}"
STRICT_KNOWLEDGE=0

KNOWLEDGE_DIR=""
KNOWLEDGE_STATUS="absent"
KNOWLEDGE_INDEX=""
KNOWLEDGE_INDEX_STATE="absent"
KNOWLEDGE_COMMIT=""
KNOWLEDGE_SKILLS_STATUS="absent"
STAGING_STATUS="absent"
STAGING_PROJECT_DIR=""
STAGING_BUILTIN_DIR=""

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_ROOT="$SCRIPT_DIR"
# 官方文档仓的本地 clone（第 4 步维护；渲染 Agent 定义时就要知道它的位置）
ASC_DEVKIT_DIR="$PLUGIN_ROOT/asc-devkit"
# 调用时的原始工作目录：project 级 CLAUDE.md/AGENTS.md 安装在此处；
# asc-devkit 更新步骤会 cd 到 SCRIPT_DIR，健康检查需以此目录为准
INVOCATION_DIR="$PWD"
# Agents: use local agents/ directory (migrated with plugin)
LOCAL_AGENT_ROOT="$PLUGIN_ROOT/agents"
# Skills: 统一由子模块 vendor/cannbot-skills 提供。四个来源根：
#   ops/                                     — 上游官方 Skill
#   community/ops/                           — 社区 Skill
#   plugins-community/cannbot-knowledge/skills/ — knowledge 类 Skill（独立插件内）
#   <plugin>/skills/                         — 插件本地 Skill（暂存知识管理等）
# 兼容旧布局：子模块不存在时回退到仓库根的对应目录。
REPO_ROOT="$(cd "$PLUGIN_ROOT/../.." && pwd)"
SKILLS_VENDOR="$REPO_ROOT/vendor/cannbot-skills"
SKILL_ROOT_LOCAL="$PLUGIN_ROOT/skills"

# Parse skill dependencies from AGENTS.md and agents/*.md frontmatter
if [ -f "$PLUGIN_ROOT/AGENTS.md" ]; then
  INCLUDED_SKILLS=$(python3 -c "
import re, sys
from pathlib import Path

plugin_root = Path('$PLUGIN_ROOT')
all_skills = set()

md_files = [plugin_root / 'AGENTS.md']
agents_dir = plugin_root / 'agents'
if agents_dir.is_dir():
    md_files.extend(sorted(agents_dir.glob('*.md')))

for md_file in md_files:
    if not md_file.is_file():
        continue
    content = md_file.read_text()
    m = re.match(r'^---\n(.*?)\n---', content, re.DOTALL)
    if m:
        fm = m.group(1)
        sm = re.search(r'^skills:\n((?:\s+-\s+.+\n?)*)', fm, re.MULTILINE)
        if sm:
            all_skills.update(re.findall(r'^\s+-\s+(.+)$', sm.group(0), re.MULTILINE))

filtered = sorted(s for s in all_skills if not re.search(r'triton', s, re.IGNORECASE))
print(' '.join(filtered))
" 2>/dev/null)
  if [ -z "$INCLUDED_SKILLS" ]; then
    warn "Failed to parse skill dependencies from AGENTS.md, using fallback"
    INCLUDED_SKILLS="npu-arch ascendc-api-best-practices ascendc-docs-search ascendc-tiling-design ascendc-crash-debug tilelang2ascend-case-simplifier tilelang2ascend-operator-project-init ops-profiling ascendc-precision-debug tilelang2ascend-precision-tuning tilelang2ascend-tilelang-designer tilelang2ascend-translator tilelang2ascend-trace-recorder tilelang-op-design tilelang-op-develop tilelang-perf-optimization tilelang-performance-best-practices ascendc-perf-optimize tilelang2ascendc-knowledge"
  fi
else
  err "AGENTS.md not found at $PLUGIN_ROOT/AGENTS.md"
  exit 1
fi

# --- Provision missing dependency skills from the official skills repo ---
# 本地已存在的 skill 绝不覆盖（<repo>/ops 与 <repo>/community/ops 均探测）；
# 仅对 AGENTS.md 声明依赖中缺失的 skill，从
# https://gitcode.com/cann/cannbot-skills 拉取，并按上游结构原样落盘：
# 上游 ops/ 下的 skill → <repo>/ops，上游 community/ops/ 下的 → <repo>/community/ops。
# 幂等：依赖齐全时不访问网络；二次运行直接跳过。可用 CANNBOT_SKILLS_REPO 覆盖仓库地址。
SKILLS_REPO_URL="${CANNBOT_SKILLS_REPO:-https://gitcode.com/cann/cannbot-skills.git}"
SKILLS_CACHE_DIR="$REPO_ROOT/.cannbot-skills"
# 上游仓库缺失 skill 的负缓存（避免每次运行都为已证缺失的 skill 拉取仓库），7 天过期
SKILLS_MISSING_CACHE="$SKILLS_CACHE_DIR/.repo-missing"
MISSING_TTL_DAYS=7

provision_skills_from_repo() {
    local need_fetch="" name
    # skills 由 vendor/cannbot-skills 子模块提供：齐全则直接返回；
    # 不齐全时也不联网补取（避免写入子模块工作区），只告警。
    if [ -d "$SKILLS_VENDOR/ops" ]; then
        local vendor_missing=""
        for name in $INCLUDED_SKILLS; do
            [ -n "$EXCLUDED_SKILL" ] && [ "$name" = "$EXCLUDED_SKILL" ] && continue
            echo "$name" | grep -qi "triton" && continue
            [ -d "$SKILL_ROOT_OPS/$name" ] || [ -d "$SKILL_ROOT_COMMUNITY/$name" ] || [ -d "$SKILL_ROOT_KNOWLEDGE/$name" ] || [ -d "$SKILL_ROOT_LOCAL/$name" ] || vendor_missing="$vendor_missing $name"
        done
        [ -z "$vendor_missing" ] && return 0
        warn "skills missing in vendor/cannbot-skills:$vendor_missing (skip network provisioning)"
        return 0
    fi
    for name in $INCLUDED_SKILLS; do
        [ -n "$EXCLUDED_SKILL" ] && [ "$name" = "$EXCLUDED_SKILL" ] && continue
        echo "$name" | grep -qi "triton" && continue
        [ -d "$SKILL_ROOT_OPS/$name" ] && continue
        [ -d "$SKILL_ROOT_COMMUNITY/$name" ] && continue
        [ -d "$SKILL_ROOT_KNOWLEDGE/$name" ] && continue
        [ -d "$SKILL_ROOT_LOCAL/$name" ] && continue
        need_fetch="$need_fetch $name"
    done
    [ -z "$need_fetch" ] && return 0

    # 负缓存命中且未过期 → 跳过网络。
    # 缓存首行为查找逻辑版本标记：查找路径结构变化时 bump 版本号，
    # 使旧缓存（按旧路径结构记录的"缺失"结论）自动失效，避免新路径下被误跳过。
    if [ -f "$SKILLS_MISSING_CACHE" ] && [ "$(head -n 1 "$SKILLS_MISSING_CACHE")" = "#lookup-v2" ]; then
        local age=$(( ($(date +%s) - $(stat -c %Y "$SKILLS_MISSING_CACHE")) / 86400 ))
        if [ "$age" -lt "$MISSING_TTL_DAYS" ]; then
            local still_needed=""
            for name in $need_fetch; do
                grep -qxF "$name" "$SKILLS_MISSING_CACHE" || still_needed="$still_needed $name"
            done
            need_fetch="$still_needed"
            [ -z "$need_fetch" ] && return 0
        fi
    fi

    info "Fetching dependency skills from $SKILLS_REPO_URL"
    if [ -d "$SKILLS_CACHE_DIR/.git" ]; then
        git -C "$SKILLS_CACHE_DIR" pull --quiet --depth 1 2>/dev/null \
            || warn "skills repo update failed, using cached copy"
    else
        rm -rf "$SKILLS_CACHE_DIR"
        if ! git clone --depth 1 --quiet "$SKILLS_REPO_URL" "$SKILLS_CACHE_DIR" 2>/dev/null; then
            rm -rf "$SKILLS_CACHE_DIR"
            err "Failed to clone $SKILLS_REPO_URL (check network/proxy)"
            return 1
        fi
        ok "skills repo cloned → $SKILLS_CACHE_DIR"
    fi

    # 目标目录：与上游 cannbot-skills 结构保持一致——上游 ops/ 下的 skill 拷入
    # <repo>/ops，上游 community/ops/ 下的 skill 拷入 <repo>/community/ops
    # （目标根目录不存在时按需创建）。knowledge 类 skill 上游位于
    # plugins-community/cannbot-knowledge/skills/（独立插件的 skills 目录），
    # 同样归入 community/ops 目标根，安装循环扫描时即可发现。
    local copied=0 missing="" target_root src
    for name in $need_fetch; do
        if [ -d "$SKILLS_CACHE_DIR/ops/$name" ]; then
            src="$SKILLS_CACHE_DIR/ops/$name"
            target_root="$SKILL_ROOT_OPS"
        elif [ -d "$SKILLS_CACHE_DIR/community/ops/$name" ]; then
            src="$SKILLS_CACHE_DIR/community/ops/$name"
            target_root="$SKILL_ROOT_COMMUNITY"
        elif [ -d "$SKILLS_CACHE_DIR/plugins-community/cannbot-knowledge/skills/$name" ]; then
            src="$SKILLS_CACHE_DIR/plugins-community/cannbot-knowledge/skills/$name"
            target_root="$SKILL_ROOT_COMMUNITY"
        else
            missing="$missing $name"
            continue
        fi
        mkdir -p "$target_root"
        rm -rf "$target_root/$name"
        cp -r "$src" "$target_root/$name"
        copied=$((copied + 1))
    done
    [ "$copied" -gt 0 ] && ok "skills provisioned → ops/ + community/ops/ ($copied items)"
    if [ -n "$missing" ]; then
        warn "not found in skills repo:$missing"
        # 写入负缓存（重建整个清单：本次全部 need_fetch 中未拷入的即为缺失）。
        # 首行写入查找逻辑版本标记，路径结构变化时 bump 以使旧缓存失效。
        : > "$SKILLS_MISSING_CACHE"
        echo "#lookup-v2" >> "$SKILLS_MISSING_CACHE"
        for name in $missing; do
            echo "$name" >> "$SKILLS_MISSING_CACHE"
        done
    fi
    return 0
}

# --- Parse arguments (project-level target path defaults to the current directory) ---
while [ $# -gt 0 ]; do
    case "$1" in
        --help|-h)          show_help; exit 0 ;;
        --target)
            [ $# -ge 2 ] && [ -n "$2" ] || { echo "Error: --target requires a directory"; exit 1; }
            [ "$TARGET_GIVEN" -eq 0 ] || { echo "Error: target directory given more than once"; exit 1; }
            TARGET_DIR="$2"; TARGET_GIVEN=1; shift 2; continue ;;
        global|project)     LEVEL="$1" ;;
        opencode|claude|codex|dsh|trae|cursor|copilot|codearts)   TOOL="$1" ;;
        --knowledge-root)
            [ $# -ge 2 ] && [ -n "$2" ] || { echo "Error: --knowledge-root requires a directory"; exit 1; }
            KNOWLEDGE_ROOT_ARG="$2"; KNOWLEDGE_ROOT_EXPLICIT=1; shift 2; continue ;;
        --knowledge-root=*)
            KNOWLEDGE_ROOT_ARG="${1#--knowledge-root=}"
            [ -n "$KNOWLEDGE_ROOT_ARG" ] || { echo "Error: --knowledge-root requires a directory"; exit 1; }
            KNOWLEDGE_ROOT_EXPLICIT=1 ;;
        --no-knowledge)     KNOWLEDGE_DISABLED=1 ;;
        --knowledge-update) KNOWLEDGE_UPDATE=1 ;;
        --knowledge-platform)
            [ $# -ge 2 ] && [ -n "$2" ] || { echo "Error: --knowledge-platform requires a value"; exit 1; }
            KNOWLEDGE_PLATFORM="$2"; shift 2; continue ;;
        --knowledge-platform=*)
            KNOWLEDGE_PLATFORM="${1#--knowledge-platform=}"
            [ -n "$KNOWLEDGE_PLATFORM" ] || { echo "Error: --knowledge-platform requires a value"; exit 1; } ;;
        --strict-knowledge) STRICT_KNOWLEDGE=1 ;;
        -*)  echo "Error: Unknown option '$1'. Valid options: --help, --target <dir>, --knowledge-root <dir>, --no-knowledge, --knowledge-update, --knowledge-platform <id>, --strict-knowledge."; exit 1 ;;
        *)   [ "$TARGET_GIVEN" -eq 0 ] || { echo "Error: unexpected extra argument '$1'"; exit 1; }
             TARGET_DIR="$1"; TARGET_GIVEN=1 ;;
    esac
    shift
done

if [ "$KNOWLEDGE_DISABLED" -eq 1 ] && [ "$KNOWLEDGE_ROOT_EXPLICIT" -eq 1 ]; then
    echo "Error: --no-knowledge cannot be combined with --knowledge-root"
    exit 1
fi

if [ "$LEVEL" = "global" ] && [ "$TARGET_GIVEN" -eq 1 ]; then
    warn "global level ignores the target directory; installing into the user config root"
    TARGET_DIR=""; TARGET_GIVEN=0
fi

# Resolve the install target: project-level installs land in <target>, which
# defaults to the current directory (the historical behaviour).
TARGET_DIR="${TARGET_DIR:-$PWD}"
if [ ! -d "$TARGET_DIR" ]; then
    err "Target directory not found: $TARGET_DIR"
    exit 1
fi
TARGET_DIR="$(cd "$TARGET_DIR" && pwd)"
cd "$TARGET_DIR"
INVOCATION_DIR="$TARGET_DIR"

# Codex/DSH project root: explicit target > $CANNBOT_PROJECT_ROOT > nearest .git
# ancestor > $PWD. Only a defaulted target walks up to the repository root, so
# "omit the path" stays predictable.
PROJECT_ROOT="$TARGET_DIR"
if { [ "$TOOL" = "codex" ] || [ "$TOOL" = "dsh" ]; } && [ "$TARGET_GIVEN" -eq 0 ]; then
    if [ -n "${CANNBOT_PROJECT_ROOT:-}" ]; then
        PROJECT_ROOT="$(cd "$CANNBOT_PROJECT_ROOT" 2>/dev/null && pwd)" || {
            err "CANNBOT_PROJECT_ROOT not found: $CANNBOT_PROJECT_ROOT"; exit 1; }
    else
        PROJECT_ROOT="$(git rev-parse --show-toplevel 2>/dev/null || echo "$PWD")"
    fi
fi

# 知识配置（.cannbot/knowledge.env）和暂存知识目录跟随工程根：Codex/DSH 的编排协议、技能和
# asc-devkit 软链都在 PROJECT_ROOT，这些文件放在别处的话，从工程根启动的会话找不到它们。
KNOWLEDGE_PROJECT_ROOT="$TARGET_DIR"
if [ "$TOOL" = "codex" ] || [ "$TOOL" = "dsh" ]; then
    KNOWLEDGE_PROJECT_ROOT="$PROJECT_ROOT"
fi

# 子模块自动初始化：用户按文档执行普通 git clone 即可，不需要感知 submodule。
# 失败时保留 provision_skills_from_repo() 的原有仓库兜底逻辑。
if [ ! -d "$SKILLS_VENDOR/ops" ] \
   && git -C "$REPO_ROOT" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    info "Initializing vendor/cannbot-skills submodule..."
    git -C "$REPO_ROOT" submodule update --init --recursive vendor/cannbot-skills \
        || warn "submodule init failed, falling back to skills repo provisioning"
fi

# 必须在子模块初始化之后选择路径，否则首次安装会误用仓库根目录的旧布局。
if [ -d "$SKILLS_VENDOR/ops" ]; then
    SKILL_ROOT_OPS="$SKILLS_VENDOR/ops"
    SKILL_ROOT_COMMUNITY="$SKILLS_VENDOR/community/ops"
    SKILL_ROOT_KNOWLEDGE="$SKILLS_VENDOR/plugins-community/cannbot-knowledge/skills"
else
    SKILL_ROOT_OPS="$REPO_ROOT/ops"
    SKILL_ROOT_COMMUNITY="$REPO_ROOT/community/ops"
    SKILL_ROOT_KNOWLEDGE="$REPO_ROOT/plugins-community/cannbot-knowledge/skills"
fi

provision_skills_from_repo

# 版本号以 .claude-plugin/plugin.json 为准，避免两处各写一份后不一致
VERSION="$(python3 -c "import json; print(json.load(open('$PLUGIN_ROOT/.claude-plugin/plugin.json'))['version'])" 2>/dev/null || echo "$VERSION")"

# Determine config root directory
if [ "$LEVEL" = "global" ]; then
    if [ "$TOOL" = "opencode" ]; then
        CONFIG_ROOT="$HOME/.config/opencode"
    elif [ "$TOOL" = "trae" ]; then
        echo "Error: Global installation is not supported for Trae. Use project-level instead."
        exit 1
    elif [ "$TOOL" = "cursor" ]; then
        CONFIG_ROOT="$HOME/.cursor"
    elif [ "$TOOL" = "copilot" ]; then
        CONFIG_ROOT="$HOME/.copilot"
    elif [ "$TOOL" = "codearts" ]; then
        CONFIG_ROOT="$HOME/.codeartsdoer"
    elif [ "$TOOL" = "codex" ]; then
        # Codex 用户配置根：custom agents / AGENTS.md（技能根另见 SKILL_DISCOVERY_ROOT）
        CONFIG_ROOT="$HOME/.codex"
    elif [ "$TOOL" = "dsh" ]; then
        # DSH 用户数据根：$DSH_HOME，默认 ~/.dsh（其下 skills/ 即 user-dsh 技能根）
        CONFIG_ROOT="${DSH_HOME:-$HOME/.dsh}"
    else
        CONFIG_ROOT="$HOME/.claude"
    fi
else
    if [ "$TOOL" = "opencode" ]; then
        CONFIG_ROOT="$TARGET_DIR/.opencode"
    elif [ "$TOOL" = "trae" ]; then
        CONFIG_ROOT="$TARGET_DIR/.trae"
    elif [ "$TOOL" = "cursor" ]; then
        CONFIG_ROOT="$TARGET_DIR/.cursor"
    elif [ "$TOOL" = "copilot" ]; then
        CONFIG_ROOT="$TARGET_DIR/.github"
    elif [ "$TOOL" = "codearts" ]; then
        CONFIG_ROOT="$TARGET_DIR/.codeartsdoer"
    elif [ "$TOOL" = "codex" ]; then
        CONFIG_ROOT="$PROJECT_ROOT/.codex"
    elif [ "$TOOL" = "dsh" ]; then
        CONFIG_ROOT="$PROJECT_ROOT/.dsh"
    else
        CONFIG_ROOT="$TARGET_DIR/.claude"
    fi
fi

CANNBOT_DIR="$CONFIG_ROOT"

# ── Agent 定义渲染（各工具共用）──────────────────────────────
# 直接软链仓库内的 agent 定义会让其中的相对路径（workflows/…、
# .claude/skills/…）在用户项目里解析失败：安装后 workflows 与 skills
# 落在配置根下，而不是项目根。这里在安装时把路径替换成真实位置。
CANNBOT_RENDERED_MARKER="<!-- cannbot-rendered-agent -->"

sed_escape_replacement() {
    printf '%s' "$1" | sed 's/[&|\\]/\\&/g'
}

is_rendered_agent_file() {
    [ -f "$1" ] && grep -qF "$CANNBOT_RENDERED_MARKER" "$1" 2>/dev/null
}

render_agent_definition() {
    local src="$1" dest="$2" tmpdir tmp config_abs skill_abs hooks_abs devkit_abs
    config_abs="$(sed_escape_replacement "$(realpath -m "$CONFIG_ROOT")")"
    skill_abs="$(sed_escape_replacement "$(realpath -m "$SKILL_DISCOVERY_ROOT")")"
    hooks_abs="$(sed_escape_replacement "$(realpath "$PLUGIN_ROOT/hooks")")"
    # <config> / <skills> / <asc-devkit> 是定义里的占位符，按安装位置换成绝对路径。
    # asc-devkit 到第 4 步才 clone，这里按预期位置渲染即可。
    devkit_abs="$(sed_escape_replacement "$(realpath -m "$ASC_DEVKIT_DIR")")"
    tmpdir="$(dirname "$dest")"
    mkdir -p "$tmpdir" || return 1
    # 临时文件建在目标同目录：mv 即 rename，替换是原子的，也不会跨文件系统退化复制
    tmp="$(mktemp "$tmpdir/.cannbot-render.XXXXXX")" || return 1
    # workflows/ 只在后面紧跟路径段时替换，避免把说明性文字（如 "workflows/ 目录"）改坏。
    # 相对路径规则必须排在占位符展开之前：工程放在 .../workflows/demo 这类路径下时，
    # 展开出的绝对路径会被排在其后的 workflows/ 规则再加一次前缀。
    if ! sed \
        -e "s|workflows/\([A-Za-z]\)|${config_abs}/workflows/\1|g" \
        -e "s|\.claude/skills/|${skill_abs}/|g" \
        -e "s|\.claude/hooks/|${hooks_abs}/|g" \
        -e "s|\.claude/settings\.json|${config_abs}/settings.json|g" \
        -e "s|<config>|${config_abs}|g" \
        -e "s|<skills>|${skill_abs}|g" \
        -e "s|<asc-devkit>|${devkit_abs}|g" \
        "$src" > "$tmp"; then
        rm -f "$tmp"
        return 1
    fi
    printf '\n%s\n' "$CANNBOT_RENDERED_MARKER" >> "$tmp"
    # 发布前校验产物非空且带标记，避免把半截内容换上去
    if [ ! -s "$tmp" ] || ! grep -qF "$CANNBOT_RENDERED_MARKER" "$tmp"; then
        rm -f "$tmp"
        return 1
    fi
    chmod 644 "$tmp"
    mv -f "$tmp" "$dest"
}

# 编排指令（CLAUDE.md / AGENTS.md）的渲染。与 Agent 定义不同：这里的 .claude/hooks/state/
# 是 Claude Code 门禁状态目录的说明，不能替换；只处理占位符和 workflows/ 相对路径。
CANNBOT_RENDERED_INSTRUCTIONS_MARKER="<!-- cannbot-rendered-instructions -->"

is_rendered_instructions_file() {
    [ -f "$1" ] && grep -qF "$CANNBOT_RENDERED_INSTRUCTIONS_MARKER" "$1" 2>/dev/null
}

render_orchestrator_instructions() {
    local src="$1" dest="$2" tmpdir tmp config_abs skill_abs devkit_abs
    config_abs="$(sed_escape_replacement "$(realpath -m "$CONFIG_ROOT")")"
    skill_abs="$(sed_escape_replacement "$(realpath -m "$SKILL_DISCOVERY_ROOT")")"
    devkit_abs="$(sed_escape_replacement "$(realpath -m "$ASC_DEVKIT_DIR")")"
    tmpdir="$(dirname "$dest")"
    mkdir -p "$tmpdir" || return 1
    tmp="$(mktemp "$tmpdir/.cannbot-render.XXXXXX")" || return 1
    # 同上：workflows/ 相对路径先替换，再做占位符展开
    if ! sed \
        -e "s|workflows/\([A-Za-z]\)|${config_abs}/workflows/\1|g" \
        -e "s|<config>|${config_abs}|g" \
        -e "s|<skills>|${skill_abs}|g" \
        -e "s|<asc-devkit>|${devkit_abs}|g" \
        "$src" > "$tmp"; then
        rm -f "$tmp"
        return 1
    fi
    if [ ! -s "$tmp" ]; then
        rm -f "$tmp"
        return 1
    fi
    chmod 644 "$tmp"
    mv -f "$tmp" "$dest"
}

# 项目级指令文件写成带标记的渲染副本，不用软链：软链保留的是仓库相对路径，在用户工程里解析不到。
render_project_instructions() {
    render_orchestrator_instructions "$PLUGIN_ROOT/AGENTS.md" "$1" || return 1
    printf '\n%s\n' "$CANNBOT_RENDERED_INSTRUCTIONS_MARKER" >> "$1"
}

# --- Discovery roots (Codex uses a skill root separate from its config root) ---
SKILL_DISCOVERY_ROOT="$CANNBOT_DIR/skills"
AGENT_DISCOVERY_ROOT="$CANNBOT_DIR/agents"
CODEX_AGENT_TEMPLATE_ROOT="$PLUGIN_ROOT/agents/codex"
if [ "$TOOL" = "codex" ]; then
    if [ "$LEVEL" = "global" ]; then
        SKILL_DISCOVERY_ROOT="$HOME/.agents/skills"
    else
        SKILL_DISCOVERY_ROOT="$PROJECT_ROOT/.agents/skills"
    fi
fi

# Tools whose primary config file is AGENTS.md (Claude uses CLAUDE.md).
AGENTS_MD_TOOL=false
case "$TOOL" in
    opencode|trae|cursor|copilot|codearts|codex|dsh) AGENTS_MD_TOOL=true ;;
esac

# 接了 hook 门禁的宿主：Claude 走 settings.json，OpenCode 走 cannbot-gate.ts 桥接。
# 其余宿主没有可用的 hook 适配，门禁由 AGENTS.md 与 Agent 定义的 prompt 约束承担。
HOOKS_ENABLED=false
case "$TOOL" in claude|opencode) HOOKS_ENABLED=true ;; esac

# --- Managed-entry helpers ---
# 安装器只允许替换自己创建的条目：链接解析后落在插件/技能源目录下，或由这些
# 路径产生的断链。用户自己的软链、真实文件与目录一律保留（不删用户内容）。
MANAGED_ROOTS=()
for _root in "$PLUGIN_ROOT" "$REPO_ROOT/ops" "$REPO_ROOT/community/ops" \
             "$SKILLS_VENDOR" "$SKILLS_VENDOR/ops" "$SKILLS_VENDOR/community/ops"; do
    if _resolved="$(realpath "$_root" 2>/dev/null)"; then
        [ -n "$_resolved" ] && MANAGED_ROOTS+=("$_resolved")
    fi
done
unset _root _resolved

is_installer_link() {
    local link="$1" raw resolved root
    [ -L "$link" ] || return 1
    raw="$(readlink "$link" 2>/dev/null)" || return 1
    [ -n "$raw" ] || return 1
    if resolved="$(readlink -f "$link" 2>/dev/null)"; then
        for root in "${MANAGED_ROOTS[@]}"; do
            case "$resolved" in "$root"/*) return 0 ;; esac
        done
        return 1
    fi
    # 断链：已无有效目标，可安全清理/重建（例如插件 clone 被移动后重装）
    return 0
}

# Codex Agent TOML 是本安装器生成的真实文件（非软链）
is_installer_generated_file() {
    [ -f "$1" ] && grep -q "This is the Codex custom-agent adapter" "$1" 2>/dev/null
}

# 指令文件（CLAUDE.md / AGENTS.md）是否由本安装器创建：带渲染标记的副本，
# 或早期版本留下的"指向插件 AGENTS.md 的软链"。工程里用户自己的同名文件一律保留。
is_installer_instructions() {
    if [ -L "$1" ]; then
        [ "$(readlink -f "$1" 2>/dev/null)" = "$(realpath "$PLUGIN_ROOT/AGENTS.md")" ]
    else
        is_rendered_instructions_file "$1"
    fi
}

# 早期版本整份写入的指令文件：以插件 frontmatter 开头的文件（含软链指向的文件），同样属于安装器
is_installer_full_copy() {
    [ -f "$1" ] \
        && head -n 1 "$1" | tr -d '\r' | grep -qx -- '---' \
        && head -n 5 "$1" | grep -q 'name: tilelang2ascendc-ops-generator'
}

# 整份属于安装器的指令文件（软链、渲染副本、早期整份副本）。预览与全局级合并共用这一判定：
# 用户文件里提到插件名不算，只有以插件 frontmatter 开头的整份副本才由安装器替换。
is_installer_owned_instructions() {
    is_installer_instructions "$1" || is_installer_full_copy "$1"
}

# --- Knowledge helpers -------------------------------------------------------
# 固定知识（cannbot-knowledge，只读）与插件暂存知识（plugin/knowledge，项目内可写）
# 是两套独立的知识来源，安装期分别处理，运行期分别检索。

KNOWLEDGE_REPO_URL="${CANNBOT_KNOWLEDGE_REPO_URL:-https://gitcode.com/cann/cannbot-knowledge.git}"

if [ "$KNOWLEDGE_ROOT_EXPLICIT" -eq 1 ]; then
    case "$KNOWLEDGE_ROOT_ARG" in
        "~"/*) KNOWLEDGE_DIR="$HOME/${KNOWLEDGE_ROOT_ARG#\~/}" ;;
        /*)    KNOWLEDGE_DIR="$KNOWLEDGE_ROOT_ARG" ;;
        *)     KNOWLEDGE_DIR="$PWD/$KNOWLEDGE_ROOT_ARG" ;;
    esac
else
    KNOWLEDGE_DIR="$REPO_ROOT/vendor/cannbot-knowledge"
fi

knowledge_repo_ready() {
    [ -d "$1/knowledge" ] && [ -f "$1/governance/schemas/registries.yaml" ]
}

# 读取 registries.yaml 的 platforms 顶层键；不依赖 PyYAML，安装前即可使用。
knowledge_platform_registered() {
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

# 只补自己的软链：目标已存在且指向别处时保留用户内容。
link_knowledge_skill() {
    local src="$1" dst="$2" current
    if [ -L "$dst" ]; then
        if [ ! -e "$dst" ]; then
            # 断链（常见于知识仓被移动或重装），可以安全重建。
            ln -sfn "$src" "$dst"
            return 0
        fi
        current="$(readlink -f "$dst" 2>/dev/null || true)"
        [ "$current" = "$(readlink -f "$src" 2>/dev/null || echo "$src")" ] && return 0
        warn "保留已存在条目（非本安装器创建）: $dst"
        return 0
    fi
    [ ! -e "$dst" ] || { warn "保留已存在条目（非本安装器创建）: $dst"; return 0; }
    mkdir -p "$(dirname "$dst")"
    ln -s "$src" "$dst"
}

write_knowledge_env() {
    local target="$1" root="$2" platform="$3" existing current_platform
    mkdir -p "$(dirname "$target")"
    if [ -f "$target" ]; then
        existing="$(sed -n 's/^[[:space:]]*\(export[[:space:]]*\)\{0,1\}CANNBOT_KNOWLEDGE_ROOT=//p' "$target" | tail -n 1 | tr -d "'\"")"
        current_platform="$(sed -n 's/^[[:space:]]*\(export[[:space:]]*\)\{0,1\}CANNBOT_KNOWLEDGE_PLATFORM=//p' "$target" | tail -n 1 | tr -d "'\"")"
        if [ -n "$existing" ] && [ "$existing" != "$root" ] && [ "$KNOWLEDGE_ROOT_EXPLICIT" -eq 0 ]; then
            warn "保留已有知识库绑定（根路径不同）: $target"
            return 0
        fi
        # 默认重复安装不重写；显式 --knowledge-root / --knowledge-platform 才更新绑定。
        if [ "$existing" = "$root" ] \
           && { [ "$KNOWLEDGE_ROOT_EXPLICIT" -eq 0 ] \
                || [ -z "$platform" ] \
                || [ "$current_platform" = "$platform" ]; }; then
            info "knowledge env already bound: $target"
            return 0
        fi
    fi
    {
        printf 'export CANNBOT_KNOWLEDGE_ROOT=%q\n' "$root"
        printf 'export CANNBOT_KNOWLEDGE_PROFILE=%q\n' "consumer"
        [ -n "$platform" ] && printf 'export CANNBOT_KNOWLEDGE_PLATFORM=%q\n' "$platform"
    } > "$target"
    ok "knowledge env → $target"
}

setup_fixed_knowledge() {
    if [ "$KNOWLEDGE_DISABLED" -eq 1 ]; then
        KNOWLEDGE_STATUS="disabled"
        KNOWLEDGE_SKILLS_STATUS="disabled"
        KNOWLEDGE_INDEX_STATE="disabled"
        info "Fixed knowledge disabled (--no-knowledge)"
        return 0
    fi

    local clone_ok=false install_ok=false stage log skill src canonical
    if knowledge_repo_ready "$KNOWLEDGE_DIR"; then
        info "Using fixed knowledge: $KNOWLEDGE_DIR"
    elif [ -e "$KNOWLEDGE_DIR" ]; then
        if [ "$KNOWLEDGE_ROOT_EXPLICIT" -eq 1 ]; then
            err "Not a cannbot-knowledge checkout: $KNOWLEDGE_DIR"
            exit 2
        fi
        warn "Existing path is not a cannbot-knowledge checkout: $KNOWLEDGE_DIR"
        KNOWLEDGE_STATUS="invalid"
        [ "$STRICT_KNOWLEDGE" -eq 1 ] && exit 2
        return 0
    else
        command -v git >/dev/null 2>&1 || {
            warn "git not available; fixed knowledge unavailable"
            KNOWLEDGE_STATUS="degraded"
            [ "$STRICT_KNOWLEDGE" -eq 1 ] && exit 2
            return 0
        }
        mkdir -p "$(dirname "$KNOWLEDGE_DIR")"
        info "Cloning cannbot-knowledge → $KNOWLEDGE_DIR"
        if git clone --depth 1 "$KNOWLEDGE_REPO_URL" "$KNOWLEDGE_DIR" >/dev/null 2>&1; then
            clone_ok=true
        else
            rm -rf "$KNOWLEDGE_DIR"
            warn "cannbot-knowledge clone failed; knowledge features will be degraded"
            KNOWLEDGE_STATUS="degraded"
            [ "$STRICT_KNOWLEDGE" -eq 1 ] && exit 2
            return 0
        fi
    fi

    knowledge_repo_ready "$KNOWLEDGE_DIR" || {
        warn "Invalid cannbot-knowledge checkout: $KNOWLEDGE_DIR"
        KNOWLEDGE_STATUS="invalid"
        [ "$STRICT_KNOWLEDGE" -eq 1 ] && exit 2
        return 0
    }

    if [ "$KNOWLEDGE_UPDATE" -eq 1 ] && [ "$clone_ok" != true ]; then
        if git -C "$KNOWLEDGE_DIR" pull --ff-only >/dev/null 2>&1; then
            ok "Fixed knowledge fast-forwarded"
        else
            warn "cannbot-knowledge update failed; using current checkout"
        fi
    fi

    KNOWLEDGE_COMMIT="$(git -C "$KNOWLEDGE_DIR" rev-parse HEAD 2>/dev/null || true)"
    KNOWLEDGE_INDEX="$KNOWLEDGE_DIR/artifacts/indexes/knowledge.sqlite3"

    # 显式指定平台时按知识仓注册值校验，避免把非法值写进 knowledge.env 后才在检索期失败。
    # 不依赖 PyYAML：首次安装时依赖由知识仓安装器稍后补齐。
    if [ -n "$KNOWLEDGE_PLATFORM" ] \
       && ! knowledge_platform_registered "$KNOWLEDGE_DIR/governance/schemas/registries.yaml" "$KNOWLEDGE_PLATFORM"; then
        err "Unknown knowledge platform: $KNOWLEDGE_PLATFORM"
        exit 2
    fi

    # 知识仓安装器在临时项目目录执行：只借用它安装依赖、建索引、校验知识根，
    # 不向真实工程注入 prompt 块（插件自己的 AGENTS.md 负责编排与检索路由）。
    stage="$(mktemp -d "${TMPDIR:-/tmp}/cannbot-knowledge.XXXXXX")"
    log="$(mktemp "${TMPDIR:-/tmp}/cannbot-knowledge-install.XXXXXX.log")"
    case "$TOOL" in
        dsh|codearts) set -- claude ;;
        *)            set -- "$TOOL" ;;
    esac
    # 索引已经建好时不再下载外部文档资源：那一步要联网，失败会让安装器失败、
    # 知识被标成 degraded，而检索只需要已有的索引
    SKIP_RESOURCES=()
    [ -f "$KNOWLEDGE_INDEX" ] && SKIP_RESOURCES=(--skip-resources)
    if bash "$KNOWLEDGE_DIR/install.sh" "$1" "$stage" consumer \
        --knowledge-root "$KNOWLEDGE_DIR" \
        --skip-repository-update \
        ${KNOWLEDGE_PLATFORM:+--platform "$KNOWLEDGE_PLATFORM"} "${SKIP_RESOURCES[@]}" >"$log" 2>&1; then
        install_ok=true
        rm -f "$log"
    else
        warn "cannbot-knowledge installer failed; knowledge features may be degraded"
        tail -n 20 "$log" 2>/dev/null | sed 's/^/    /' || true
        info "knowledge installer log: $log"
    fi
    rm -rf "$stage"

    if [ -f "$KNOWLEDGE_INDEX" ]; then
        KNOWLEDGE_INDEX_STATE="ready"
    else
        KNOWLEDGE_INDEX_STATE="missing"
        warn "Knowledge search index missing: $KNOWLEDGE_INDEX"
    fi
    if [ "$install_ok" = true ] && [ "$KNOWLEDGE_INDEX_STATE" = "ready" ]; then
        KNOWLEDGE_STATUS="ready"
    else
        KNOWLEDGE_STATUS="degraded"
    fi

    # 固定知识 Skill 由知识仓提供，插件不复制其实现。
    for skill in knowledge-query ascendc-api-knowledge-query; do
        src="$KNOWLEDGE_DIR/.agents/skills/$skill"
        [ -d "$src" ] || { warn "knowledge skill missing in checkout: $skill"; continue; }
        # 直接链到工具自己的技能根。只有 Codex 的技能根是 .agents/skills，
        # 其余工具不在工程里另建 .agents/ 目录
        link_knowledge_skill "$src" "$SKILL_DISCOVERY_ROOT/$skill"
    done

    KNOWLEDGE_SKILLS_STATUS="ready"
    for skill in knowledge-query ascendc-api-knowledge-query; do
        [ -e "$SKILL_DISCOVERY_ROOT/$skill" ] || KNOWLEDGE_SKILLS_STATUS="degraded"
    done

    # 固定知识检索封装：链接到配置根，供各 Phase 统一调用。
    if [ -f "$PLUGIN_ROOT/scripts/knowledge_search.sh" ]; then
        link_knowledge_skill "$PLUGIN_ROOT/scripts/knowledge_search.sh" \
            "$CONFIG_ROOT/scripts/knowledge_search.sh"
    fi

    if [ "$LEVEL" = "global" ]; then
        write_knowledge_env "$HOME/.cannbot/knowledge.env" "$KNOWLEDGE_DIR" "$KNOWLEDGE_PLATFORM"
    else
        write_knowledge_env "$KNOWLEDGE_PROJECT_ROOT/.cannbot/knowledge.env" "$KNOWLEDGE_DIR" "$KNOWLEDGE_PLATFORM"
    fi

    if [ "$KNOWLEDGE_STATUS" != "ready" ]; then
        warn "Fixed knowledge status: $KNOWLEDGE_STATUS"
        [ "$STRICT_KNOWLEDGE" -eq 1 ] && exit 2
    fi
    return 0
}

setup_staging_knowledge() {
    STAGING_BUILTIN_DIR="$PLUGIN_ROOT/knowledge"
    if [ ! -f "$STAGING_BUILTIN_DIR/index.md" ]; then
        warn "Plugin staging knowledge bundle missing: $STAGING_BUILTIN_DIR"
        STAGING_STATUS="degraded"
        [ "$STRICT_KNOWLEDGE" -eq 1 ] && exit 2
        return 0
    fi

    # 只读挂载：<config>/knowledge → 插件内置 bundle
    if [ -L "$CONFIG_ROOT/knowledge" ]; then
        if [ "$(readlink -f "$CONFIG_ROOT/knowledge" 2>/dev/null || true)" != \
             "$(realpath "$STAGING_BUILTIN_DIR")" ]; then
            warn "保留已存在条目（非本安装器创建）: $CONFIG_ROOT/knowledge"
        fi
    elif [ -e "$CONFIG_ROOT/knowledge" ]; then
        warn "保留已存在目录（非本安装器创建）: $CONFIG_ROOT/knowledge"
    else
        mkdir -p "$CONFIG_ROOT"
        ln -sfn "$(realpath "$STAGING_BUILTIN_DIR")" "$CONFIG_ROOT/knowledge"
        ok "staging knowledge → $CONFIG_ROOT/knowledge"
    fi

    if [ "$LEVEL" = "project" ]; then
        if python3 "$PLUGIN_ROOT/skills/tilelang2ascendc-knowledge/scripts/knowledge_store.py" \
            initialize --project-root "$KNOWLEDGE_PROJECT_ROOT" --builtin-root "$STAGING_BUILTIN_DIR" >/dev/null 2>&1; then
            STAGING_PROJECT_DIR="$KNOWLEDGE_PROJECT_ROOT/.tilelang2ascendc/knowledge"
            STAGING_STATUS="ready"
            ok "project staging knowledge → $STAGING_PROJECT_DIR"
        else
            warn "Project staging knowledge initialization failed"
            STAGING_STATUS="degraded"
        fi
    else
        # 全局安装不写当前目录；首次运行时由 Skill 按项目惰性初始化。
        STAGING_STATUS="ready"
    fi

    if [ "$STAGING_STATUS" != "ready" ]; then
        [ "$STRICT_KNOWLEDGE" -eq 1 ] && exit 2
    fi
    return 0
}

# Clean up legacy cannbot subdirectory from previous installations.
# 只清理安装器自己创建的目录（软链或含 cannbot-manifest.json），不删用户目录。
if [ -L "$CONFIG_ROOT/$BRAND" ]; then
    rm -f "$CONFIG_ROOT/$BRAND"
elif [ -d "$CONFIG_ROOT/$BRAND" ]; then
    if [ -f "$CONFIG_ROOT/$BRAND/cannbot-manifest.json" ]; then
        rm -rf "$CONFIG_ROOT/$BRAND"
    else
        warn "保留已存在的目录（非本安装器创建）: $CONFIG_ROOT/$BRAND"
    fi
fi
# OpenCode: also clean legacy teams link
if [ "$TOOL" = "opencode" ] && [ -L "$CONFIG_ROOT/teams" ]; then
    rm -f "$CONFIG_ROOT/teams"
fi

show_banner
echo "  Tool:      $TOOL"
echo "  Level:     $LEVEL"
if [ "$LEVEL" = "project" ]; then
    echo "  Target:    $TARGET_DIR"
fi
if [ "$TOOL" = "codex" ] || [ "$TOOL" = "dsh" ]; then
    echo "  Project:   $PROJECT_ROOT"
    echo "  Skills:    $SKILL_DISCOVERY_ROOT"
fi
echo "  Path:      $CONFIG_ROOT"
echo ""

# --- Knowledge setup (fixed read-only + plugin staging) ---
setup_fixed_knowledge
setup_staging_knowledge
echo ""

# --- Step 0: Confirmation before installation ---
step "[0/5] Checking items to be installed..."

# Collect skills to install (from shared ops)
SKILLS_TO_INSTALL=""
SKILL_COUNT=0
for skill_dir in "$SKILL_ROOT_COMMUNITY"/*/ "$SKILL_ROOT_OPS"/*/ "$SKILL_ROOT_KNOWLEDGE"/*/ "$SKILL_ROOT_LOCAL"/*/; do
    [ -d "$skill_dir" ] || continue
    name=$(basename "$skill_dir")
    echo "$INCLUDED_SKILLS" | tr ' ' '\n' | grep -qxF "$name" || continue
    [ -n "$EXCLUDED_SKILL" ] && [ "$name" = "$EXCLUDED_SKILL" ] && continue
    SKILLS_TO_INSTALL="$SKILLS_TO_INSTALL $name"
    SKILL_COUNT=$((SKILL_COUNT + 1))
done

# Collect agents to install (from local agents/; Codex uses TOML custom agents)
AGENTS_TO_INSTALL=""
AGENT_COUNT=0
if [ "$TOOL" = "codex" ]; then
    for agent_entry in "$CODEX_AGENT_TEMPLATE_ROOT"/*.toml; do
        [ -f "$agent_entry" ] || continue
        name=$(basename "$agent_entry")
        base="${name%.toml}"
        [[ "$base" != $INCLUDED_AGENT_PATTERN ]] && continue
        AGENTS_TO_INSTALL="$AGENTS_TO_INSTALL $name"
        AGENT_COUNT=$((AGENT_COUNT + 1))
    done
else
    for agent_entry in "$LOCAL_AGENT_ROOT"/*; do
        [ -e "$agent_entry" ] || continue
        name=$(basename "$agent_entry")
        base="${name%.md}"
        [[ "$base" != $INCLUDED_AGENT_PATTERN ]] && continue
        AGENTS_TO_INSTALL="$AGENTS_TO_INSTALL $name"
        AGENT_COUNT=$((AGENT_COUNT + 1))
    done
fi

# Display installation plan
echo ""
echo -e "${BOLD}以下内容将被安装/替换：${NC}"
echo ""

if [ "$SKILL_COUNT" -gt 0 ]; then
    echo -e "${CYAN}Skills (${SKILL_COUNT} 项)：${NC}"
    for name in $SKILLS_TO_INSTALL; do
        target="$SKILL_DISCOVERY_ROOT/$name"
        if [ -e "$target" ] || [ -L "$target" ]; then
            echo -e "  ${YELLOW}$name${NC}"
        else
            echo -e "  ${GREEN}$name${NC}"
        fi
    done
    echo ""
fi

if [ "$AGENT_COUNT" -gt 0 ]; then
    echo -e "${CYAN}Agents (${AGENT_COUNT} 项)：${NC}"
    for name in $AGENTS_TO_INSTALL; do
        target="$AGENT_DISCOVERY_ROOT/$name"
        if [ -e "$target" ] || [ -L "$target" ]; then
            echo -e "  ${YELLOW}$name${NC}"
        else
            echo -e "  ${GREEN}$name${NC}"
        fi
    done
    echo ""
fi

echo -e "${CYAN}配置文件：${NC}"
if [ "$LEVEL" = "project" ]; then
    if [ "$AGENTS_MD_TOOL" = true ]; then
        if [ "$TOOL" = "codex" ] || [ "$TOOL" = "dsh" ]; then
            config_target="$PROJECT_ROOT/AGENTS.md"
        else
            config_target="$TARGET_DIR/AGENTS.md"
        fi
    else
        config_target="$TARGET_DIR/CLAUDE.md"
    fi
else
    if [ "$AGENTS_MD_TOOL" = true ]; then
        config_target="$CONFIG_ROOT/AGENTS.md"
    else
        config_target="$CONFIG_ROOT/CLAUDE.md"
    fi
fi
config_src="$PLUGIN_ROOT/AGENTS.md"
if [ "$AGENTS_MD_TOOL" = true ] && [ "$LEVEL" = "project" ] && [ "$config_target" = "$config_src" ]; then
    echo -e "  ${GREEN}$(basename "$config_target")${NC} (已存在，无需操作)"
elif [ -e "$config_target" ] || [ -L "$config_target" ]; then
    if is_installer_owned_instructions "$config_target"; then
        echo -e "  ${YELLOW}$(basename "$config_target")${NC} (安装器创建，将更新)"
    elif [ "$LEVEL" = "project" ]; then
        echo -e "  ${YELLOW}$(basename "$config_target")${NC} (已存在，将保留原文件)"
    else
        echo -e "  ${YELLOW}$(basename "$config_target")${NC} (已存在，将合并为受管块，写前备份)"
    fi
else
    echo -e "  ${GREEN}$(basename "$config_target")${NC} (将创建)"
fi

echo ""
echo -e "${BOLD}${YELLOW}注意：仅替换上述白名单内的内容，不影响其他已存在的 skills/agents${NC}"
echo ""
ok "开始安装..."
echo ""

# --- Step 1: Create directory symlinks ---
step "[1/5] Setting up CANNBot directory..."
mkdir -p "$CANNBOT_DIR"

step1_summary=""
step1_warns=""
if [ "$TOOL" = "opencode" ]; then
    # OpenCode: per-item symlinks for skills (from shared ops, whitelist filtered)
    mkdir -p "$CANNBOT_DIR/skills"
    skill_count=0
    skill_skipped=0
    for skill_dir in "$SKILL_ROOT_COMMUNITY"/*/ "$SKILL_ROOT_OPS"/*/ "$SKILL_ROOT_KNOWLEDGE"/*/ "$SKILL_ROOT_LOCAL"/*/; do
        [ -d "$skill_dir" ] || continue
        name=$(basename "$skill_dir")
        echo "$INCLUDED_SKILLS" | tr ' ' '\n' | grep -qxF "$name" || continue
        [ -n "$EXCLUDED_SKILL" ] && [ "$name" = "$EXCLUDED_SKILL" ] && continue
        target="$CANNBOT_DIR/skills/$name"
        if [ -e "$target" ] || [ -L "$target" ]; then
            if is_installer_link "$target"; then
                rm -f "$target"
            else
                warn "保留已存在条目（非本安装器创建）: $target"
                skill_skipped=$((skill_skipped + 1)); continue
            fi
        fi
        ln -sfn "$(realpath "$skill_dir")" "$target"
        skill_count=$((skill_count + 1))
    done
    step1_summary="skills(${skill_count}) "
    [ "$skill_skipped" -gt 0 ] && step1_warns="${step1_warns}\n  ${YELLOW}⚠${NC} 保留 ${skill_skipped} 个非本安装器创建的 skill 条目"

    # OpenCode: per-item rendered definitions for agents (from local agents/, whitelist filtered)
    # OpenCode 没有 .claude/ 目录，软链原始定义会让其中的 .claude/skills/… 路径失效，
    # 因此与其余工具一样渲染成含安装后绝对路径的真实文件。
    mkdir -p "$CANNBOT_DIR/agents"
    agent_count=0
    agent_skipped=0
    for agent_entry in "$LOCAL_AGENT_ROOT"/*; do
        [ -e "$agent_entry" ] || continue
        name=$(basename "$agent_entry")
        base_name="${name%.md}"
        [[ "$base_name" != $INCLUDED_AGENT_PATTERN ]] && continue
        target="$CANNBOT_DIR/agents/$name"
        if [ -e "$target" ] || [ -L "$target" ]; then
            if ! { is_installer_link "$target" || is_rendered_agent_file "$target"; }; then
                warn "保留已存在条目（非本安装器创建）: $target"
                agent_skipped=$((agent_skipped + 1)); continue
            fi
        fi
        if ! render_agent_definition "$agent_entry" "$target"; then
            warn "渲染失败，保留原 Agent 定义: $target"
            agent_skipped=$((agent_skipped + 1)); continue
        fi
        agent_count=$((agent_count + 1))
    done
    # 清理已移除 agent 的旧渲染产物（只动带本安装器标记的文件）
    for existing in "$CANNBOT_DIR/agents"/*; do
        is_rendered_agent_file "$existing" || continue
        existing_base=$(basename "$existing")
        existing_base="${existing_base%.md}"
        [[ "$existing_base" == $INCLUDED_AGENT_PATTERN ]] || rm -f "$existing"
    done
    step1_summary="${step1_summary}agents(${agent_count}) "
    [ "$agent_skipped" -gt 0 ] && step1_warns="${step1_warns}\n  ${YELLOW}⚠${NC} 保留 ${agent_skipped} 个非本安装器创建的 agent 条目"

    # OpenCode: per-item symlinks for hooks (from local hooks/)
    mkdir -p "$CANNBOT_DIR/hooks"
    hook_count=0
    hook_skipped=0
    for hook_entry in "$PLUGIN_ROOT/hooks"/*; do
        [ -f "$hook_entry" ] || continue
        name=$(basename "$hook_entry")
        target="$CANNBOT_DIR/hooks/$name"
        if [ -e "$target" ] || [ -L "$target" ]; then
            if is_installer_link "$target"; then
                rm -f "$target"
            else
                warn "保留已存在条目（非本安装器创建）: $target"
                hook_skipped=$((hook_skipped + 1)); continue
            fi
        fi
        ln -sfn "$(realpath "$hook_entry")" "$target"
        hook_count=$((hook_count + 1))
    done
    step1_summary="${step1_summary}hooks(${hook_count})"
    [ "$hook_skipped" -gt 0 ] && step1_warns="${step1_warns}\n  ${YELLOW}⚠${NC} 保留 ${hook_skipped} 个非本安装器创建的 hook 条目"

    # OpenCode: 门禁桥接插件；源文件在插件仓 opencode/plugin 下
    # OpenCode 没有 hooks.json，门禁由 cannbot-gate.ts 转调同一批 Python 钩子。
    # 只复制普通文件、目标目录先建、拷贝后用 find 报告（避免解析 ls 输出）。
    copy_dir() {
        local src="$1" dst="$2"
        [ -d "$src" ] || return 0
        mkdir -p "$dst"
        for f in "$src"/*; do
            [ -f "$f" ] || continue
            cp -f "$f" "$dst/$(basename "$f")"
        done
        ok "Installed $(basename "$src"): $(find "$dst" -maxdepth 1 -type f -printf '%f ')"
    }
    copy_dir "$PLUGIN_ROOT/opencode/plugin" "$CANNBOT_DIR/plugin"
    ok "Linked: $step1_summary"
else
    # Trae/Claude/Cursor/Copilot/CodeArts/Codex/DSH: create discovery directories
    mkdir -p "$SKILL_DISCOVERY_ROOT" "$AGENT_DISCOVERY_ROOT"
    if [ "$HOOKS_ENABLED" = true ]; then
        mkdir -p "$CONFIG_ROOT/hooks"
        ok "Prepared: skills/, agents/, hooks/"
    else
        ok "Prepared: ${SKILL_DISCOVERY_ROOT} , ${AGENT_DISCOVERY_ROOT}"
        info "$TOOL 未适配 hook 门禁：文档门禁与精度门禁由 AGENTS.md 和 Agent 定义的 prompt 约束承担"
    fi
fi
[ -n "$step1_warns" ] && echo -e "$step1_warns"

# Copy attention-patterns reference from translator to tilelang-designer.
# 该派生文件只写旧布局（<repo>/ops 与 <repo>/community/ops）；skills 来自
# vendor/cannbot-skills 子模块时绝不写入，避免脏化子模块工作区。
if [ -d "$SKILLS_VENDOR/ops" ]; then
    info "skills 来自子模块，跳过 attention-patterns 派生复制（不写子模块）"
else
    ATTN_SRC="$SKILL_ROOT_COMMUNITY/tilelang2ascend-translator/references/attention-patterns"
    ATTN_DST="$SKILL_ROOT_COMMUNITY/tilelang2ascend-tilelang-designer/references/attention-patterns"
    if [ -d "$ATTN_SRC" ]; then
        mkdir -p "$(dirname "$ATTN_DST")"
        rm -rf "$ATTN_DST"
        cp -r "$ATTN_SRC" "$ATTN_DST"
        ok "attention-patterns → tilelang-designer/references/"
    else
        warn "attention-patterns source not found, skipping copy"
    fi
fi

echo ""

# --- Step 2: Install config file (AGENTS.md / CLAUDE.md) ---
step "[2/5] Installing configuration..."

if [ "$LEVEL" = "project" ]; then
    if [ "$AGENTS_MD_TOOL" = true ]; then
        if [ "$TOOL" = "codex" ] || [ "$TOOL" = "dsh" ]; then
            config_target="$PROJECT_ROOT/AGENTS.md"
        else
            config_target="$TARGET_DIR/AGENTS.md"
        fi
    else
        config_target="$TARGET_DIR/CLAUDE.md"
    fi
else
    mkdir -p "$CONFIG_ROOT"
    if [ "$AGENTS_MD_TOOL" = true ]; then
        config_target="$CONFIG_ROOT/AGENTS.md"
    else
        config_target="$CONFIG_ROOT/CLAUDE.md"
    fi
fi

config_src="$PLUGIN_ROOT/AGENTS.md"
CONFIG_SKIPPED=false

if [ "$AGENTS_MD_TOOL" = true ] && [ "$LEVEL" = "project" ] && [ "$config_target" = "$config_src" ]; then
    ok "$(basename "$config_target") already in current directory"
else
    if [ "$LEVEL" = "global" ]; then
        RENDERED_AGENTS="$(mktemp)"
        if ! render_orchestrator_instructions "$config_src" "$RENDERED_AGENTS"; then
            rm -f "$RENDERED_AGENTS"
            err "cannot render instructions from $config_src"
            exit 1
        fi

        # 全局指令文件（~/.claude/CLAUDE.md、~/.codex/AGENTS.md、$DSH_HOME/AGENTS.md 等）常被
        # 用户自己的指令占用：已有用户内容时只替换本插件的受管块，绝不整份覆盖。
        # DSH 另需保留 dsh/ 派发协议的受管块。
        # 该文件也可能是 dotfiles 管理的软链：内容写进软链指向的真实文件，不用普通文件顶掉软链。
        INSTRUCTIONS_LINK="$config_target"
        [ -L "$INSTRUCTIONS_LINK" ] && [ -f "$INSTRUCTIONS_LINK" ] \
            && config_target="$(realpath "$INSTRUCTIONS_LINK")"
        MERGED_AGENTS="$(mktemp)"
        MERGE_STATUS="$(python3 - "$config_target" "$RENDERED_AGENTS" "$TOOL" "$MERGED_AGENTS" \
            "$(is_installer_owned_instructions "$config_target" && echo yes || echo no)" <<'PY'
import pathlib, re, sys

target, rendered, output = (pathlib.Path(sys.argv[index]) for index in (1, 2, 4))
tool, full_copy = sys.argv[3], sys.argv[5] == "yes"
instr_begin = "<!-- cannbot:tilelang2ascendc-ops-generator:instructions:start -->"
instr_end = "<!-- cannbot:tilelang2ascendc-ops-generator:instructions:end -->"
proto_begin = "<!-- cannbot:tilelang2ascendc-ops-generator:dsh-protocol:start -->"
proto_end = "<!-- cannbot:tilelang2ascendc-ops-generator:dsh-protocol:end -->"
keep_protocol = tool == "dsh"


def pattern(begin, end):
    return re.compile(re.escape(begin) + r".*?" + re.escape(end) + r"\n?", re.DOTALL)


def emit(status, text):
    output.write_text(text, encoding="utf-8")
    print(status)
    raise SystemExit(0)


body = rendered.read_text(encoding="utf-8").strip("\n")
block = f"{instr_begin}\n{body}\n{instr_end}"
existing = target.read_text(encoding="utf-8") if target.is_file() else ""

if not existing.strip():
    # 首次写入一律用受管块：用户之后追加的内容落在块外，重装时才不会被当成插件正文
    emit("create", f"{block}\n")

rest, protocol = existing, ""
if keep_protocol:
    match = pattern(proto_begin, proto_end).search(existing)
    protocol = match.group(0).strip("\n") if match else ""
    rest = pattern(proto_begin, proto_end).sub("", existing)
rest = pattern(instr_begin, instr_end).sub("", rest).strip("\n")
# 除受管块外只剩安装器写入的内容（is_installer_owned_instructions 判定，与预览同源）才算安装器
# 文件：只认以插件 frontmatter 开头的整份副本，用户文件里提到插件名不算
owned = not rest.strip() or full_copy
tail = f"\n\n{protocol}\n" if protocol else "\n"
new_text = f"{block}{tail}" if owned else f"{rest}\n\n{block}{tail}"
if new_text == existing:
    print("same")
    raise SystemExit(0)
emit("replace-owned" if owned else "merge-user", new_text)
PY
        )" || MERGE_STATUS="error"
        case "$MERGE_STATUS" in
            same)
                rm -f "$MERGED_AGENTS"
                ok "$(basename "$INSTRUCTIONS_LINK") already up to date (absolute paths for global mode)"
                ;;
            create)
                mv -f "$MERGED_AGENTS" "$config_target"
                ok "$(basename "$INSTRUCTIONS_LINK") (absolute paths for global mode)"
                ;;
            replace-owned|merge-user)
                chmod --reference="$config_target" "$MERGED_AGENTS"
                # 写前备份，放在软链所在目录（命名与 dsh/install.sh 一致，便于 uninstall.sh --purge 统一清理）。
                # 被替换的整份副本后面可能跟着用户追加的内容，所以 replace-owned 同样要备份
                INSTRUCTIONS_BACKUP="${INSTRUCTIONS_LINK}.bak.$(date +%Y%m%d%H%M%S)"
                cp -p "$config_target" "$INSTRUCTIONS_BACKUP" \
                    || { rm -f "$MERGED_AGENTS"; err "cannot back up $config_target"; exit 1; }
                info "backup : $INSTRUCTIONS_BACKUP"
                mv -f "$MERGED_AGENTS" "$config_target"
                if [ "$MERGE_STATUS" = "merge-user" ]; then
                    ok "$(basename "$INSTRUCTIONS_LINK") (merged into existing file, user content kept, absolute paths for global mode)"
                else
                    ok "$(basename "$INSTRUCTIONS_LINK") (absolute paths for global mode)"
                fi
                ;;
            *)
                rm -f "$MERGED_AGENTS"
                err "cannot write instructions into $config_target"
                exit 1
                ;;
        esac
        rm -f "$RENDERED_AGENTS"
    elif is_installer_instructions "$config_target"; then
        # 早期版本的软链或上次的渲染副本：刷新成当前内容
        if render_project_instructions "$config_target"; then
            ok "$(basename "$config_target") (rendered, absolute paths)"
        else
            warn "渲染失败，保留原有指令文件: $config_target"
        fi
    elif [ -e "$config_target" ] || [ -L "$config_target" ]; then
        # 项目级：工程里已有的指令文件可能是用户自己的规范，绝不覆盖（与 Codex/DSH 的既有规则一致）。
        CONFIG_SKIPPED=true
        if [ "$AGENTS_MD_TOOL" = true ]; then
            warn "$config_target 已存在，未覆盖（保留原文件）"
        else
            # Claude Code 会同时加载工程根与 .claude/ 下的 CLAUDE.md：编排协议改写到配置根
            alt_target="$CONFIG_ROOT/CLAUDE.md"
            mkdir -p "$CONFIG_ROOT"
            if [ -e "$alt_target" ] || [ -L "$alt_target" ]; then
                is_installer_instructions "$alt_target" \
                    || { warn "保留已存在条目（非本安装器创建）: $alt_target"; CONFIG_SKIPPED=blocked; }
            fi
            if [ "$CONFIG_SKIPPED" != "blocked" ] && render_project_instructions "$alt_target"; then
                info "插件编排协议（CLAUDE.md）写入 $alt_target"
            fi
            warn "$config_target 已存在，未覆盖（保留原文件）"
        fi
    else
        if render_project_instructions "$config_target"; then
            ok "$(basename "$config_target") (rendered, absolute paths)"
        else
            err "cannot render instructions into $config_target"
            exit 1
        fi
    fi
fi

# 工程根 AGENTS.md 是用户文件时，协议只落在配置目录。除 Claude Code 的 .claude/CLAUDE.md 外，没有宿主
# 会加载配置目录下的指令文件（Codex / OpenCode / TRAE / Cursor / Copilot / CodeArts / DSH 都只读工程根）：
# 这份渲染副本是供用户合并的底稿，必须提示协议未生效，不能报成安装成功。
if [ "$AGENTS_MD_TOOL" = true ] && [ "$LEVEL" = "project" ] && [ "$CONFIG_ROOT/AGENTS.md" != "$config_target" ]; then
    mkdir -p "$CONFIG_ROOT"
    config_alt="$CONFIG_ROOT/AGENTS.md"
    if [ -e "$config_alt" ] || [ -L "$config_alt" ]; then
        is_installer_instructions "$config_alt" || config_alt=""
    fi
    if [ -z "$config_alt" ]; then
        warn "保留已存在条目（非本安装器创建）: $CONFIG_ROOT/AGENTS.md"
    elif ! render_project_instructions "$config_alt"; then
        warn "渲染失败：$config_alt"
    elif [ "$CONFIG_SKIPPED" = true ]; then
        warn "编排协议未生效：工程根 AGENTS.md 未覆盖，$TOOL 也不读取 $config_alt；请合并：cat $config_alt >> $config_target"
    else
        info "AGENTS.md → $(basename "$CONFIG_ROOT")/"
    fi
fi

# Link workflows directory
if [ -d "$PLUGIN_ROOT/workflows" ]; then
    mkdir -p "$CONFIG_ROOT"
    ln -sfn "$(realpath "$PLUGIN_ROOT/workflows")" "$CONFIG_ROOT/workflows"
    ok "workflows"
else
    warn "workflows/ not found, skipping"
fi
echo ""

# --- Step 3: Configure tool discovery ---
step "[3/5] Configuring tool discovery..."

if [ "$TOOL" = "opencode" ]; then
    ok "Auto-scan: skills/, agents/"
else
    # Trae/Claude/Cursor/Copilot/CodeArts/Codex/DSH: per-skill discovery symlinks
    DISCOVERY="$SKILL_DISCOVERY_ROOT"

    link_count=0
    link_skipped=0
    for skill_dir in "$SKILL_ROOT_COMMUNITY"/*/ "$SKILL_ROOT_OPS"/*/ "$SKILL_ROOT_KNOWLEDGE"/*/ "$SKILL_ROOT_LOCAL"/*/; do
        [ -d "$skill_dir" ] || continue
        name=$(basename "$skill_dir")
        echo "$INCLUDED_SKILLS" | tr ' ' '\n' | grep -qxF "$name" || continue
        [ -n "$EXCLUDED_SKILL" ] && [ "$name" = "$EXCLUDED_SKILL" ] && continue
        target="$DISCOVERY/$name"
        if [ -e "$target" ] || [ -L "$target" ]; then
            if is_installer_link "$target"; then
                rm -f "$target"
            else
                warn "保留已存在条目（非本安装器创建）: $target"
                link_skipped=$((link_skipped + 1)); continue
            fi
        fi
        ln -sfn "$(realpath "$skill_dir")" "$target"
        link_count=$((link_count + 1))
    done

    for link in "$DISCOVERY"/*/; do
        link="${link%/}"
        [ -L "$link" ] && [ ! -e "$link" ] && is_installer_link "$link" && rm -f "$link"
    done
    [ "$link_skipped" -gt 0 ] && warn "保留 ${link_skipped} 个非本安装器创建的 skill 条目"

    ok "Skills: $link_count discovery symlinks"

    # Agent 定义渲染函数在 Step 1 之前已统一定义（OpenCode 分支同样使用）
    AGENT_DISCOVERY="$AGENT_DISCOVERY_ROOT"

    if [ "$TOOL" = "codex" ]; then
        # Codex custom agents: standalone TOML files (agents/codex/*.toml) with
        # __CANNBOT_AGENT_SOURCE__ resolved to the canonical .md role definition.
        # 写真实文件而非符号链接（Codex 可能忽略被链接的 agent TOML）。
        agent_link_count=0
        agent_skipped=0
        for agent_entry in "$CODEX_AGENT_TEMPLATE_ROOT"/*.toml; do
            [ -f "$agent_entry" ] || continue
            name=$(basename "$agent_entry")
            base="${name%.toml}"
            [[ "$base" != $INCLUDED_AGENT_PATTERN ]] && continue
            target="$AGENT_DISCOVERY/$name"
            if [ -e "$target" ] || [ -L "$target" ]; then
                if [ -L "$target" ] && [ ! -e "$target" ]; then
                    :                              # 断链（clone 移动等）→ 直接原子替换
                elif is_installer_generated_file "$target"; then
                    :                              # 本安装器产物 → 直接原子替换
                else
                    warn "保留已存在的 Agent 文件（非本安装器生成）: $target"
                    agent_skipped=$((agent_skipped + 1)); continue
                fi
            fi
            # 角色定义同样要渲染后再引用，否则 Codex 侧读到的仍是相对路径。
            # 与 .toml 一致做归属检查：用户自建的同名 .md 不得被覆盖。
            canonical="$AGENT_DISCOVERY/$base.md"
            if [ -e "$canonical" ] && ! is_rendered_agent_file "$canonical"; then
                warn "保留已存在的 Agent 定义（非本安装器生成）: $canonical"
                agent_skipped=$((agent_skipped + 1)); continue
            fi
            if ! render_agent_definition "$LOCAL_AGENT_ROOT/$base.md" "$canonical"; then
                warn "渲染失败，保留原 Agent 定义: $canonical"
                agent_skipped=$((agent_skipped + 1)); continue
            fi
            canonical="$(realpath "$canonical")"
            escaped_agent="$(echo "$canonical" | sed 's/[&|\\]/\\&/g')"
            tmpfile="$(mktemp "$AGENT_DISCOVERY/.cannbot-toml.XXXXXX")" || {
                warn "无法创建 TOML 临时文件，跳过: $target"
                agent_skipped=$((agent_skipped + 1)); continue
            }
            if ! sed "s|__CANNBOT_AGENT_SOURCE__|$escaped_agent|g" "$agent_entry" > "$tmpfile"; then
                rm -f "$tmpfile"
                warn "渲染 TOML 失败，保留原文件: $target"
                agent_skipped=$((agent_skipped + 1)); continue
            fi
            chmod 644 "$tmpfile"
            mv -f "$tmpfile" "$AGENT_DISCOVERY/$name"
            agent_link_count=$((agent_link_count + 1))
        done
        [ "$agent_skipped" -gt 0 ] && warn "保留 ${agent_skipped} 个非本安装器生成的 Agent 条目"
        # 清理已移除角色的旧渲染定义（只动带本安装器标记的文件）
        for existing in "$AGENT_DISCOVERY"/*.md; do
            is_rendered_agent_file "$existing" || continue
            existing_base=$(basename "$existing")
            existing_base="${existing_base%.md}"
            [[ "$existing_base" == $INCLUDED_AGENT_PATTERN ]] || rm -f "$existing"
        done
        ok "Agents: $agent_link_count Codex TOML custom agent(s)"
    else
        agent_link_count=0
        agent_skipped=0
        for agent_entry in "$LOCAL_AGENT_ROOT"/*; do
            [ -e "$agent_entry" ] || continue
            name=$(basename "$agent_entry")
            base="${name%.md}"
            [[ "$base" != $INCLUDED_AGENT_PATTERN ]] && continue
            target="$AGENT_DISCOVERY/$name"
            if [ -e "$target" ] || [ -L "$target" ]; then
                if ! { is_installer_link "$target" || is_rendered_agent_file "$target"; }; then
                    warn "保留已存在条目（非本安装器创建）: $target"
                    agent_skipped=$((agent_skipped + 1)); continue
                fi
            fi
            # 渲染成真实文件（含安装后的绝对路径），不再软链仓库源文件；
            # 同目录临时文件 + mv 原子替换，渲染失败时旧定义保持可读
            if ! render_agent_definition "$agent_entry" "$target"; then
                warn "渲染失败，保留原 Agent 定义: $target"
                agent_skipped=$((agent_skipped + 1)); continue
            fi
            agent_link_count=$((agent_link_count + 1))
        done

        for link in "$AGENT_DISCOVERY"/*; do
            [ -L "$link" ] && [ ! -e "$link" ] && is_installer_link "$link" && rm -f "$link"
        done
        # 清理已移除 agent 的旧渲染产物（只动带本安装器标记的文件）
        for existing in "$AGENT_DISCOVERY"/*; do
            is_rendered_agent_file "$existing" || continue
            existing_base=$(basename "$existing")
            existing_base="${existing_base%.md}"
            [[ "$existing_base" == $INCLUDED_AGENT_PATTERN ]] || rm -f "$existing"
        done
        [ "$agent_skipped" -gt 0 ] && warn "保留 ${agent_skipped} 个非本安装器创建的 agent 条目"

        if [ "$TOOL" = "dsh" ]; then
            ok "Agents: $agent_link_count rendered role definition(s) (DSH subagents are prompt-driven)"
        else
            ok "Agents: $agent_link_count rendered definition(s)"
        fi
    fi

    # 只有 Claude 在这里接 hook（hooks.json → settings.json + doc_gate.py / skill_script_hook.py）；
    # OpenCode 的 hook 已在第 1 步链接，由 cannbot-gate.ts 桥接调用。
    # 其余宿主没有可用的适配：Claude 格式的 hooks.json 带着未替换的占位符和 Claude 的事件名、
    # 工具名，装上去也不会生效；门禁由 AGENTS.md / Agent 定义 / SKILL.md 的 prompt 约束兜底。
    if [ "$HOOKS_ENABLED" = true ]; then
        # Claude: create per-hook discovery symlinks
        HOOK_DISCOVERY="$CONFIG_ROOT/hooks"

        hook_link_count=0
        hook_skipped=0
        for hook_entry in "$PLUGIN_ROOT/hooks"/*; do
            [ -f "$hook_entry" ] || continue   # hooks/ 下只链 hook 文件，忽略子目录
            name=$(basename "$hook_entry")
            target="$HOOK_DISCOVERY/$name"
            if [ -e "$target" ] || [ -L "$target" ]; then
                if is_installer_link "$target"; then
                    rm -f "$target"
                else
                    warn "保留已存在条目（非本安装器创建）: $target"
                    hook_skipped=$((hook_skipped + 1)); continue
                fi
            fi
            ln -sfn "$(realpath "$hook_entry")" "$target"
            hook_link_count=$((hook_link_count + 1))
        done

        for link in "$HOOK_DISCOVERY"/*; do
            [ -L "$link" ] && [ ! -e "$link" ] && is_installer_link "$link" && rm -f "$link"
        done
        [ "$hook_skipped" -gt 0 ] && warn "保留 ${hook_skipped} 个非本安装器创建的 hook 条目"

        ok "Hooks: $hook_link_count discovery symlinks"

        # --- Merge plugin hooks into .claude/settings.json (Claude tool only) ---
        # 已有的 settings.json 里是用户自己的 hooks / permissions / model 等配置：只合并本插件的
        # hook（同事件、同命令的旧条目换成安装器版本），其余内容原样保留；内容有变化才写，写前备份。
        if [ "$TOOL" = "claude" ]; then
            # settings.json 可能是指向 dotfiles 的软链：合并结果写进软链指向的真实文件，不让软链
            # 被普通文件取代；备份仍放在 settings.json 旁边，不弄脏 dotfiles 仓库
            SETTINGS_LINK="$CONFIG_ROOT/settings.json"
            SETTINGS_TARGET="$SETTINGS_LINK"
            if [ -L "$SETTINGS_LINK" ]; then
                SETTINGS_TARGET="$(realpath -m "$SETTINGS_LINK" 2>/dev/null || echo "$SETTINGS_LINK")"
            fi
            mkdir -p "$(dirname "$SETTINGS_TARGET")"
            # 临时文件与目标同目录，mv 才是原子替换
            MERGED_SETTINGS="$(mktemp "$(dirname "$SETTINGS_TARGET")/.settings.json.XXXXXX")"
            PLUGIN_ROOT_ABS="$(realpath "$PLUGIN_ROOT")"
            SETTINGS_STATUS="$(python3 - "$PLUGIN_ROOT/hooks/hooks.json" "$SETTINGS_TARGET" "$MERGED_SETTINGS" "$PLUGIN_ROOT_ABS" <<'PY'
import json, pathlib, re, sys

source, target, output, plugin_root = sys.argv[1:5]
manifest = json.loads(
    pathlib.Path(source).read_text(encoding="utf-8").replace("${CLAUDE_PLUGIN_ROOT}", plugin_root)
)
incoming = manifest.get("hooks", {})
path = pathlib.Path(target)
current = {}
if path.exists():
    try:
        current = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        current = None
    if not isinstance(current, dict):
        current = None
    if current is None:
        print("invalid")
        raise SystemExit(0)

original = json.dumps(current, sort_keys=True, ensure_ascii=False)
hooks = dict(current["hooks"]) if isinstance(current.get("hooks"), dict) else {}


def commands(group):
    if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
        return None  # 结构特殊的条目无法比较：原样保留，不参与去重
    keys = []
    for hook in group["hooks"]:
        command = hook.get("command", "") if isinstance(hook, dict) else ""
        # 插件 clone 搬家后，旧条目里的脚本路径会过期：比较时抹掉 hooks/ 之前的目录
        keys.append(command.split("/hooks/", 1)[-1] if "/hooks/" in command else command)
    return sorted(keys)


def script_of(key):
    match = re.match(r"[\w.-]+", key)
    return match.group(0) if match else ""


def classify(group):
    """本插件的条目：'same' 没改过（可以替换或清理），'custom' 改过参数，None 是用户自己的条目。"""
    key = commands(group)
    if key is None or not {script_of(item) for item in key} & PLUGIN_SCRIPTS:
        return None
    return "same" if key in INSTALLER_KEYS else "custom"


def report_customized(event, group):
    customized.append(event + ": " + "; ".join(hook.get("command", "") for hook in group["hooks"]))


PLUGIN_SCRIPTS, INSTALLER_KEYS, customized = set(), [], []
for groups in incoming.values():
    for group in groups:
        keys = commands(group) or []
        PLUGIN_SCRIPTS.update(script_of(key) for key in keys)
        INSTALLER_KEYS.append(keys)

for event, groups in incoming.items():
    existing = hooks.get(event, [])
    merged, used = [], set()
    for group in existing if isinstance(existing, list) else []:
        key = commands(group)
        same = None
        if key is not None:
            same = next((index for index, candidate in enumerate(groups)
                         if index not in used and commands(candidate) == key), None)
        if same is None:
            if classify(group) == "custom":
                report_customized(event, group)   # 改过参数的旧条目视为用户内容保留
            merged.append(group)          # 用户自己的条目原样保留
        else:
            used.add(same)
            merged.append(groups[same])   # 本插件的旧条目换成安装器版本
    merged.extend(group for index, group in enumerate(groups) if index not in used)
    hooks[event] = merged

# 旧版本写过、现在不在清单里的事件：清掉没改过的本插件条目，事件空了就删掉这个键
for event in [name for name in hooks if name not in incoming]:
    kept = []
    for group in hooks[event] if isinstance(hooks[event], list) else []:
        kind = classify(group)
        if kind == "custom":
            report_customized(event, group)
        if kind != "same":
            kept.append(group)
    if kept:
        hooks[event] = kept
    else:
        del hooks[event]

for item in customized:
    print("  ⚠ settings.json 里有改过参数的本插件 hook，未替换（会与新条目并存）: " + item, file=sys.stderr)

current["hooks"] = hooks
if json.dumps(current, sort_keys=True, ensure_ascii=False) == original:
    print("same")
    raise SystemExit(0)
pathlib.Path(output).write_text(json.dumps(current, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print("merge" if path.exists() else "create")
PY
            )" || SETTINGS_STATUS="error"
            case "$SETTINGS_STATUS" in
                same)
                    ok "settings.json already has the plugin hooks" ;;
                invalid)
                    warn "已有的 settings.json 不是合法 JSON，未修改：$SETTINGS_TARGET"
                    warn "请手动把 $PLUGIN_ROOT/hooks/hooks.json 里的 hooks 合并进去" ;;
                create|merge)
                    SETTINGS_BACKUP=""
                    if [ "$SETTINGS_STATUS" = "merge" ]; then
                        SETTINGS_BACKUP="$SETTINGS_LINK.bak.$(date +%Y%m%d%H%M%S)"
                        cp -p "$SETTINGS_TARGET" "$SETTINGS_BACKUP" \
                            || { rm -f "$MERGED_SETTINGS"; err "cannot back up $SETTINGS_TARGET"; exit 1; }
                        chmod --reference="$SETTINGS_TARGET" "$MERGED_SETTINGS"
                    else
                        chmod 644 "$MERGED_SETTINGS"
                    fi
                    mv -f "$MERGED_SETTINGS" "$SETTINGS_TARGET"
                    if [ -n "$SETTINGS_BACKUP" ]; then
                        ok "Merged plugin hooks into existing settings.json (other settings kept, backup: $(basename "$SETTINGS_BACKUP"))"
                    else
                        ok "Generated settings.json (hooks activated)"
                    fi ;;
                *)
                    warn "Failed to generate settings.json" ;;
            esac
            rm -f "$MERGED_SETTINGS"
        fi
    fi
fi
echo ""

# --- Step 4: Setup asc-devkit ---
step "[4/5] Setting up asc-devkit..."
ASC_DEVKIT_DIR="$SCRIPT_DIR/asc-devkit"

if [ -d "$ASC_DEVKIT_DIR" ]; then
    cd "$ASC_DEVKIT_DIR"
    git checkout . 2>/dev/null || true
    git pull --quiet 2>/dev/null || warn "git pull failed, using existing version"
    cd "$SCRIPT_DIR"
    ok "asc-devkit updated"
else
    git clone --quiet https://gitcode.com/cann/asc-devkit.git "$ASC_DEVKIT_DIR" 2>/dev/null || warn "git clone failed, skipping asc-devkit"
    [ -d "$ASC_DEVKIT_DIR" ] && ok "asc-devkit cloned"
fi

if [ -d "$ASC_DEVKIT_DIR" ]; then
    python3 "$SKILL_ROOT_OPS/ascendc-docs-search/scripts/clean_markdown.py" --dir "$ASC_DEVKIT_DIR" --no-backup --quiet > /dev/null 2>&1 || warn "markdown cleanup failed"
fi

# asc-devkit 软链：AGENTS.md、Agent 正文和 skill 文档都按工程根的相对路径 asc-devkit/docs/… 引用官方文档。
# 项目级所有工具都链接到工程根；全局安装链接到配置根。
# Codex/DSH 的工程根是 PROJECT_ROOT（AGENTS.md 与 .codex/、.dsh/ 所在目录），不传目标目录时可能是当前目录的仓库根。
if [ -d "$ASC_DEVKIT_DIR" ]; then
    if [ "$LEVEL" = "global" ]; then
        ln -sfn "$(realpath "$ASC_DEVKIT_DIR")" "$CONFIG_ROOT/asc-devkit"
        ok "asc-devkit → $CONFIG_ROOT/"
    else
        if [ "$TOOL" = "codex" ] || [ "$TOOL" = "dsh" ]; then
            DEVKIT_ROOT="$PROJECT_ROOT"
        else
            DEVKIT_ROOT="$TARGET_DIR"
        fi
        DEVKIT_LINK="$DEVKIT_ROOT/asc-devkit"
        if [ -L "$DEVKIT_LINK" ] && [ ! -e "$DEVKIT_LINK" ]; then
            # 断链（如插件克隆被移动后重装）：目标已不存在，可以安全重建
            ln -sfn "$(realpath "$ASC_DEVKIT_DIR")" "$DEVKIT_LINK"
            ok "asc-devkit → $DEVKIT_ROOT/"
        elif [ -L "$DEVKIT_LINK" ] || [ -e "$DEVKIT_LINK" ]; then
            info "asc-devkit 已存在，跳过：$DEVKIT_LINK"
        else
            ln -sfn "$(realpath "$ASC_DEVKIT_DIR")" "$DEVKIT_LINK"
            ok "asc-devkit → $DEVKIT_ROOT/"
        fi
    fi
fi
echo ""

# --- Step 5: Health check ---
step "[5/5] Running health check..."
health_ok=true
health_errors=""

for sub in skills agents hooks; do
  case "$sub" in
    skills) target="$SKILL_DISCOVERY_ROOT" ;;
    agents) target="$AGENT_DISCOVERY_ROOT" ;;
    *)      target="$CANNBOT_DIR/hooks" ;;
  esac
  if [ "$sub" = "hooks" ] && [ "$HOOKS_ENABLED" != true ]; then
    continue
  fi
  if [ -d "$target" ]; then
    count=$(ls -d "$target"/* 2>/dev/null | wc -l)
    [ "$count" -eq 0 ] && { health_errors="${health_errors}\n  ${YELLOW}⚠${NC} $sub/ is empty"; }
  else
    health_errors="${health_errors}\n  ${RED}✗${NC} $sub/ missing"
    health_ok=false
  fi
done

# 依赖 Skill 可达性：缺失或断链即视为安装失败（避免"少装但全绿"）
MISSING_SKILLS=""
for name in $INCLUDED_SKILLS; do
  echo "$name" | grep -qi "triton" && continue
  [ -n "$EXCLUDED_SKILL" ] && [ "$name" = "$EXCLUDED_SKILL" ] && continue
  [ -e "$SKILL_DISCOVERY_ROOT/$name" ] || MISSING_SKILLS="$MISSING_SKILLS $name"
done
if [ -n "$MISSING_SKILLS" ]; then
  health_errors="${health_errors}\n  ${RED}✗${NC} missing or broken skills:$MISSING_SKILLS"
  health_ok=false
fi

if [ ! -d "$ASC_DEVKIT_DIR" ]; then
  health_errors="${health_errors}\n  ${YELLOW}⚠${NC} asc-devkit not available"
fi
if [ "$LEVEL" = "global" ] && [ ! -d "$CONFIG_ROOT/asc-devkit" ]; then
  health_errors="${health_errors}\n  ${YELLOW}⚠${NC} asc-devkit symlink missing in $CONFIG_ROOT"
fi

if [ "$LEVEL" = "project" ] && [ -d "$ASC_DEVKIT_DIR" ] && [ ! -e "$DEVKIT_ROOT/asc-devkit" ]; then
  health_errors="${health_errors}\n  ${YELLOW}⚠${NC} asc-devkit symlink missing in $DEVKIT_ROOT"
fi
if [ "$TOOL" = "opencode" ]; then
  [ -f "$CANNBOT_DIR/plugin/cannbot-gate.ts" ] || health_errors="${health_errors}\n  ${YELLOW}⚠${NC} gate plugin cannbot-gate.ts missing"
fi

# 知识不可用只降级，不改变安装退出码（--strict-knowledge 已在 setup 阶段 exit 2）。
if [ "$KNOWLEDGE_DISABLED" -eq 0 ]; then
  [ "$KNOWLEDGE_STATUS" = "ready" ] || health_errors="${health_errors}\n  ${YELLOW}⚠${NC} fixed knowledge: $KNOWLEDGE_STATUS"
  [ "$KNOWLEDGE_INDEX_STATE" = "ready" ] || health_errors="${health_errors}\n  ${YELLOW}⚠${NC} knowledge index: $KNOWLEDGE_INDEX_STATE"
  [ "$KNOWLEDGE_SKILLS_STATUS" = "ready" ] || health_errors="${health_errors}\n  ${YELLOW}⚠${NC} knowledge skills: $KNOWLEDGE_SKILLS_STATUS"
fi
[ "$STAGING_STATUS" = "ready" ] || health_errors="${health_errors}\n  ${YELLOW}⚠${NC} staging knowledge: $STAGING_STATUS"

if [ "$LEVEL" = "project" ]; then
    if [ "$AGENTS_MD_TOOL" = true ]; then
        if [ "$CONFIG_SKIPPED" != false ]; then
            health_errors="${health_errors}\n  ${YELLOW}⚠${NC} 项目 AGENTS.md 已存在，未覆盖（保留原文件）；编排协议未生效：$TOOL 只读工程根 AGENTS.md，需手动合并"
        elif { [ "$TOOL" = "codex" ] || [ "$TOOL" = "dsh" ]; } && [ ! -f "$PROJECT_ROOT/AGENTS.md" ]; then
            health_errors="${health_errors}\n  ${RED}✗${NC} AGENTS.md missing in project root"; health_ok=false
        elif [ "$TOOL" != "codex" ] && [ "$TOOL" != "dsh" ] && [ ! -f "$INVOCATION_DIR/AGENTS.md" ]; then
            health_errors="${health_errors}\n  ${RED}✗${NC} AGENTS.md missing in current directory"; health_ok=false
        fi
    else
        [ -f "$INVOCATION_DIR/CLAUDE.md" ] || { health_errors="${health_errors}\n  ${RED}✗${NC} CLAUDE.md missing in current directory"; health_ok=false; }
        if [ "$CONFIG_SKIPPED" = true ]; then
            health_errors="${health_errors}\n  ${YELLOW}⚠${NC} 项目 CLAUDE.md 已存在，未覆盖（保留原文件）；编排协议位于 $CONFIG_ROOT/CLAUDE.md"
        elif [ "$CONFIG_SKIPPED" = "blocked" ]; then
            health_errors="${health_errors}\n  ${YELLOW}⚠${NC} 项目 CLAUDE.md 与 $CONFIG_ROOT/CLAUDE.md 都是用户文件，均未覆盖：插件编排协议未加载"
        fi
    fi
else
    if [ "$AGENTS_MD_TOOL" = true ]; then
        [ -f "$CONFIG_ROOT/AGENTS.md" ] || { health_errors="${health_errors}\n  ${RED}✗${NC} AGENTS.md missing"; health_ok=false; }
    else
        [ -f "$CONFIG_ROOT/CLAUDE.md" ] || { health_errors="${health_errors}\n  ${RED}✗${NC} CLAUDE.md missing"; health_ok=false; }
    fi
fi

# Generate brand manifest
MANIFEST="$CONFIG_ROOT/cannbot-manifest.json"

SKILLS_JSON="[]"
if [ -d "$SKILL_DISCOVERY_ROOT" ]; then
  SKILLS_JSON=$(ls -d "$SKILL_DISCOVERY_ROOT"/*/ 2>/dev/null | while read d; do
    d="${d%/}"; echo "${d##*/}"
  done | python3 -c "import sys,json; print(json.dumps([l.strip() for l in sys.stdin if l.strip()]))" 2>/dev/null || echo "[]")
fi

AGENTS_JSON="[]"
if [ -d "$AGENT_DISCOVERY_ROOT" ]; then
  AGENTS_JSON=$(ls -d "$AGENT_DISCOVERY_ROOT"/* 2>/dev/null | while read d; do
    echo "${d##*/}"
  done | python3 -c "import sys,json; print(json.dumps([l.strip() for l in sys.stdin if l.strip()]))" 2>/dev/null || echo "[]")
fi

HOOKS_JSON="[]"
if [ -d "$CANNBOT_DIR/hooks" ]; then
  HOOKS_JSON=$(ls -d "$CANNBOT_DIR/hooks"/* 2>/dev/null | while read d; do
    echo "${d##*/}"
  done | python3 -c "import sys,json; print(json.dumps([l.strip() for l in sys.stdin if l.strip()]))" 2>/dev/null || echo "[]")
fi

KNOWLEDGE_JSON=$(python3 - \
  "$KNOWLEDGE_STATUS" "$KNOWLEDGE_DIR" "$KNOWLEDGE_COMMIT" "$KNOWLEDGE_INDEX" \
  "$KNOWLEDGE_INDEX_STATE" "$STAGING_BUILTIN_DIR" "$STAGING_PROJECT_DIR" \
  "$STAGING_STATUS" "$KNOWLEDGE_PLATFORM" "$KNOWLEDGE_SKILLS_STATUS" <<'PY'
import datetime
import json
import sys

(status, root, commit, index, index_state, builtin, project,
 staging_status, platform, skills_status) = sys.argv[1:]
print(json.dumps({
    "fixed": {
        "root": root or None,
        "commit": commit or None,
        "index": index or None,
        "indexState": index_state,
        "status": status,
    },
    "staging": {
        "builtin": builtin or None,
        "project": project or None,
        "status": staging_status,
    },
    "skills": skills_status,
    "platform": platform or None,
    "checkedAt": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
}, ensure_ascii=False))
PY
) || KNOWLEDGE_JSON='{"status":"unknown"}'

cat > "$MANIFEST" << MANIFEST_EOF
{
  "brand": "CANNBot",
  "version": "$VERSION",
  "team": "$(basename "$SCRIPT_DIR")",
  "level": "$LEVEL",
  "tool": "$TOOL",
  "installed_skills": $SKILLS_JSON,
  "installed_agents": $AGENTS_JSON,
  "installed_hooks": $HOOKS_JSON,
  "knowledge": $KNOWLEDGE_JSON,
  "brand_dir": "$CONFIG_ROOT",
  "install_time": "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
}
MANIFEST_EOF

[ -f "$MANIFEST" ] || { health_errors="${health_errors}\n  ${RED}✗${NC} Manifest generation failed"; health_ok=false; }

if [ "$health_ok" = true ] && [ -z "$health_errors" ]; then
  ok "All checks passed"
else
  echo -e "$health_errors"
  [ "$health_ok" = true ] && warn "Some warnings, see above" || err "Some checks failed, see above"
fi

# --- Summary & Quick Start ---
echo ""
if [ "$health_ok" != true ]; then
  echo -e "  ${RED}${BOLD}✗ CANNBot tilelang2ascendc-ops-generator 安装未通过健康检查，请先处理上面的错误${NC}"
  echo ""
  exit 1
fi
echo -e "  ${GREEN}${BOLD}✓ CANNBot tilelang2ascendc-ops-generator installed successfully!${NC}"
echo ""
echo -e "  ${BOLD}Quick Start:${NC}"
if [ "$TOOL" = "opencode" ]; then
  echo -e "  ${CYAN}1.${NC} 启动 CLI: ${GREEN}opencode${NC}"
  echo -e "  ${CYAN}2.${NC} 输入需求: ${GREEN}${BOLD}生成ascendC算子，npu=0，算子描述文件为 /path/to/op.py，输出到 /path/to/output/${NC}"
elif [ "$TOOL" = "codex" ]; then
  echo -e "  ${CYAN}1.${NC} 在项目根启动: ${GREEN}codex${NC}"
  echo -e "  ${CYAN}2.${NC} 输入需求: ${GREEN}${BOLD}生成ascendC算子，npu=0，算子描述文件为 /path/to/op.py，输出到 /path/to/output/${NC}"
  echo -e "  ${DIM}自定义 Agent: $AGENT_DISCOVERY_ROOT/tilelang2ascendc-kernel-generator.toml${NC}"
elif [ "$TOOL" = "dsh" ]; then
  echo -e "  ${CYAN}1.${NC} 启动: ${GREEN}dsh${NC}"
  echo -e "  ${CYAN}2.${NC} 输入需求: ${GREEN}${BOLD}生成ascendC算子，npu=0，算子描述文件为 /path/to/op.py，输出到 /path/to/output/${NC}"
  echo -e "  ${DIM}子 Agent 为 prompt 驱动；角色定义参考: $AGENT_DISCOVERY_ROOT/tilelang2ascendc-kernel-generator.md${NC}"
  echo -e "  ${DIM}派发协议适配器（可选）: bash $PLUGIN_ROOT/dsh/install.sh${NC}"
elif [ "$TOOL" = "trae" ]; then
  echo -e "  ${CYAN}1.${NC} 通过 CLI/IDE 启动${NC}"
  echo -e "  ${CYAN}2.${NC} 输入需求: ${GREEN}${BOLD}生成ascendC算子，npu=0，算子描述文件为 /path/to/op.py，输出到 /path/to/output/${NC}"
elif [ "$TOOL" = "cursor" ]; then
  echo -e "  ${CYAN}1.${NC} 启动 Cursor IDE"
  echo -e "  ${CYAN}2.${NC} 输入需求: ${GREEN}${BOLD}生成ascendC算子，npu=0，算子描述文件为 /path/to/op.py，输出到 /path/to/output/${NC}"
elif [ "$TOOL" = "copilot" ]; then
  echo -e "  ${CYAN}1.${NC} 通过 GitHub Copilot CLI / IDE 启动${NC}"
  echo -e "  ${CYAN}2.${NC} 输入需求: ${GREEN}${BOLD}生成ascendC算子，npu=0，算子描述文件为 /path/to/op.py，输出到 /path/to/output/${NC}"
elif [ "$TOOL" = "codearts" ]; then
  echo -e "  ${CYAN}1.${NC} 通过 CodeArts CLI / IDE 启动${NC}"
  echo -e "  ${CYAN}2.${NC} 输入需求: ${GREEN}${BOLD}生成ascendC算子，npu=0，算子描述文件为 /path/to/op.py，输出到 /path/to/output/${NC}"
else
  echo -e "  ${CYAN}1.${NC} 启动 CLI: ${GREEN}claude${NC}"
  echo -e "  ${CYAN}2.${NC} 输入需求: ${GREEN}${BOLD}生成ascendC算子，npu=0，算子描述文件为 /path/to/op.py，输出到 /path/to/output/${NC}"
fi
echo ""
exit 0
