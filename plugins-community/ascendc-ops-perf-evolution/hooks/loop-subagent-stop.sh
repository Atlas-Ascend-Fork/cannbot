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


# loop-subagent-stop.sh — SubagentStop hook.
#
# Triggered every time a subagent (spawned via Task/Agent tool) terminates.
# Validates that evolution workers (lingxi-partial / ops-partial) and the
# reviewer (evo-reviewer) actually executed the work they claim, by auditing
# their transcript JSONL.
#
# Routing by agent_type (from stdin JSON):
#   lingxi-partial / ops-partial   →  proposal-only audit (no measurement)
#   evo-reviewer                   →  measurement/verification audit
#   *                              →  allow (no enforcement)
#
# Audit relies on `transcript_audit.py` which inspects the subagent's full
# tool-call history (cannot be lied about — Claude Code's own log).
#
# Escape hatch: LINGXI_LOOP_HOOK_DISABLE=1 downgrades all blocks to warn-only.

set -uo pipefail

HOOK_NAME="loop-subagent-stop"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# shellcheck source=lib/common.sh
source "${SCRIPT_DIR}/lib/common.sh"

read_stdin_json

# Extract identifying fields from SubagentStop stdin JSON
agent_type="$(json_get "agent_type")"
agent_transcript="$(json_get "agent_transcript_path")"
last_msg="$(json_get "last_assistant_message")"
cwd_field="$(json_get "cwd")"
stop_hook_active="$(json_get "stop_hook_active")"

# Defensive: stop_hook_active=true means we already blocked once on the same
# subagent; allow on second visit to avoid infinite loops.
if [[ "${stop_hook_active}" == "True" || "${stop_hook_active}" == "true" ]]; then
    hook_allow
fi

# Resolve agent_type via meta.json if stdin's field is empty.
# Each subagent transcript has a sibling <transcript>.meta.json with authoritative agentType.
if [[ -z "${agent_type}" && -n "${agent_transcript}" ]]; then
    meta_path="${agent_transcript%.jsonl}.meta.json"
    if [[ -f "${meta_path}" ]]; then
        agent_type="$(python3 -c "
import json, sys
try:
    m = json.load(open('${meta_path}'))
    print(m.get('agentType', ''))
except Exception:
    pass
" 2>/dev/null)"
    fi
fi

# Route: enforce on evolution workers and reviewer. Other subagent types pass through.
case "${agent_type}" in
    lingxi-partial|ops-partial|evo-reviewer)
        : # fall through to strict audit
        ;;
    *)
        hook_allow
        ;;
esac

# Transcript missing → can't audit; fail open (main Stop hook + filesystem
# evidence will catch downstream problems via existing R-rules).
if [[ -z "${agent_transcript}" ]] || [[ ! -f "${agent_transcript}" ]]; then
    hook_log "transcript missing/empty for ${agent_type} subagent; skipping audit"
    hook_allow
fi

# Run the transcript audit. transcript_audit.py prints violations to stderr
# (one per line) and exits 1 if any.
audit_py="${EVO_SCRIPTS_DIR}/transcript_audit.py"
if [[ ! -f "${audit_py}" ]]; then
    hook_log "transcript_audit.py not found at ${audit_py}; skipping audit"
    hook_allow
fi

audit_output="$(python3 "${audit_py}" audit-subagent \
    --transcript "${agent_transcript}" \
    --agent-type "${agent_type}" \
    --last-msg "${last_msg:-}" \
    --cwd "${cwd_field:-${PWD}}" 2>&1 1>/dev/null)"
audit_rc=$?

# ── v0.5: Write subagent exit status marker and update parent state ──
# Record the exit outcome BEFORE blocking so _infer_state_from_filesystem
# can distinguish crashed/killed subagents from still-running ones.
_write_subagent_exit_marker() {
    local transcript="$1"
    local agent_type="$2"
    local cwd="$3"
    local audit_passed="$4"   # "true" or "false"

    local role="worker"
    [[ "${agent_type}" == "evo-reviewer" ]] && role="reviewer"

    # Determine the target parallel dir from eval --output paths or Write paths.
    local audit_script="${EVO_SCRIPTS_DIR}/transcript_audit.py"
    local found_parallel_dir
    found_parallel_dir="$(python3 "${audit_script}" find-parallel-dir \
        --transcript "${transcript}" --cwd "${cwd}" 2>/dev/null || true)"
    local eval_exists="false"
    if [[ -n "${found_parallel_dir}" ]] && \
       [[ -s "${found_parallel_dir}/evaluation_results.json" ]]; then
        eval_exists="true"
    fi

    # Determine exit_status from audit result + filesystem evidence.
    # Worker proposals are allowed to stop before evaluation exists (reviewer
    # runs next); only reviewer completion requires evaluation_results.json.
    local exit_status="error"
    if [[ "${audit_passed}" == "true" ]]; then
        if [[ "${role}" == "reviewer" ]]; then
            if [[ "${eval_exists}" == "true" ]]; then
                exit_status="completed"
            else
                exit_status="timeout"
            fi
        else
            exit_status="completed"
        fi
    fi

    # Map to valid state_ops partial_status value (reviewer only drives slot state)
    local exit_status_mapped="running"
    case "${exit_status}" in
        completed) exit_status_mapped="completed" ;;
        timeout|error|killed) exit_status_mapped="failed" ;;
    esac

    # Write marker file into the parallel directory
    if [[ -n "${found_parallel_dir}" ]]; then
        local marker_name=".worker_exit_status"
        [[ "${role}" == "reviewer" ]] && marker_name=".subagent_exit_status"
        local marker_file="${found_parallel_dir}/${marker_name}"
        python3 -c "
import json
from datetime import datetime, timezone, timedelta
tz = timezone(timedelta(hours=8))
now = datetime.now(tz).strftime('%Y-%m-%dT%H:%M:%S%z')
marker = {
    'exit_status': '${exit_status}',
    'timestamp': now,
    'agent_type': '${agent_type}',
    'role': '${role}',
    'audit_passed': True,
    'evaluation_results_exist': False,
}
if '${audit_passed}' in ('true','false'):
    marker['audit_passed'] = True if '${audit_passed}' == 'true' else False
if '${eval_exists}' in ('true','false'):
    marker['evaluation_results_exist'] = True if '${eval_exists}' == 'true' else False
marker['parallel_dir'] = '${found_parallel_dir}'
with open('${marker_file}', 'w', encoding='utf-8') as f:
    json.dump(marker, f, ensure_ascii=False, indent=2)
" 2>/dev/null
        hook_log "wrote subagent exit marker: role=${role} exit_status=${exit_status} marker=${marker_file}"

        # Mark the agent_registry entry terminal (handle ledger). The marker
        # above is the event; the registry is the ledger R18/re-entry consume.
        # Non-fatal: registry missing/corrupt just means no handle was recorded
        # (pre-registry spawns) — marker + state_ops updates proceed.
        local agent_registry="${EVO_SCRIPTS_DIR}/agent_registry.py"
        if [[ -f "${agent_registry}" ]]; then
            python3 "${agent_registry}" mark-terminal-by-dir \
                --parallel-dir "${found_parallel_dir}" \
                --role "${role}" \
                --exit-status "${exit_status}" 2>/dev/null || \
                hook_log "agent_registry mark-terminal-by-dir failed for ${found_parallel_dir} (non-fatal)"
        fi

        # Update parent state.json partial_status via session anchor.
        # Only reviewer termination drives the slot state; a worker stopping by
        # design hands off to the reviewer and is not a slot failure.
        if [[ "${role}" == "reviewer" ]]; then
            local anchor_pattern="${PROJECT_ROOT}/output/.ops-evo_current_session_*.json"
            local state_ops="${EVO_SCRIPTS_DIR}/state_ops.py"
            for af in ${anchor_pattern}; do
                [[ -f "${af}" ]] || continue
                local evo_dir
                evo_dir="$(python3 -c "
import json, os
try:
    a = json.load(open('${af}'))
    d = a.get('evo_dir', '')
    if d and os.path.isdir(d) and os.path.isfile(os.path.join(d, 'state.json')):
        print(d)
except Exception:
    pass
" 2>/dev/null)"
                [[ -z "${evo_dir}" ]] && continue

                # Verify this parallel dir actually belongs to this evo_dir
                # (prevents cross-contamination when multiple ops are running)
                [[ "${found_parallel_dir}" == "${evo_dir}"/* ]] || continue

                # Extract parallel_idx from found_parallel_dir (e.g., .../round_2/parallel_0)
                local parallel_idx
                parallel_idx="$(basename "${found_parallel_dir}")"
                parallel_idx="${parallel_idx#parallel_}"

                if [[ -f "${state_ops}" ]] && [[ -n "${parallel_idx}" ]]; then
                    python3 "${state_ops}" write-partial \
                        --evo-dir "${evo_dir}" \
                        --parallel-idx "${parallel_idx}" \
                        --status "${exit_status_mapped}" 2>/dev/null && \
                        hook_log "updated state.json partial[${parallel_idx}] = ${exit_status_mapped} (via anchor ${af})"
                fi
                break  # only update one matching evo_dir
            done
        fi
    fi
}

# Determine if audit passed
audit_passed_flag="true"
if [[ ${audit_rc} -ne 0 ]]; then
    audit_passed_flag="false"
fi

_write_subagent_exit_marker \
    "${agent_transcript}" "${agent_type}" "${cwd_field:-${PWD}}" "${audit_passed_flag}"

# Now enforce the audit result.  Marker is already on disk, so even if
# we block here, _infer_state_from_filesystem will see the failure.
if [[ ${audit_rc} -ne 0 && -n "${audit_output}" ]]; then
    hook_block "SubagentStop audit failed for ${agent_type}:
${audit_output}

Hint: this subagent's transcript does not satisfy its role contract
(worker must only propose; reviewer must actually run measurements and write
its verdict artifact). Inspect transcript at:
  ${agent_transcript}
To bypass in emergency only: export LINGXI_LOOP_HOOK_DISABLE=1"
fi

# ── Case-set integrity guard (evo-reviewer only) ───────────────────────
# Reviewer runs evaluations now. It may not truncate <op>.json to a handful of
# cases to speed up evaluation, producing invalid "pass" results — including
# the "truncate → evaluate → restore" pattern that hides the truncation.
# Two checks:
#   1. Content hash: case json sha256 must equal its .json.bak backup
#      (catches content swaps that keep the line count).
#   2. Evaluation-time evidence: verification_ascendc.py prints
#      "[case-selection] ... total=N" every run; N must equal the FULL
#      case count. This lives in the transcript, so restoring the file
#      afterwards cannot hide it.
if [[ "${agent_type}" == "evo-reviewer" ]]; then
    case_guard_output="$(python3 - "${agent_transcript}" "${cwd_field:-${PWD}}" <<'PYEOF' 2>/dev/null
import glob, hashlib, json, os, re, shutil, sys

transcript, cwd = sys.argv[1], sys.argv[2]

def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()

# Collect candidate parallel dirs from Bash --output / --output-dir args,
# plus evaluation-time evidence from raw transcript text.
dirs = []
selection_last = None   # (selection, selected, total) of LAST case-selection line
sel_re = re.compile(r"\[case-selection\] selection=(\w+) start=\d+ limit=\S+ selected=(\d+) total=(\d+)")
try:
    with open(transcript, "r", encoding="utf-8") as f:
        for line in f:
            m = sel_re.search(line)
            if m:
                selection_last = (m.group(1), int(m.group(2)), int(m.group(3)))
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            msg = rec.get("message") or {}
            for block in (msg.get("content") or []):
                if not isinstance(block, dict) or block.get("type") != "tool_use":
                    continue
                if block.get("name") != "Bash":
                    continue
                cmd = (block.get("input") or {}).get("command") or ""
                for m2 in re.finditer(r"--output(?:-dir)?[=\s]+([\"']?)([^\s\"']+)\1", cmd):
                    p = m2.group(2)
                    if not os.path.isabs(p):
                        p = os.path.join(cwd, p)
                    d = p if os.path.isdir(p) else os.path.dirname(p)
                    if os.path.basename(d).startswith("parallel_"):
                        dirs.append(d)
except OSError:
    pass

parallel_dir = next((d for d in dirs if os.path.isdir(d)), "")
restored = []
expected = None
if parallel_dir:
    bak_counts = []
    for bak in sorted(glob.glob(os.path.join(parallel_dir, "*.json.bak"))):
        json_path = bak[: -len(".bak")]
        with open(bak, "rb") as f:
            bak_counts.append(sum(1 for _ in f))
        if not os.path.isfile(json_path):
            continue
        if sha256(json_path) != sha256(bak):
            shutil.copyfile(bak, json_path)
            restored.append(f"{os.path.basename(json_path)}: content hash differed, restored from .bak")
    expected = max(bak_counts) if bak_counts else None

if restored:
    print("CASE_SUBSET_RESTORED")
    for r in restored:
        print(r)
    print(f"dir: {parallel_dir}")

if expected and selection_last and selection_last[2] != expected:
    print("CASE_SELECTION_MISMATCH")
    print(f"verification ran with total={selection_last[2]} cases "
          f"(selection={selection_last[0]}, selected={selection_last[1]}), "
          f"full case set = {expected}")
PYEOF
)"
    if [[ "${case_guard_output}" == *CASE_SUBSET_RESTORED* || \
          "${case_guard_output}" == *CASE_SELECTION_MISMATCH* ]]; then
        hook_block "CASE-SET INTEGRITY VIOLATION (evo-reviewer):
${case_guard_output}

Red-line rule #7: 禁止修改/截断/抽样测试用例 json。评估耗时来自 case 数量是预期成本。
You MUST re-run the full evaluation now on the FULL case set:
  1. bash .../evaluate_ascendc.sh <parallel_dir>, then run the standard ops-profiling command.
  2. Rewrite evaluation_results.json from the full-case results.
Results measured on a case subset are invalid and will be discarded by refine.
To bypass in emergency only: export LINGXI_LOOP_HOOK_DISABLE=1"
    fi
fi

hook_allow
