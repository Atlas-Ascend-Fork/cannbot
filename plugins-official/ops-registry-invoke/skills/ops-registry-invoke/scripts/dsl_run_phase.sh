#!/usr/bin/env bash
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

set -euo pipefail
TTK="$WORK_DIR/ops-test-kit"
GOLDEN="$WORK_DIR/op/tests/ttk/golden.py"
LIB="$VENDOR/op_api/lib/libcust_opapi.so"
KERNEL="$VENDOR/op_impl/ai_core/tbe/kernel"
PHASE=${1:?expected a TTK phase}
folder=op/tests/e2e
tests="$WORK_DIR/op/tests/ttk"
case "$PHASE" in
  smoke) CASES="$WORK_DIR/$folder/smoke.csv" ;;
  l0|determinism) CASES="$tests/cases.csv" ;;
  l1) CASES="$tests/blackbox_l1.csv" ;;
  l2) CASES="$tests/blackbox_l2_neg.csv" ;;
  positive|negative|docs-determinism)
    folder=docs-consistency/results
    suite=$PHASE
    if [[ $PHASE == docs-determinism ]]; then suite=positive; fi
    CASES="$WORK_DIR/docs-consistency/cases/$suite.csv" ;;
  *) exit 2 ;;
esac
mkdir -p "$WORK_DIR/$folder"
# Keep earlier attempts for diagnosis, but never accept a stale pass after a failed retry.
rm -f -- "$WORK_DIR/$folder/$PHASE.path"
OUT=$(mktemp -d "$WORK_DIR/$folder/$PHASE-XXXXXXXX")
echo "TTK $PHASE evidence: $OUT"
cp "$CASES" "$OUT/input.csv"
files=("$CASES" "$GOLDEN" "$LIB" "$RUN_FILE" "$WORK_DIR/spec/spec.yaml"
       "$WORK_DIR/op/tests/ttk/"{preflight.json,aot-proof.RECORD.md,settings.json})
gate=()
repeat=(--run=1)
expected=0
negative=0
trace=0
case "$PHASE" in
  smoke) export ASCEND_GLOBAL_LOG_LEVEL=1 ASCEND_SLOG_PRINT_TO_STDOUT=1 ;;
  l0|l1|positive) ;;
  l2|negative)
    gate=(--negative)
    negative=1
    if [[ -f "$COMMON/run_negative.py" ]]; then
      trace=1
    else
      expected=1
    fi
    files+=("${CASES%.csv}.rejections.csv")
    cp "${CASES%.csv}.rejections.csv" "$OUT/input.rejections.csv" ;;
  determinism|docs-determinism) repeat=(--dl=1 --run=10) ;;
  *) exit 2 ;;
esac
if [[ "$PHASE" == positive || "$PHASE" == docs-determinism ]]; then
  files+=("$WORK_DIR/docs-consistency/settings.json")
fi
cd "$TTK"
export ASCEND_CUSTOM_OPP_PATH="$VENDOR"
export LD_LIBRARY_PATH="$VENDOR/op_api/lib:${LD_LIBRARY_PATH:-}"
export PYTHONPATH="$TTK:$(dirname "$GOLDEN"):${PYTHONPATH:-}"
mapfile -d '' kernels < <(find -L "$KERNEL" -type f -print0 | sort -z)
sha256sum -- "${files[@]}" "${kernels[@]}" > "$OUT/inputs.sha256"
count=$("$PY" -c 'import csv,sys; print(sum(1 for _ in csv.DictReader(open(sys.argv[1], newline="", encoding="utf-8-sig"))))' "$OUT/input.csv")
gate+=(--expect-total "$count")
runtime=$("$PY" -c '
import json, sys
with open(sys.argv[1]) as f:
    cfg = json.load(f)["execution"]
if cfg["python"] != sys.executable or cfg["device"] != sys.argv[2]:
    sys.exit("interpreter or device differs from preflight")
print(cfg["seed"], cfg["distribution"])
' "$tests/preflight.json" "$DEVICE")
read -r seed distribution <<< "$runtime"
base=(-i "$OUT/input.csv" --pc=1 --task-prof=false --warmup=false
      --device-whitelist "$DEVICE" --seed "$seed" --input-dist "$distribution"
      "${repeat[@]}" --plugin "$GOLDEN")
run_ttk() {
  local dir=$1
  shift
  local cmd
  if ((trace)); then
    cmd=("$PY" "$COMMON/run_negative.py" --expect-total "$count" "$dir/result.csv" "${base[@]}" "$@")
  else
    cmd=("$PY" -m ttk aclnn "${base[@]}" "$@" -o "$dir/result.csv")
  fi
  printf '%s\0' "${cmd[@]}" > "$dir/argv"
  rc=0
  LD_DEBUG=libs LD_DEBUG_OUTPUT="$dir/loader" "${cmd[@]}" > "$dir/run.log" 2>&1 || rc=$?
  printf '%s\n' "$rc" > "$dir/exit.code"
  grep -h 'calling init: .*libcust_opapi\.so' "$dir"/loader.* > "$dir/loaded.log"
  sha256sum -c --quiet "$OUT/inputs.sha256"
}
raw=(result.csv run.log loaded.log gate.log exit.code argv)
evidence=(input.csv inputs.sha256 "${raw[@]}")
if ((trace)); then evidence+=(result.ttk.csv); fi
settings="$tests/settings.json"
if [[ "$PHASE" == positive || "$PHASE" == docs-determinism ]]; then
  settings="$WORK_DIR/docs-consistency/settings.json"
fi
check=("$PY" "$DSL_SCRIPTS/dsl_result.py" "$OUT" "$OPTYPE" "$settings")
parsed=0
run_ttk "$OUT" --compare mixed
if [[ $negative == 0 && $rc == 1 ]]; then
  ids=$("${check[@]}" --pending)
  test -n "$ids"
  printf 'mixed failed IDs %s\n' "$ids" > "$OUT/gate.log"
  cross="$OUT/cross"
  mkdir "$cross"
  sha256sum "$WORK_DIR/ttk.conf.yaml" > "$cross/config.sha256"
  run_ttk "$cross" --compare cross_check --config "$WORK_DIR/ttk.conf.yaml" -t "$ids"
  sha256sum -c --quiet "$cross/config.sha256"
  IFS=, read -ra selected <<< "$ids"
  # Collect the public gate and per-output diagnostic even when TTK returned
  # a numerical failure. A failed attempt never publishes a phase pointer.
  "$PY" "$COMMON/parse_result.py" "$cross/result.csv" --expect-total "${#selected[@]}" > "$cross/gate.log" 2>&1 || parsed=$?
  evidence+=(cross/config.sha256 "${raw[@]/#/cross/}")
else
  test "$rc" -eq "$expected"
  "$PY" "$COMMON/parse_result.py" "$OUT/result.csv" "${gate[@]}" > "$OUT/gate.log" 2>&1
fi
if [[ $negative == 0 ]]; then
  "${check[@]}" >> "$OUT/gate.log" 2>&1 || { tail -n 2 "$OUT/gate.log" >&2; exit 1; }
  test "$rc" -eq 0
  test "$parsed" -eq 0
fi
if [[ "$PHASE" == smoke ]]; then
  origin=0
  "$PY" "$COMMON/check_op_binpath.py" "$OUT/run.log" --optype "$OPTYPE" --expect-dir "$VENDOR" >> "$OUT/gate.log" 2>&1 || origin=$?
  if [[ "$origin" == 2 ]]; then
    grep -Fq '[check-origin] WARN:' "$OUT/gate.log"
  else
    test "$origin" -eq 0
  fi
fi
if [[ "$PHASE" == determinism || "$PHASE" == docs-determinism ]]; then
  "$PY" "$ST_CHECK" determinism --cases "$OUT/input.csv" --attempt "$OUT/result.csv" "$OUT/run.log" > "$OUT/determinism.json"
fi
cd "$OUT"
sha256sum "${evidence[@]}" > evidence.sha256
printf '%s\n' "$folder/${OUT##*/}" > "$OUT/attempt.path"
mv "$OUT/attempt.path" "$WORK_DIR/$folder/$PHASE.path"
