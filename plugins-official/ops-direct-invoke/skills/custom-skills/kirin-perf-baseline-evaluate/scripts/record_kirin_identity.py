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

"""Record Kirin source/build/case/sim_log/trace identity."""

import argparse
import hashlib
import json
import logging
import os
import sys
from pathlib import Path

SKIP_DIRS = {
    "build",
    "output",
    "input",
    "test_data",
    "__pycache__",
    ".git",
    "docs",
    "logs",
    "perf_trace",
}

LOGGER = logging.getLogger(__name__)
# 数据输出专用 logger：identity 摘要 JSON 行走 stdout，诊断走 stderr（G.LOG.02）。
DATA_LOGGER = logging.getLogger(__name__ + ".data")
DATA_LOGGER.addHandler(logging.StreamHandler(sys.stdout))
DATA_LOGGER.handlers[0].setFormatter(logging.Formatter("%(message)s"))
DATA_LOGGER.propagate = False
DATA_LOGGER.setLevel(logging.INFO)


def sha_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def sha_tree(root):
    root = Path(root).resolve()
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        if any(part in SKIP_DIRS for part in p.relative_to(root).parts):
            continue
        rel = p.relative_to(root).as_posix()
        h.update(rel.encode() + b"\0" + sha_file(p).encode() + b"\n")
    return h.hexdigest()


def sha_dir(path):
    path = Path(path)
    if not path.is_dir():
        return None
    h = hashlib.sha256()
    for p in sorted(path.rglob("*")):
        if p.is_file():
            h.update(
                p.relative_to(path).as_posix().encode()
                + b"\0"
                + sha_file(p).encode()
                + b"\n"
            )
    return h.hexdigest()


def parse_args():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--soc", default="Kirin9030")
    ap.add_argument("--cann-root", default=os.environ.get("ASCEND_HOME_PATH"))
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--build-command", default=None)
    ap.add_argument("--build-log", default=None)
    ap.add_argument("--sim-binary", default=None)
    ap.add_argument("--cases", action="append", default=[])
    ap.add_argument("--golden", default=None)
    ap.add_argument("--functional-baseline", default=None)
    ap.add_argument("--source-snapshot", default=None)
    ap.add_argument("--camodel-root", default=None)
    ap.add_argument("--trace-root", default=None)
    ap.add_argument("--out", required=True)
    return ap.parse_args()


def source_section(project):
    return {"code_dir": str(project), "source_sha256": sha_tree(project)}


def build_section(args):
    sim_sha = (
        sha_file(args.sim_binary)
        if args.sim_binary and Path(args.sim_binary).is_file()
        else None
    )
    return {
        "command": args.build_command,
        "log": args.build_log,
        "sim_binary": args.sim_binary,
        "sim_binary_sha256": sim_sha,
    }


def cases_section(args):
    return [{"path": p, "sha256": sha_file(p)} for p in args.cases if Path(p).is_file()]


def golden_section(args):
    if args.golden and Path(args.golden).is_file():
        return {"path": args.golden, "sha256": sha_file(args.golden)}
    return None


def functional_baseline_section(args):
    if args.functional_baseline and Path(args.functional_baseline).is_file():
        return {
            "report": args.functional_baseline,
            "sha256": sha_file(args.functional_baseline),
        }
    return None


def collect_camodel(args):
    cases = []
    if args.camodel_root and Path(args.camodel_root).is_dir():
        for case_dir in sorted(Path(args.camodel_root).iterdir()):
            sim = case_dir / "sim_log"
            if sim.is_dir():
                cases.append(
                    {
                        "case_id": case_dir.name,
                        "sim_log_dir": str(sim),
                        "sim_log_sha256": sha_dir(sim),
                    }
                )
    return cases


def collect_traces(args):
    traces = []
    if args.trace_root and Path(args.trace_root).is_dir():
        for trace in sorted(Path(args.trace_root).rglob("trace.json")):
            if "core0" in trace.parent.name:
                continue
            traces.append(
                {
                    "case_id": (
                        trace.parent.parent.parent.name
                        if trace.parent.parent.parent.name
                        else trace.parent.name
                    ),
                    "trace_path": str(trace),
                    "trace_sha256": sha_file(trace),
                }
            )
    return traces


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = parse_args()
    project = Path(args.project).resolve()
    source = source_section(project)
    build = build_section(args)
    camodel = collect_camodel(args)
    traces = collect_traces(args)
    out = {
        "soc": args.soc,
        "cann": {"root": args.cann_root},
        "python": {"executable": args.python},
        "source": source,
        "workspace": {
            "invocation": "direct",
            "self_contained": True,
            "source_snapshot": args.source_snapshot,
        },
        "build": build,
        "cases": cases_section(args),
        "golden": golden_section(args),
        "functional_baseline": functional_baseline_section(args),
        "camodel": camodel,
        "trace": traces,
    }
    Path(args.out).write_text(json.dumps(out, indent=2, ensure_ascii=False))
    DATA_LOGGER.info(
        "%s",
        json.dumps(
            {
                "out": args.out,
                "source_sha256": source.get("source_sha256"),
                "sim_binary_sha256": build.get("sim_binary_sha256"),
                "camodel_cases": len(camodel),
                "traces": len(traces),
            },
            ensure_ascii=False,
        ),
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
