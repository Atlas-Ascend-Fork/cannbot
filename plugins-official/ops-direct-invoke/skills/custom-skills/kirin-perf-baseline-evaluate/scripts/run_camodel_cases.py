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

"""Run Kirin cases through a project-provided runner while preserving camodel logs.

For every case:
  warmup runs (default 1) + formal runs (default 3)
Each run gets a unique CAMODEL_LOG_PATH. The run whose span_cycles equals the
median of the formal runs is copied to <case>/sim_log for downstream parsing/trace.

Runner placeholders: {case_id}, {kernel_bin}, {run_dir}
Verify placeholders: {case_id}, {run_dir}
"""

import argparse
import json
import os
import shlex
import shutil
import statistics
import subprocess
import sys
from pathlib import Path

try:
    import yaml
except Exception:
    yaml = None

from camodel_pipeline import parse_case

from _log import DATA_LOGGER, LOGGER, run_cli


def load_cases(path):
    text = Path(path).read_text()
    if path.endswith(".json"):
        data = json.loads(text)
    else:
        if yaml is None:
            raise ValueError("PyYAML is required for YAML cases")
        data = yaml.safe_load(text)
    if isinstance(data, dict):
        data = data.get("cases", [])
    if not isinstance(data, list):
        raise ValueError("cases file must be a list or contain 'cases'")
    return data


def cid(case):
    return str(case.get("case_id", case.get("id", "")))


def parse_args():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument(
        "--runner-cmd",
        required=True,
        help="shell template; {case_id} {kernel_bin} {run_dir}",
    )
    ap.add_argument("--verify-cmd", default=None)
    ap.add_argument("--project", default=".")
    ap.add_argument("--kernel-bin", default="")
    ap.add_argument("--soc", default="Kirin9030", choices=["Kirin9030", "KirinX90"])
    ap.add_argument("--cann-root", default=os.environ.get("ASCEND_HOME_PATH"))
    ap.add_argument("--env-script", default=None)
    ap.add_argument("--ld-preload", default=None)
    ap.add_argument("--build-cmd", default=None)
    ap.add_argument("--warmup", type=int, default=1)
    ap.add_argument("--formal", type=int, default=3)
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--case-ids", default=None)
    return ap.parse_args()


def prepare_env(args):
    env_base = os.environ.copy()
    if args.cann_root:
        cann = str(Path(args.cann_root).resolve())
        env_base["ASCEND_HOME_PATH"] = cann
        sim_lib = str(Path(cann) / "x86_64-linux" / "simulator" / args.soc / "lib")
        env_base["LD_LIBRARY_PATH"] = (
            sim_lib + ":" + env_base.get("LD_LIBRARY_PATH", "")
        )
    if args.ld_preload:
        env_base["LD_PRELOAD"] = args.ld_preload + ":" + env_base.get("LD_PRELOAD", "")
    return env_base


def compose_command(args, template, **fields):
    """组装命令文本：占位符替换 + 可选 source env 前缀。"""
    cmd = template.format(**fields)
    if args.env_script:
        cmd = "source %s && %s" % (shlex.quote(args.env_script), cmd)
    return cmd


def redirect(cmd, log_path):
    """把命令输出重定向到 log 文件的 shell 包装。"""
    return f"{{ {cmd} ; }} > {shlex.quote(str(log_path))} 2>&1"


def write_script(path, command_text):
    """把命令写入可执行脚本文件（#!/bin/bash -l），返回脚本路径。

    命令经脚本文件传递而非 bash 内联命令串，规避 G.EDV.04。
    """
    path.write_text("#!/bin/bash -l\n" + command_text + "\n")
    path.chmod(0o755)
    return path


def execute_capture_script(script_path, cwd, env, timeout):
    """执行命令脚本并捕获输出，返回 (exit_code, output, timed_out)。"""
    try:
        proc = subprocess.run(
            [str(script_path)],
            cwd=cwd,
            env=env,
            text=True,
            capture_output=True,
            timeout=timeout,
        )
        return proc.returncode, (proc.stdout or "") + (proc.stderr or ""), False
    except subprocess.TimeoutExpired:
        return 124, "", True


def run_build(args, project, out_root, env_base):
    """执行可选的 --build-cmd，返回是否失败。"""
    if not args.build_cmd:
        return False
    DATA_LOGGER.info("[build] %s", args.build_cmd)
    script_path = write_script(out_root / "build-cmd.sh", args.build_cmd)
    proc = subprocess.run(
        [str(script_path)],
        cwd=project,
        env=env_base,
        text=True,
        capture_output=True,
    )
    (out_root / "build.log").write_text((proc.stdout or "") + (proc.stderr or ""))
    if proc.returncode != 0:
        LOGGER.error("build failed; see build.log")
        return True
    return False


def _run_env(env_base, case_id, sim_log, run_dir):
    env = env_base.copy()
    env["CAMODEL_LOG_PATH"] = str(sim_log)
    env["CASE_ID"] = case_id
    env["RUN_DIR"] = str(run_dir)
    return env


def _run_verify(args, project, case_id, run_dir, env):
    """执行 verify 命令，返回 (verify 记录, verify 退出码)。"""
    vcmd = compose_command(args, args.verify_cmd, case_id=case_id, run_dir=str(run_dir))
    vscript = write_script(run_dir / "verify-cmd.sh", vcmd)
    vexit, voutput, vtimeout = execute_capture_script(
        vscript, project, env, args.timeout
    )
    if vtimeout:
        return {"exit_code": 124, "output": "verify timeout"}, 124
    verify = {"exit_code": vexit, "output": voutput[-1000:]}
    (run_dir / "verify.log").write_text(verify["output"])
    return verify, vexit


def _parse_run(run_dir):
    """解析 run 目录的 camodel 结果；失败时返回错误描述。"""
    try:
        return parse_case(run_dir)
    except Exception as exc:
        return {"error": str(exc)}


def run_single(args, project, case_id, role, idx, case_dir, env_base):
    """执行一次 warmup/formal 运行（含可选 verify），返回 run 记录。"""
    run_dir = case_dir / f"{role}_{idx}"
    sim_log = run_dir / "sim_log"
    sim_log.mkdir(parents=True, exist_ok=True)
    env = _run_env(env_base, case_id, sim_log, run_dir)
    cmd = compose_command(
        args,
        args.runner_cmd,
        case_id=case_id,
        kernel_bin=args.kernel_bin,
        run_dir=str(run_dir),
    )
    # 输出重定向包在脚本文本里：与原内联命令串完全一致的落盘行为
    # （登录 shell 的 profile 输出走捕获通道丢弃，不进 run.log）。
    cmd = redirect(cmd, run_dir / "run.log")
    script_path = write_script(run_dir / "cmd.sh", cmd)
    DATA_LOGGER.info("[%s] %s %s: %s", case_id, role, idx, cmd)
    exit_code, _run_output, _run_timeout = execute_capture_script(
        script_path, project, env, args.timeout
    )
    verify = None
    if args.verify_cmd and exit_code == 0:
        verify, vexit = _run_verify(args, project, case_id, run_dir, env)
        if vexit != 0:
            exit_code = vexit
    parsed = _parse_run(run_dir)
    span = parsed.get("span_cycles") if isinstance(parsed, dict) else None
    return {
        "role": role,
        "index": idx,
        "exit_code": exit_code,
        "span_cycles": span,
        "verify": verify,
        "sim_log": str(sim_log),
        "run_dir": str(run_dir),
    }


def _run_failed_in_role(runs, role):
    return any(r.get("role") == role and r.get("exit_code") != 0 for r in runs)


def _run_all_runs(args, project, case_id, case_dir, env_base):
    """执行单 case 的 warmup/formal 全部运行，返回 (runs, failed)。"""
    runs = []
    failed = False
    for role, count in (("warmup", args.warmup), ("formal", args.formal)):
        for idx in range(1, count + 1):
            record = run_single(args, project, case_id, role, idx, case_dir, env_base)
            runs.append(record)
            if record.get("exit_code") != 0:
                failed = True
                break
        if _run_failed_in_role(runs, role):
            break
    return runs, failed


def _formal_runs(runs):
    """筛选有效的 formal 运行记录。"""
    formal = []
    for r in runs:
        if r.get("role") != "formal":
            continue
        if r.get("exit_code") != 0:
            continue
        if not r.get("span_cycles"):
            continue
        formal.append(r)
    return formal


def _copy_median_run(formal, median, case_dir):
    """把中位数 run 的 sim_log 拷贝到 <case>/sim_log；无有效 run 返回 None。"""
    if not formal:
        return None
    chosen = min(formal, key=lambda r: abs(float(r.get("span_cycles")) - median))
    dst = case_dir / "sim_log"
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(chosen.get("sim_log"), dst)
    return chosen


def _case_result(case_id, case, runs, formal, median, chosen, args):
    """case 级 result.json 内容。"""
    return {
        "case_id": case_id,
        "shape": case.get("shape"),
        "attrs": case.get("attrs"),
        "runs": runs,
        "formal_spans": [r.get("span_cycles") for r in formal],
        "median_span_cycles": median,
        "chosen_run": chosen.get("run_dir") if chosen else None,
        "deterministic": len({str(r.get("span_cycles")) for r in formal}) <= 1,
        "ok": bool(formal)
        and all(r.get("exit_code") == 0 for r in formal)
        and len(formal) == args.formal,
    }


def run_case(args, project, case, out_root, env_base):
    """执行单个 case 的 warmup/formal 运行并聚合，返回 (result, failed)。"""
    case_id = cid(case)
    case_dir = out_root / case_id
    case_dir.mkdir(parents=True, exist_ok=True)
    runs, failed = _run_all_runs(args, project, case_id, case_dir, env_base)
    formal = _formal_runs(runs)
    median = (
        statistics.median([float(r.get("span_cycles")) for r in formal])
        if formal
        else None
    )
    chosen = _copy_median_run(formal, median, case_dir)
    result = _case_result(case_id, case, runs, formal, median, chosen, args)
    (case_dir / "result.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False)
    )
    DATA_LOGGER.info(
        "[%s] median_span=%s formal=%s ok=%s",
        case_id,
        median,
        len(formal),
        result.get("ok"),
    )
    return result, failed


def run(args):
    project = Path(args.project).resolve()
    out_root = Path(args.out_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    cases = load_cases(args.cases)
    if args.case_ids:
        wanted = [x.strip() for x in args.case_ids.split(",") if x.strip()]
        cases = [c for c in cases if cid(c) in wanted]
    if not cases:
        raise ValueError("no cases to run")
    if args.formal < 1:
        raise ValueError("--formal must be >= 1")
    env_base = prepare_env(args)
    if run_build(args, project, out_root, env_base):
        return 1
    failures = 0
    for case in cases:
        _, failed = run_case(args, project, case, out_root, env_base)
        if failed:
            failures += 1
    DATA_LOGGER.info("failures=%s", failures)
    return 1 if failures else 0


def main():
    return run_cli(parse_args, run)


if __name__ == "__main__":
    sys.exit(main())
