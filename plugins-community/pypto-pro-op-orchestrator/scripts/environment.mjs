// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { constants } from "node:os";
import { posix } from "node:path";

const schema = "pypto-pro-environment/1";
const sha256Pattern = /^[a-f0-9]{64}$/i;
const jobPattern = /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}$/;
const usage = `environment.mjs inspect <file> [--sha256 <sha>]
environment.mjs run <file> --sha256 <sha> -- <command> [args...]
environment.mjs job-start <file> --sha256 <sha> --job <id> -- <command> [args...]
environment.mjs job-status <file> --sha256 <sha> --job <id>`;

function requireValue(condition, message) {
  if (!condition) throw new Error(message);
}

function isLinuxPath(value) {
  return typeof value === "string" && posix.isAbsolute(value) && !value.includes("\0");
}

function validate(environment) {
  requireValue(environment?.schema === schema, "Unsupported environment schema");
  requireValue(typeof environment.run_id === "string" && environment.run_id.trim(),
    "Environment run_id is required");
  if (environment.status === "blocked") {
    requireValue(typeof environment.reason === "string" && environment.reason.trim(),
      "Blocked environment requires a reason");
    return;
  }
  requireValue(environment.status === "ready", "Environment status must be ready or blocked");
  const target = environment.execution;
  requireValue(target?.mode === "local" || target?.mode === "ssh",
    "Execution mode must be local or ssh");
  for (const field of ["cwd", "python", "skill_root"]) {
    requireValue(isLinuxPath(target[field]), `execution.${field} must be an absolute Linux path`);
  }
  if (target.pypto_source !== undefined) {
    requireValue(isLinuxPath(target.pypto_source), "execution.pypto_source must be an absolute Linux path");
  }
  if (target.locks !== undefined) {
    requireValue(Array.isArray(target.locks), "Execution locks must be an array");
    const seen = new Set();
    for (const lock of target.locks) {
      requireValue(isLinuxPath(lock?.path) && (lock.mode === "shared" || lock.mode === "exclusive"),
        "Each lock must have an absolute Linux path and mode shared or exclusive");
      const path = posix.normalize(lock.path);
      requireValue(!seen.has(path), "Execution lock paths must be unique");
      seen.add(path);
    }
  }
  if (target.profile !== undefined) {
    const profile = target.profile;
    requireValue(profile?.kind === "source" || profile?.kind === "launcher",
      "Profile kind must be source or launcher");
    requireValue(isLinuxPath(profile.path), "Profile must have an absolute Linux path");
    requireValue(typeof profile.sha256 === "string" && sha256Pattern.test(profile.sha256),
      "Profile must have a SHA256");
    if (profile.env !== undefined) {
      requireValue(profile.env && typeof profile.env === "object" && !Array.isArray(profile.env),
        "Profile env must be an object of environment variables");
      for (const [name, value] of Object.entries(profile.env)) {
        requireValue(/^[A-Za-z_][A-Za-z0-9_]*$/.test(name) && typeof value === "string" && !value.includes("\0"),
          "Profile env must contain variable names and string values");
      }
    }
  }
  if (target.mode === "ssh") {
    const ssh = target.ssh;
    requireValue(typeof ssh?.target === "string" && /^[^-\s\0][^\s\0]*$/.test(ssh.target),
      "SSH target must be a host alias or user@host");
    if (ssh.port !== undefined) {
      requireValue(Number.isInteger(ssh.port) && ssh.port >= 1 && ssh.port <= 65535,
        "SSH port must be between 1 and 65535");
    }
  }
}

function readEnvironment(file, expected) {
  const bytes = readFileSync(file);
  const sha256 = createHash("sha256").update(bytes).digest("hex");
  requireValue(expected === undefined || sha256 === expected, "Environment SHA256 changed");
  const environment = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
  validate(environment);
  return { environment, sha256 };
}

const linuxEntry = `
readonly pypto_handoff_cwd="$1" pypto_handoff_kind="$2" pypto_handoff_profile="$3" pypto_handoff_sha="$4"
readonly pypto_handoff_env_count="$5" pypto_handoff_lock_argc="$6" pypto_handoff_manifest_sha="$7"
shift 7
readonly -a pypto_handoff_env=("\${@:1:pypto_handoff_env_count}")
shift "$pypto_handoff_env_count"
readonly -a pypto_handoff_locks=("\${@:1:pypto_handoff_lock_argc}")
shift "$pypto_handoff_lock_argc"
readonly -a pypto_handoff_argv=("$@")
cd -- "$pypto_handoff_cwd" || exit
for ((pypto_lock_i=0; pypto_lock_i<pypto_handoff_lock_argc; pypto_lock_i+=2)); do
    pypto_lock_mode="\${pypto_handoff_locks[pypto_lock_i]}"
    pypto_lock_path="\${pypto_handoff_locks[pypto_lock_i+1]}"
    if [[ ! -f "$pypto_lock_path" ]] || ! exec {pypto_lock_fd}< "$pypto_lock_path"; then
        printf 'pypto-environment: cannot open project lock %s\n' "$pypto_lock_path" >&2
        exit 2
    fi
    flock -n -E 75 "$pypto_lock_mode" "$pypto_lock_fd" || {
        pypto_lock_status=$?
        printf 'pypto-environment: cannot acquire project lock %s (exit %s)\n' "$pypto_lock_path" "$pypto_lock_status" >&2
        exit "$pypto_lock_status"
    }
done
if [[ -n "$pypto_handoff_profile" ]]; then
    pypto_handoff_actual=$(sha256sum < "$pypto_handoff_profile") || exit
    if [[ "\${pypto_handoff_actual%% *}" != "$pypto_handoff_sha" ]]; then
        printf '%s\n' 'pypto-environment: profile SHA256 changed on execution host' >&2
        exit 2
    fi
fi
if (( pypto_handoff_env_count )); then
    export "\${pypto_handoff_env[@]}" || exit
fi
if [[ "$pypto_handoff_kind" == source ]]; then
    pypto_handoff_load() { source "$pypto_handoff_profile"; }
    pypto_handoff_load || exit
    cd -- "$pypto_handoff_cwd" || exit
fi
export PYPTO_ENVIRONMENT_SHA256="$pypto_handoff_manifest_sha" || exit
if [[ "$pypto_handoff_kind" == launcher ]]; then
    exec "$pypto_handoff_profile" "\${pypto_handoff_argv[@]}"
fi
exec "\${pypto_handoff_argv[@]}"
`;

function shellQuote(value) {
  return "'" + value.replaceAll("'", "'\"'\"'") + "'";
}

const jobWorker = `
set -e
job_directory="$1" entry="$2"
shift 2
start=$(awk '{print $22}' "/proc/$$/stat")
printf '%s %s\\n' "$$" "$start" > "$job_directory/pid.tmp"
mv -- "$job_directory/pid.tmp" "$job_directory/pid"
exec 9>&-
code=0
bash -c "$entry" pypto-pro-environment "$@" || code=$?
printf '%s\\n' "$code" > "$job_directory/exit.tmp" && mv -- "$job_directory/exit.tmp" "$job_directory/exit"
`;

const jobEntry = `
set -e
action="$1" cwd="$2" id="$3"
shift 3
cd -- "$cwd"
job_root=.pypto-jobs
job_directory="$job_root/$id"
startup_lock="$job_root/$id.start"

report() {
    local state=starting pid=null start= code=null pid_state= current=
    if [[ -f "$job_directory/pid" ]]; then read -r pid start < "$job_directory/pid"; fi
    if [[ ! -d "$job_directory" ]]; then
        state=absent
    elif [[ -f "$job_directory/exit" ]]; then
        read -r code < "$job_directory/exit"
        state=finished
    elif [[ "$pid" != null ]]; then
        read -r pid_state current < <(awk '{ print $3, $22 }' "/proc/$pid/stat" 2>/dev/null) || true
        state=interrupted
        if [[ -n "$current" && "$current" = "$start" && "$pid_state" != Z ]]; then state=running; fi
    fi
    printf '{"job_id":"%s","status":"%s","pid":%s,"exit_code":%s,"log":"%s/output.log"}\\n' \\
        "$id" "$state" "$pid" "$code" "$job_directory"
}

if [[ -L "$job_root" || -L "$job_directory" || -L "$startup_lock" ]]; then
    echo 'pypto-environment: refusing a symlink in the job directory' >&2
    exit 2
fi
if [[ "$action" = job-status ]]; then report; exit; fi
request="$1" worker="$2"
shift 2
mkdir -p -- "$job_root"
exec 9>> "$startup_lock"
# The worker inherits this lock and registers its PID before running the command.
startup_status=0
flock -n -x -E 75 9 || startup_status=$?
if (( startup_status == 75 )); then report; exit; fi
if (( startup_status )); then exit "$startup_status"; fi
mkdir -p -- "$job_directory"
if [[ -f "$job_directory/request" && "$(cat -- "$job_directory/request")" != "$request" ]]; then
    echo 'pypto-environment: job ID already belongs to a different manifest or command' >&2
    exit 2
fi
if [[ -f "$job_directory/pid" || -f "$job_directory/exit" ]]; then report; exit; fi
printf '%s\\n' "$request" > "$job_directory/request.tmp"
mv -- "$job_directory/request.tmp" "$job_directory/request"
nohup bash -c "$worker" pypto-job-worker "$job_directory" "$@" >> "$job_directory/output.log" 2>&1 </dev/null &
report
`;

function entryArguments(target, sha256, command) {
  const profile = target.profile;
  const variables = Object.entries(profile?.env ?? {}).map(([name, value]) => `${name}=${value}`);
  const locks = (target.locks ?? []).flatMap(({ path, mode }) => [mode === "shared" ? "-s" : "-x", path]);
  return [target.cwd,
    profile?.kind ?? "", profile?.path ?? "", profile?.sha256.toLowerCase() ?? "",
    String(variables.length), String(locks.length), sha256, ...variables, ...locks, ...command];
}

function execute(target, script, ...scriptArgs) {
  const args = ["-c", script, "pypto-pro-environment", ...scriptArgs];
  let result;
  if (target.mode === "local") {
    requireValue(process.platform === "linux", "Local execution requires Linux");
    result = spawnSync("bash", args, { stdio: "inherit" });
  } else {
    const ssh = target.ssh;
    const port = ssh.port === undefined ? [] : ["-p", String(ssh.port)];
    const remote = ["bash", ...args].map(shellQuote).join(" ");
    const client = process.platform === "win32" ? "ssh.exe" : "ssh";
    result = spawnSync(client, ["-T", ...port, ssh.target, remote], { stdio: "inherit" });
  }
  if (result.error) throw result.error;
  return result.status ?? (128 + (constants.signals[result.signal] ?? 0));
}

function main([action, file, ...args]) {
  requireValue(file && ["inspect", "run", "job-start", "job-status"].includes(action), usage);
  let expected;
  if (args[0] === "--sha256") {
    requireValue(args[1] && sha256Pattern.test(args[1]), "--sha256 requires a SHA256");
    expected = args[1].toLowerCase();
    args = args.slice(2);
  }
  if (action === "inspect") {
    requireValue(!args.length, usage);
    console.log(JSON.stringify(readEnvironment(file, expected), null, 2));
    return 0;
  }
  requireValue(expected, usage);
  const { environment, sha256 } = readEnvironment(file, expected);
  requireValue(environment.status === "ready", `Environment blocked: ${environment.reason}`);
  const target = environment.execution;
  if (action === "run") {
    requireValue(args[0] === "--" && args[1], usage);
    return execute(target, linuxEntry, ...entryArguments(target, sha256, args.slice(1)));
  }
  const [flag, id, separator, ...command] = args;
  requireValue(flag === "--job" && id && jobPattern.test(id), "--job requires a stable job ID");
  if (action === "job-status") {
    requireValue(args.length === 2, usage);
    return execute(target, jobEntry, action, target.cwd, id);
  }
  requireValue(separator === "--" && command[0], usage);
  const request = createHash("sha256").update(JSON.stringify([sha256, command])).digest("hex");
  return execute(target, jobEntry, action, target.cwd, id, request, jobWorker,
    linuxEntry, ...entryArguments(target, sha256, command));
}

try {
  process.exitCode = main(process.argv.slice(2));
} catch (error) {
  console.error(`pypto-environment: ${error.message}`);
  process.exitCode = 2;
}
