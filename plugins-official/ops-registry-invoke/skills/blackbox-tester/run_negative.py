#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""执行 TTK ACLNN 负向用例并逐例记录真实 API 返回码。

TTK 在无 plog 或多用例复用进程时可能丢失或串用报错文本。本脚本在 TTK worker 执行前
挂钩记录每条用例实际调用的目标接口与返回码，按 (testcase_name, api_name) 关联到结果表
的 observed_api_calls 列，保留原始 .ttk.csv，并由 parse_result.negative_gate 判定门禁。
"""

import argparse
from contextvars import ContextVar
import csv
from functools import wraps
import importlib.util
import json
import logging
import os
from pathlib import Path
import sys
import tempfile

from parse_result import negative_gate, parse_accept_codes

LOG = logging.getLogger(__name__)
TRACE_ENV = "CANNBOT_NEGATIVE_TRACE_DIR"


def ensure_ttk_importable():
    """以绝对路径在 TTK 源码目录启动时，将当前目录补入搜索路径并透传给子进程。"""
    if "ttk" in sys.modules or importlib.util.find_spec("ttk") is not None:
        return
    cwd = Path.cwd()
    if not (cwd / "ttk").is_dir():
        return
    cwd_str = str(cwd)
    if cwd_str not in sys.path:
        sys.path.insert(0, cwd_str)
    existing = os.environ.get("PYTHONPATH", "")
    parts = [p for p in existing.split(os.pathsep) if p]
    if cwd_str not in parts:
        os.environ["PYTHONPATH"] = os.pathsep.join([cwd_str, *parts])


def install_trace(trace_dir):
    """在当前进程（含 forkserver/spawn 子进程）挂钩 TTK aclnn worker 与错误解析入口以捕获接口返回码。"""
    ensure_ttk_importable()
    from ttk._env import setup_env

    setup_env()
    from ttk.core_modules.aclnn import worker
    from ttk.core_modules.aclnn.runtime import AclInterface

    execute_on_device = worker.execute_on_device
    if getattr(execute_on_device, "cannbot_negative_trace", False):
        return

    current_case = ContextVar("negative_case", default=None)
    orig_parse_error = AclInterface.parse_error

    @wraps(orig_parse_error)
    def observe_error(acl_ret, api_name, extra_info, accepted_errors=()):
        record = current_case.get()
        if record is not None and api_name in (
            record["api_name"],
            record["api_name"] + "GetWorkspaceSize",
        ):
            code = getattr(acl_ret, "value", acl_ret)
            record["calls"].append(
                {"api": api_name, "return_code": code if type(code) is int else None}
            )
        return orig_parse_error(acl_ret, api_name, extra_info, accepted_errors)

    @wraps(execute_on_device)
    def observe_execution(context, dev_id):
        record = {
            "testcase_name": context.testcase_name,
            "api_name": context.api_name,
            "calls": [],
        }
        token = current_case.set(record)
        try:
            return execute_on_device(context, dev_id)
        finally:
            current_case.reset(token)
            # 每个 worker 独立写入自身 PID 文件，避免并发写冲突。
            trace_file = Path(trace_dir) / f"api-{os.getpid()}.jsonl"
            with trace_file.open("a", encoding="utf-8") as output:
                output.write(json.dumps(record, ensure_ascii=False) + "\n")

    observe_execution.cannbot_negative_trace = True
    AclInterface.parse_error = staticmethod(observe_error)
    worker.execute_on_device = observe_execution


def _load_api_traces(trace_dir):
    """汇总各 worker 写出的 JSONL 调用轨迹，按 (testcase_name, api_name) 索引。"""
    traces = {}
    for trace_file in sorted(trace_dir.glob("api-*.jsonl")):
        for line in trace_file.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            record = json.loads(line)
            key = (record["testcase_name"], record["api_name"])
            if key in traces:
                raise ValueError(f"duplicate API trace for {key}")
            traces[key] = record["calls"]
    return traces


def write_observed_results(raw, result, trace_dir):
    """将逐例调用轨迹按 (testcase_name, api_name) 合并到新结果 CSV，不改写原始表。"""
    traces = _load_api_traces(trace_dir)
    staged = trace_dir / "observed.csv"

    with (
        raw.open(encoding="utf-8", newline="") as src,
        staged.open("w", encoding="utf-8", newline="") as dst,
    ):
        reader = csv.DictReader(src)
        fieldnames = reader.fieldnames or []
        if not {"testcase_name", "api_name"}.issubset(fieldnames):
            raise ValueError("TTK result lacks testcase_name or api_name")
        if "observed_api_calls" in fieldnames:
            raise ValueError("observation column already present in raw TTK result")

        writer = csv.DictWriter(dst, fieldnames=[*fieldnames, "observed_api_calls"])
        writer.writeheader()
        seen = set()
        for row in reader:
            key = (row["testcase_name"], row["api_name"])
            if key in seen:
                raise ValueError(f"duplicate TTK result for {key}")
            seen.add(key)
            row["observed_api_calls"] = json.dumps(traces.pop(key, []))
            writer.writerow(row)

        if traces:
            raise ValueError(
                f"API traces without matching TTK results: {list(traces)[:10]}"
            )

    staged.replace(result)


def _build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--expect-total", type=int, required=True, help="本次预期执行的负向用例条数"
    )
    parser.add_argument(
        "--accept-codes",
        default=None,
        help="逗号分隔的 GetWorkspaceSize 允许拒绝码（省略则使用 parse_result 默认集合）",
    )
    parser.add_argument(
        "result_csv", type=Path, help="输出给 parse_result.py --negative 的新结果 CSV 路径"
    )
    parser.add_argument(
        "ttk_args",
        nargs=argparse.REMAINDER,
        help="透传给 ttk aclnn 的参数（不要包含 -o）",
    )
    return parser


def main(argv=None):
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(message)s")
    args = _build_parser().parse_args(argv)
    if args.accept_codes is not None:
        try:
            accepted = parse_accept_codes(args.accept_codes)
        except ValueError as error:
            LOG.error("invalid --accept-codes: %s", error)
            return 2
    else:
        accepted = None
    for arg in args.ttk_args:
        if arg in ("-o", "--output") or arg.startswith(("-o=", "--output=")):
            LOG.error("do not pass -o/--output in ttk_args; result_csv controls output path")
            return 2
    result = args.result_csv.resolve()
    raw_backup = result.with_suffix(".ttk.csv")
    for path in (result, raw_backup):
        if path.exists():
            LOG.error("output file already exists, choose a fresh path: %s", path)
            return 2

    result.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".negative-", dir=result.parent) as tmp:
        trace_dir = Path(tmp)
        os.environ[TRACE_ENV] = tmp
        install_trace(trace_dir)
        from ttk.cli import main as ttk_main

        raw_output = trace_dir / "ttk.csv"
        sys.argv = ["ttk", "aclnn", *args.ttk_args, "-o", str(raw_output)]
        try:
            ttk_main()
        except SystemExit as error:
            # 全部负例被正确拒绝时 TTK 也会返回 1，因此 0/1 均交由后续逐例校验裁定。
            if error.code not in (None, 0, 1):
                return error.code
            LOG.info("TTK exited with %s; verifying observed API calls", error.code)

        if not raw_output.is_file():
            raise FileNotFoundError("TTK did not produce a result CSV")
        try:
            write_observed_results(raw_output, result, trace_dir)
        finally:
            raw_output.replace(raw_backup)

    with result.open(encoding="utf-8", newline="") as handle:
        return negative_gate(list(csv.DictReader(handle)), args.expect_total, accepted)


if __name__ == "__main__":
    sys.exit(main())

if __name__ == "__mp_main__":
    # TTK 使用 forkserver/spawn 时会在子进程重新加载主模块，在此恢复挂钩。
    install_trace(Path(os.environ[TRACE_ENV]))
