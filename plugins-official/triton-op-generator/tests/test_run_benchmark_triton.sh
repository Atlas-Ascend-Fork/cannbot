#!/usr/bin/env bash
# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------
# test_run_benchmark_triton.sh — UT for utils/run_benchmark_triton.sh
#
# Runs without external test framework. The script under test is copied into a
# temp dir (so its colocated gen_batch_excel.py lookup is isolated), and fake
# `claude` / `gen_batch_excel.py` bins stand in for the real tools.
#
# Usage:  bash tests/test_run_benchmark_triton.sh
# Exit:   0 if all pass, 1 if any fail
# -----------------------------------------------------------------------------------------------------------

set -u

TESTS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_ROOT="$(cd "$TESTS_DIR/.." && pwd)"
SUT_SRC="$PLUGIN_ROOT/utils/run_benchmark_triton.sh"

PASS=0
FAIL=0
FAILED_CASES=()
CASE_SEQ=0
CURRENT_CASE=""
CASE_DIR=""
CASE_FAILS=()

WORK="$(mktemp -d "${TMPDIR:-/tmp}/run_bench_ut.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT

# ---------------------------------------------------------------------------
# fixtures: fake claude + fake gen_batch_excel.py
# ---------------------------------------------------------------------------

FAKE_BIN="$WORK/bin"
mkdir -p "$FAKE_BIN"

cat > "$FAKE_BIN/claude" <<'FAKE_CLAUDE'
#!/usr/bin/env bash
set -u

PROMPT=""
SID=""
while [ $# -gt 0 ]; do
    case "$1" in
        -p)            PROMPT="${2:-}"; shift 2 ;;
        --session-id)  SID="${2:-}"; shift 2 ;;
        *)             shift ;;
    esac
done
[ -n "$SID" ] || SID="fake_$$_$(date +%s%N)"

LOG_DIR="${FAKE_CLAUDE_LOG_DIR:-.}"
FILE="$(printf '%s' "$PROMPT" | grep -oE '[0-9]+_[A-Za-z0-9_]+\.py' | head -1)"
NPU="$(printf '%s' "$PROMPT" | grep -o '使用NPU=[0-9][0-9]*' | head -1 | cut -d= -f2)"

printf 'SID=%s\nNPU=%s\nFILE=%s\n' "$SID" "$NPU" "$FILE" > "$LOG_DIR/$SID.meta"
printf '%s' "$PROMPT" > "$LOG_DIR/$SID.prompt"

if [ -n "${FAKE_CLAUDE_ORDER_FILE:-}" ]; then
    printf '%s\n' "${FILE:-unknown}" >> "$FAKE_CLAUDE_ORDER_FILE"
fi

if [ -n "${FAKE_CLAUDE_SESSION_DIR:-}" ]; then
    printf '{"fake":true}\n' > "$FAKE_CLAUDE_SESSION_DIR/$SID.jsonl"
    printf 'FILE=%s NPU=%s\n' "$FILE" "$NPU" >> "$FAKE_CLAUDE_SESSION_DIR/$SID.jsonl"
    mkdir -p "$FAKE_CLAUDE_SESSION_DIR/$SID"
    printf 'FILE=%s\n' "$FILE" > "$FAKE_CLAUDE_SESSION_DIR/$SID/child.txt"
fi

if [ -n "${FAKE_CLAUDE_DELAY:-}" ]; then
    python3 -c 'import time; time.sleep(float("'"$FAKE_CLAUDE_DELAY"'"))'
fi

echo "FAKE-CLAUDE-OUTPUT SID=$SID FILE=${FILE:-unknown}"

if [ -n "${FAKE_CLAUDE_FAIL_MATCH:-}" ] && [[ "${FILE:-}" == *"$FAKE_CLAUDE_FAIL_MATCH"* ]]; then
    exit 1
fi
exit 0
FAKE_CLAUDE
chmod +x "$FAKE_BIN/claude"

cat > "$WORK/fake_gen_batch_excel.py" <<'FAKE_GEN'
#!/usr/bin/env python3
import os
import sys

with open(os.environ["FAKE_GEN_ARGV_FILE"], "w", encoding="utf-8") as f:
    for arg in sys.argv[1:]:
        f.write(arg + "\n")
sys.exit(int(os.environ.get("FAKE_GEN_EXIT", "0")))
FAKE_GEN

# Two copies of the SUT: one without gen_batch_excel.py, one with a fake one.
SUT_STD_DIR="$WORK/sut_std"
mkdir -p "$SUT_STD_DIR"
cp "$SUT_SRC" "$SUT_STD_DIR/run_benchmark_triton.sh"
SUT_STD="$SUT_STD_DIR/run_benchmark_triton.sh"

SUT_EXCEL_DIR="$WORK/sut_excel"
mkdir -p "$SUT_EXCEL_DIR"
cp "$SUT_SRC" "$SUT_EXCEL_DIR/run_benchmark_triton.sh"
cp "$WORK/fake_gen_batch_excel.py" "$SUT_EXCEL_DIR/gen_batch_excel.py"
SUT_EXCEL="$SUT_EXCEL_DIR/run_benchmark_triton.sh"

SUT="$SUT_STD"

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

begin_case() {
    CURRENT_CASE="$1"
    CASE_SEQ=$((CASE_SEQ + 1))
    CASE_DIR="$WORK/case_${CASE_SEQ}"
    mkdir -p "$CASE_DIR"
    BENCH="$CASE_DIR/bench"
    mkdir -p "$BENCH/level1"
    OUT="$CASE_DIR/out"
    PROJ="$CASE_DIR/project"
    mkdir -p "$PROJ"
    FAKE_LOG_DIR="$CASE_DIR/claude"
    mkdir -p "$FAKE_LOG_DIR"
    export FAKE_CLAUDE_LOG_DIR="$FAKE_LOG_DIR"
    export FAKE_CLAUDE_SESSION_DIR=""
    export FAKE_CLAUDE_FAIL_MATCH=""
    export FAKE_CLAUDE_ORDER_FILE=""
    export FAKE_CLAUDE_DELAY=""
    export FAKE_GEN_ARGV_FILE="$CASE_DIR/gen_argv.txt"
    export FAKE_GEN_EXIT="0"
    CASE_FAILS=()
    SUT="$SUT_STD"
    SUT_EXIT=0
    SUT_STDOUT=""
    SUT_STDERR=""
    SUT_ALL=""
}

end_case() {
    if [ "${#CASE_FAILS[@]}" -eq 0 ]; then
        PASS=$((PASS + 1))
        echo "  PASS  $CURRENT_CASE"
    else
        FAIL=$((FAIL + 1))
        FAILED_CASES+=("$CURRENT_CASE")
        echo "  FAIL  $CURRENT_CASE"
        local msg
        for msg in "${CASE_FAILS[@]}"; do
            echo "        - $msg"
        done
        echo "        exit=$SUT_EXIT"
        echo "        stdout=${SUT_STDOUT:0:600}"
        echo "        stderr=${SUT_STDERR:0:600}"
    fi
}

# Run the SUT from the case dir with the fake bin first on PATH.
run_sut() {
    local err="$CASE_DIR/stderr.txt"
    SUT_STDOUT="$(cd "$CASE_DIR" && PATH="$FAKE_BIN:$PATH" bash "$SUT" "$@" 2>"$err")"
    SUT_EXIT=$?
    SUT_STDERR="$(cat "$err" 2>/dev/null || true)"
    SUT_ALL="$SUT_STDOUT"$'\n'"$SUT_STDERR"
}

# Common invocation for happy-path cases.
run_bench() {
    run_sut --benchmark-dir "$BENCH" --level 1 --output "$OUT" --claude-project-dir "$PROJ" "$@"
}

# $1 = {id}_{Name}; $2 = yes|no (whether to create the matching .json)
add_op() {
    local name="$1" with_json="${2:-no}"
    printf 'print("x")\n' > "$BENCH/level1/$name.py"
    if [ "$with_json" = "yes" ]; then
        printf '{}\n' > "$BENCH/level1/$name.json"
    fi
    return 0
}

assert_eq() {
    local desc="$1" expected="$2" actual="$3"
    if [ "$expected" = "$actual" ]; then
        return 0
    fi
    CASE_FAILS+=("$desc: expected [$expected], got [$actual]")
}

assert_contains() {
    local desc="$1" needle="$2" haystack="$3"
    case "$haystack" in
        *"$needle"*) return 0 ;;
    esac
    CASE_FAILS+=("$desc: missing [$needle]")
}

assert_not_contains() {
    local desc="$1" needle="$2" haystack="$3"
    case "$haystack" in
        *"$needle"*) CASE_FAILS+=("$desc: unexpectedly found [$needle]") ;;
    esac
}

assert_file_contains() {
    local desc="$1" needle="$2" file="$3"
    if [ ! -f "$file" ]; then
        CASE_FAILS+=("$desc: file missing: $file")
        return 0
    fi
    if ! grep -qF -- "$needle" "$file"; then
        CASE_FAILS+=("$desc: [$needle] not in $file")
    fi
}

assert_file_matches() {
    local desc="$1" pattern="$2" file="$3"
    if [ ! -f "$file" ]; then
        CASE_FAILS+=("$desc: file missing: $file")
        return 0
    fi
    if ! grep -qE -- "$pattern" "$file"; then
        CASE_FAILS+=("$desc: pattern [$pattern] not in $file")
    fi
}

assert_file_missing() {
    local desc="$1" file="$2"
    if [ -e "$file" ]; then
        CASE_FAILS+=("$desc: unexpected file: $file")
    fi
}

# First .meta describing the given operator file, e.g. 1_Add.py.
meta_for_file() {
    local f
    for f in "$FAKE_LOG_DIR"/*.meta; do
        [ -e "$f" ] || continue
        if [ "$(sed -n 's/^FILE=//p' "$f")" = "$1" ]; then
            printf '%s\n' "$f"
            return 0
        fi
    done
    return 1
}

field_for_file() {
    local field="$1" file="$2" meta
    meta="$(meta_for_file "$file")" || return 1
    sed -n "s/^${field}=//p" "$meta"
}

prompt_for_file() {
    local meta
    meta="$(meta_for_file "$1")" || return 1
    cat "${meta%.meta}.prompt"
}

meta_count() {
    find "$FAKE_LOG_DIR" -maxdepth 1 -name '*.meta' -type f | wc -l | tr -d ' '
}

echo "=== test_run_benchmark_triton.sh ==="
echo "  sut:  $SUT_SRC"
echo ""

# ---------------------------------------------------------------------------
# argument parsing / validation
# ---------------------------------------------------------------------------

t_help() {
    begin_case "--help 输出用法并退出 0"
    run_sut --help
    assert_eq "exit code" 0 "$SUT_EXIT"
    assert_contains "usage banner" "用法: bash utils/run_benchmark_triton.sh" "$SUT_STDOUT"
    assert_contains "mentions --benchmark-dir" "--benchmark-dir" "$SUT_STDOUT"
    assert_contains "mentions --npu-list" "--npu-list" "$SUT_STDOUT"
    assert_contains "mentions --target-speedup" "--target-speedup" "$SUT_STDOUT"
    end_case
}

t_unknown_arg() {
    begin_case "未知参数退出 1"
    run_sut --bogus
    assert_eq "exit code" 1 "$SUT_EXIT"
    assert_contains "unknown arg message" "未知参数: --bogus" "$SUT_STDOUT"
    end_case
}

t_missing_benchmark_dir() {
    begin_case "缺少 --benchmark-dir 时报错"
    run_sut --level 1 --range 1-1 --output "$OUT"
    assert_eq "exit code" 1 "$SUT_EXIT"
    assert_contains "message" "错误: 必须指定 --benchmark-dir" "$SUT_STDOUT"
    end_case
}

t_missing_level() {
    begin_case "缺少 --level 时报错"
    run_sut --benchmark-dir "$BENCH" --range 1-1 --output "$OUT"
    assert_eq "exit code" 1 "$SUT_EXIT"
    assert_contains "message" "错误: 必须指定 --level" "$SUT_STDOUT"
    end_case
}

t_missing_range_and_ids() {
    begin_case "缺少 --range/--ids 时报错"
    run_sut --benchmark-dir "$BENCH" --level 1 --output "$OUT"
    assert_eq "exit code" 1 "$SUT_EXIT"
    assert_contains "message" "错误: 必须指定 --range 或 --ids" "$SUT_STDOUT"
    end_case
}

t_missing_output() {
    begin_case "缺少 --output 时报错"
    run_sut --benchmark-dir "$BENCH" --level 1 --range 1-1
    assert_eq "exit code" 1 "$SUT_EXIT"
    assert_contains "message" "错误: 必须指定 --output" "$SUT_STDOUT"
    end_case
}

t_level_dir_missing() {
    begin_case "level 目录不存在时报错"
    run_sut --benchmark-dir "$BENCH" --level 5 --range 1-1 --output "$OUT"
    assert_eq "exit code" 1 "$SUT_EXIT"
    assert_contains "message" "错误: 目录不存在: $BENCH/level5" "$SUT_STDOUT"
    end_case
}

t_partial_ids_continue() {
    begin_case "部分编号缺失时告警并继续"
    add_op 1_Add yes
    add_op 2_B yes
    run_bench --range 1-3
    assert_eq "exit code" 0 "$SUT_EXIT"
    assert_contains "warn missing 3" "警告: 未找到算子 3 的文件，跳过" "$SUT_STDOUT"
    assert_file_contains "total is matched count" "- 总数: 2" "$OUT/batch_report.md"
    assert_file_contains "op1 row" "| 1 | 1_Add.py | ✅ 成功 |" "$OUT/batch_report.md"
    assert_file_contains "op2 row" "| 2 | 2_B.py | ✅ 成功 |" "$OUT/batch_report.md"
    end_case
}

t_range_takes_precedence_over_ids() {
    begin_case "--range 与 --ids 同时给出时以 --range 为准"
    add_op 1_A yes
    add_op 2_B yes
    add_op 3_C yes
    export FAKE_CLAUDE_ORDER_FILE="$CASE_DIR/order.txt"
    run_bench --range 1-1 --ids 2
    assert_eq "exit code" 0 "$SUT_EXIT"
    assert_eq "executed ops" "1_A.py" "$(cat "$CASE_DIR/order.txt")"
    assert_file_contains "op1 row" "| 1 | 1_A.py |" "$OUT/batch_report.md"
    if grep -qF "2_B.py" "$OUT/batch_report.md"; then
        CASE_FAILS+=("--ids operator should not run when --range is set")
    fi
    end_case
}

t_ids_list() {
    begin_case "--ids 逗号列表只跑指定编号"
    add_op 1_A yes
    add_op 2_B yes
    add_op 3_C yes
    export FAKE_CLAUDE_ORDER_FILE="$CASE_DIR/order.txt"
    run_bench --ids "1,3"
    assert_eq "exit code" 0 "$SUT_EXIT"
    assert_eq "executed ops" "$(printf '1_A.py\n3_C.py')" "$(cat "$CASE_DIR/order.txt")"
    if grep -qF "2_B.py" "$OUT/batch_report.md"; then
        CASE_FAILS+=("operator 2 should not run")
    fi
    end_case
}

t_single_mode_numeric_sort() {
    begin_case "单卡模式按编号数值排序执行"
    add_op 10_Ten yes
    add_op 1_A yes
    add_op 2_B yes
    export FAKE_CLAUDE_ORDER_FILE="$CASE_DIR/order.txt"
    run_bench --ids "10,1,2"
    assert_eq "exit code" 0 "$SUT_EXIT"
    assert_eq "execution order" "$(printf '1_A.py\n2_B.py\n10_Ten.py')" "$(cat "$CASE_DIR/order.txt")"
    end_case
}

# ---------------------------------------------------------------------------
# single NPU mode
# ---------------------------------------------------------------------------

t_nested_output_dir() {
    begin_case "多级输出目录自动创建"
    add_op 1_Add yes
    OUT="$CASE_DIR/deep/nested/out"
    run_bench --range 1-1
    assert_eq "exit code" 0 "$SUT_EXIT"
    assert_eq "output dir created" "yes" "$([ -d "$OUT" ] && echo yes || echo no)"
    assert_eq "lock created" "yes" "$([ -f "$OUT/.lock" ] && echo yes || echo no)"
    assert_eq "report created" "yes" "$([ -f "$OUT/batch_report.md" ] && echo yes || echo no)"
    end_case
}

t_prompt_with_json() {
    begin_case "有同名 json 时 prompt 引用两个文件"
    add_op 1_Add yes
    run_bench --range 1-1
    assert_eq "exit code" 0 "$SUT_EXIT"
    local prompt
    prompt="$(prompt_for_file 1_Add.py)"
    assert_contains "references py and json" "参考$BENCH/level1/1_Add.py和$BENCH/level1/1_Add.json" "$prompt"
    assert_contains "npu in prompt" "使用NPU=0" "$prompt"
    assert_contains "arch in prompt" "目标设备架构为ascend910b2" "$prompt"
    assert_contains "target dir in prompt" "输出至$OUT/1_Add/目录下" "$prompt"
    assert_contains "no plan mode" "禁止使用plan模式" "$prompt"
    assert_contains "phase 4 criterion" "opt_iterations>=1" "$prompt"
    end_case
}

t_prompt_without_json() {
    begin_case "无同名 json 时 prompt 只引用 py"
    add_op 1_Solo no
    run_bench --range 1-1
    assert_eq "exit code" 0 "$SUT_EXIT"
    local prompt
    prompt="$(prompt_for_file 1_Solo.py)"
    assert_contains "references py only" "参考$BENCH/level1/1_Solo.py。" "$prompt"
    assert_not_contains "no json reference" "1_Solo.json" "$prompt"
    end_case
}

t_failure_counting() {
    begin_case "单卡失败：报告行与成功/失败统计"
    add_op 1_Add yes
    add_op 2_FailOp yes
    export FAKE_CLAUDE_FAIL_MATCH="2_FailOp"
    run_bench --range 1-2
    assert_eq "exit code" 0 "$SUT_EXIT"
    local report="$OUT/batch_report.md"
    assert_file_contains "success row" "| 1 | 1_Add.py | ✅ 成功 |" "$report"
    assert_file_contains "fail row" "| 2 | 2_FailOp.py | ❌ 失败 |" "$report"
    assert_file_contains "total" "- 总数: 2" "$report"
    assert_file_contains "success count" "- 成功: 1" "$report"
    assert_file_contains "fail count" "- 失败: 1" "$report"
    assert_contains "final summary" "批量执行完成: 成功 1/2, 失败 1/2" "$SUT_STDOUT"
    end_case
}

t_custom_arch_and_npu() {
    begin_case "--arch / --npu 透传到报告与 prompt"
    add_op 1_Add yes
    run_bench --range 1-1 --arch ascend910b4 --npu 3
    assert_eq "exit code" 0 "$SUT_EXIT"
    assert_contains "banner npu 3" "单 NPU 串行模式: NPU 3" "$SUT_STDOUT"
    assert_file_contains "arch in report" "- arch: ascend910b4" "$OUT/batch_report.md"
    assert_file_contains "npu in report" "- npu: 3" "$OUT/batch_report.md"
    local prompt
    prompt="$(prompt_for_file 1_Add.py)"
    assert_contains "arch in prompt" "ascend910b4" "$prompt"
    assert_contains "npu 3 in prompt" "使用NPU=3" "$prompt"
    end_case
}

t_session_files_moved() {
    begin_case "按 session-id 搬运 jsonl 与 session 目录"
    add_op 1_Add yes
    export FAKE_CLAUDE_SESSION_DIR="$PROJ"
    run_bench --range 1-1
    assert_eq "exit code" 0 "$SUT_EXIT"
    local sid
    sid="$(field_for_file SID 1_Add.py)"
    assert_eq "session jsonl moved" "yes" \
        "$([ -f "$OUT/1_Add/session.jsonl" ] && echo yes || echo no)"
    assert_eq "session dir moved" "yes" \
        "$([ -f "$OUT/1_Add/session_dir/child.txt" ] && echo yes || echo no)"
    assert_file_contains "moved content" '{"fake":true}' "$OUT/1_Add/session.jsonl"
    assert_eq "source jsonl removed" "yes" \
        "$([ ! -e "$PROJ/$sid.jsonl" ] && echo yes || echo no)"
    assert_eq "source dir removed" "yes" \
        "$([ ! -d "$PROJ/$sid" ] && echo yes || echo no)"
    end_case
}

t_missing_session_warns() {
    begin_case "找不到 session jsonl 时告警但不失败"
    add_op 1_Add yes
    run_bench --range 1-1
    assert_eq "exit code" 0 "$SUT_EXIT"
    assert_contains "warning" "未找到 session jsonl: $PROJ/" "$SUT_STDOUT"
    end_case
}

t_explicit_project_dir_message() {
    begin_case "传入 --claude-project-dir 时使用传入值"
    add_op 1_Add yes
    run_bench --range 1-1
    assert_eq "exit code" 0 "$SUT_EXIT"
    assert_contains "explicit message" "使用传入的 CLAUDE_PROJECT_DIR: $PROJ" "$SUT_STDOUT"
    assert_not_contains "no derivation" "自动推导 CLAUDE_PROJECT_DIR" "$SUT_STDOUT"
    end_case
}

t_auto_project_dir_message() {
    begin_case "未传 --claude-project-dir 时自动推导"
    add_op 1_Add yes
    run_sut --benchmark-dir "$BENCH" --level 1 --range 1-1 --output "$OUT"
    assert_eq "exit code" 0 "$SUT_EXIT"
    local expected
    expected="$(cd "$CASE_DIR" && pwd | sed 's|/|-|g; s|_|-|g')"
    assert_contains "derived message" \
        "自动推导 CLAUDE_PROJECT_DIR: /root/.claude/projects/$expected" "$SUT_STDOUT"
    end_case
}

# ---------------------------------------------------------------------------
# multi NPU parallel mode
# ---------------------------------------------------------------------------

t_parallel_idle_npu_skipped() {
    begin_case "无任务的 NPU 不启动 worker"
    add_op 1_A yes
    run_bench --npu-list "0,1" --range 1-1
    assert_eq "exit code" 0 "$SUT_EXIT"
    assert_eq "invocation count" "1" "$(meta_count)"
    assert_eq "op1 npu" "0" "$(field_for_file NPU 1_A.py)"
    assert_eq "npu0 log exists" "yes" "$([ -f "$OUT/npu_0.log" ] && echo yes || echo no)"
    assert_file_missing "npu1 log skipped" "$OUT/npu_1.log"
    assert_file_contains "summary success" "- 成功: 1" "$OUT/batch_report.md"
    end_case
}

t_parallel_failure_mix() {
    begin_case "多卡模式下成功/失败分别统计"
    add_op 1_Add yes
    add_op 2_FailOp yes
    export FAKE_CLAUDE_FAIL_MATCH="2_FailOp"
    run_bench --npu-list "0,1" --range 1-2
    assert_eq "exit code" 0 "$SUT_EXIT"
    local report="$OUT/batch_report.md"
    assert_file_contains "success row" "| 1 | 1_Add.py | ✅ 成功 |" "$report"
    assert_file_contains "fail row" "| 2 | 2_FailOp.py | ❌ 失败 |" "$report"
    assert_file_contains "success count" "- 成功: 1" "$report"
    assert_file_contains "fail count" "- 失败: 1" "$report"
    assert_contains "final summary" "批量执行完成: 成功 1/2, 失败 1/2" "$SUT_STDOUT"
    end_case
}

t_parallel_single_npu_list() {
    begin_case "--npu-list 单元素仍走多卡分支"
    add_op 1_A yes
    run_bench --npu-list "0" --range 1-1
    assert_eq "exit code" 0 "$SUT_EXIT"
    assert_contains "parallel banner" "多 NPU 并行模式: 1 个 NPU，1 个算子" "$SUT_STDOUT"
    assert_file_contains "npu-list meta" "- npu-list: 0" "$OUT/batch_report.md"
    assert_eq "npu0 log exists" "yes" "$([ -f "$OUT/npu_0.log" ] && echo yes || echo no)"
    end_case
}

t_empty_npu_list_falls_back_to_single() {
    begin_case "--npu-list 为空串时回落单卡模式"
    add_op 1_A yes
    run_bench --npu-list "" --range 1-1
    assert_eq "exit code" 0 "$SUT_EXIT"
    assert_contains "single banner" "单 NPU 串行模式: NPU 0" "$SUT_STDOUT"
    assert_file_contains "npu meta" "- npu: 0" "$OUT/batch_report.md"
    end_case
}

t_parallel_delayed_results_complete() {
    begin_case "多卡并发完成时报告行完整且不重复"
    add_op 1_A yes
    add_op 2_B yes
    add_op 3_C yes
    add_op 4_D yes
    export FAKE_CLAUDE_DELAY="0.1"
    run_bench --npu-list "0,1" --range 1-4
    assert_eq "exit code" 0 "$SUT_EXIT"
    assert_eq "all claude calls" "4" "$(meta_count)"
    local report="$OUT/batch_report.md" file
    assert_file_contains "success count" "- 成功: 4" "$report"
    assert_file_contains "failure count" "- 失败: 0" "$report"
    for file in 1_A.py 2_B.py 3_C.py 4_D.py; do
        assert_eq "$file appears once" "1" "$(grep -cF "| $file |" "$report")"
    done
    end_case
}

t_parallel_session_ownership() {
    begin_case "多卡并发时 session 归属对应算子"
    add_op 1_A yes
    add_op 2_B yes
    export FAKE_CLAUDE_SESSION_DIR="$PROJ"
    export FAKE_CLAUDE_DELAY="0.1"
    run_bench --npu-list "0,1" --range 1-2
    assert_eq "exit code" 0 "$SUT_EXIT"
    assert_file_contains "op1 jsonl owner" "FILE=1_A.py NPU=" "$OUT/1_A/session.jsonl"
    assert_file_contains "op2 jsonl owner" "FILE=2_B.py NPU=" "$OUT/2_B/session.jsonl"
    assert_file_contains "op1 session dir owner" "FILE=1_A.py" "$OUT/1_A/session_dir/child.txt"
    assert_file_contains "op2 session dir owner" "FILE=2_B.py" "$OUT/2_B/session_dir/child.txt"
    end_case
}

# ---------------------------------------------------------------------------
# gen_batch_excel integration
# ---------------------------------------------------------------------------

t_excel_script_missing() {
    begin_case "缺少 gen_batch_excel.py 时告警但不影响结果"
    add_op 1_Add yes
    run_bench --range 1-1
    assert_eq "exit code" 0 "$SUT_EXIT"
    assert_contains "warn" "[WARN] 未找到 gen_batch_excel.py: $SUT_STD_DIR/gen_batch_excel.py" "$SUT_STDERR"
    end_case
}

t_excel_args_and_success() {
    begin_case "调用 gen_batch_excel.py 并透传参数"
    SUT="$SUT_EXCEL"
    add_op 1_Add yes
    run_bench --range 1-1 --arch ascend910b4 --target-speedup 3.5
    assert_eq "exit code" 0 "$SUT_EXIT"
    assert_contains "excel banner" "生成 Excel 结果表..." "$SUT_STDOUT"
    assert_contains "excel output" "Excel 结果表: $OUT/batch_report*.xlsx" "$SUT_STDOUT"
    printf '%s\n' \
        "--output-dir" "$OUT" \
        "--benchmark-dir" "$BENCH" \
        "--level" "1" \
        "--arch" "ascend910b4" \
        "--target-speedup" "3.5" > "$CASE_DIR/expected_args.txt"
    assert_eq "excel argv" \
        "$(cat "$CASE_DIR/expected_args.txt")" "$(cat "$FAKE_GEN_ARGV_FILE")"
    end_case
}

t_excel_defaults() {
    begin_case "gen_batch_excel.py 默认 arch/target-speedup"
    SUT="$SUT_EXCEL"
    add_op 1_Add yes
    run_bench --range 1-1
    assert_eq "exit code" 0 "$SUT_EXIT"
    local args
    args="$(cat "$FAKE_GEN_ARGV_FILE")"
    assert_contains "default arch" "ascend910b2" "$args"
    assert_contains "default target" "2.0" "$args"
    end_case
}

t_excel_failure_is_non_fatal() {
    begin_case "Excel 生成失败不影响批跑退出码"
    SUT="$SUT_EXCEL"
    export FAKE_GEN_EXIT=1
    add_op 1_Add yes
    run_bench --range 1-1
    assert_eq "exit code" 0 "$SUT_EXIT"
    assert_contains "warn" "[WARN] Excel 结果表生成失败（不影响批跑结果）" "$SUT_STDERR"
    assert_eq "report still written" "yes" \
        "$([ -f "$OUT/batch_report.md" ] && echo yes || echo no)"
    end_case
}

# ---------------------------------------------------------------------------
# run all
# ---------------------------------------------------------------------------

t_help
t_unknown_arg
t_missing_benchmark_dir
t_missing_level
t_missing_range_and_ids
t_missing_output
t_level_dir_missing
t_partial_ids_continue
t_range_takes_precedence_over_ids
t_ids_list
t_single_mode_numeric_sort
t_nested_output_dir
t_prompt_with_json
t_prompt_without_json
t_failure_counting
t_custom_arch_and_npu
t_session_files_moved
t_missing_session_warns
t_explicit_project_dir_message
t_auto_project_dir_message
t_parallel_idle_npu_skipped
t_parallel_failure_mix
t_parallel_single_npu_list
t_empty_npu_list_falls_back_to_single
t_parallel_delayed_results_complete
t_parallel_session_ownership
t_excel_script_missing
t_excel_args_and_success
t_excel_defaults
t_excel_failure_is_non_fatal

echo ""
echo "=== summary ==="
echo "  PASS: $PASS"
echo "  FAIL: $FAIL"

if [ "$FAIL" -gt 0 ]; then
    echo ""
    echo "  Failed cases:"
    for c in "${FAILED_CASES[@]}"; do
        echo "    - $c"
    done
    exit 1
fi

echo "  All tests passed."
exit 0
