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

"""Inspect NPUSim or record one application and diagnose explicitly selected launches."""

import argparse
from importlib import metadata
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import capture_history
from render_pipeline_trace import core_ids
from report_common import (
    emit_json,
    check_receipt,
    now,
    read_json_with_receipt,
    receipt,
    require,
    run_capture,
    write_report_files,
)
from select_simulator_db import copy_selection, inventory
from npusim_report import (
    build_report,
    markdown,
    read_capture,
    validate_report as validate_report,
)

MODEL_DIR = {"Ascend950": "Ascend950PR_9589", "Ascend950DT": "Ascend950PR_9599"}


def model_soc(target):
    """Keep the requested SKU separate from the model accepted by NPUSim."""
    match = re.fullmatch(
        r"Ascend(\d{3})([A-Za-z][A-Za-z0-9-]*)?(?:_([0-9A-Za-z]+))?", str(target), re.I
    )
    require(match and int(match[1]) >= 950, f"unsupported NPUSim target SoC: {target}")
    if match[1] == "950":
        require(
            re.fullmatch(r"Ascend950(?:(PR|DT)(?:_95[0-9a-z]{2,3})?)?", target, re.I),
            f"unrecognized Ascend950 SKU: {target}",
        )
        return "Ascend950DT" if (match[2] or "").upper() == "DT" else "Ascend950"
    return target


def capabilities(tool, action):
    executable = shutil.which(tool)
    require(executable, f"NPUSim executable unavailable: {tool}")
    ref = receipt(executable)
    run = subprocess.run(
        [ref["path"], action, "--help"],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=30,
    )
    help_text = run.stdout + run.stderr
    require(run.returncode == 0, f"{action} --help failed: {help_text}")
    flags = sorted(set(re.findall(r"--[a-zA-Z][\w-]*", help_text)))
    try:
        version = metadata.version("cannsim")
    except metadata.PackageNotFoundError:
        version = None
    return {
        "tool": ref,
        "help": help_text,
        "flags": flags,
        "python_cannsim_version": version,
        "sqlite_version": sqlite3.sqlite_version,
    }


def simulation_env():
    env = os.environ.copy()
    for key in (
        "ASCEND_RT_VISIBLE_DEVICES",
        "ASCEND_VISIBLE_DEVICES",
        "ASCEND_DEVICE_ID",
        "CAMODEL_CALL_TYPE",
        "CAMODEL_CONFIG_PATH",
        "CANNSIM_HELPER_PER_CHIP_DB",
    ):
        env.pop(key, None)
    env["CAMODEL_SIM_RANK_SIZE"] = "1"
    return env


def dependencies(soc):
    home = os.environ.get("ASCEND_TOOLKIT_HOME")
    require(home, "load CANN set_env.sh to set ASCEND_TOOLKIT_HOME")
    root = Path(home) / "tools/simulator"
    model = root / MODEL_DIR.get(soc, soc) / "camodel"
    candidates = [
        os.environ.get(k) for k in ("CANNSIM_HELPER_LIB", "CANNSIM_HELPER_LIB_PATH")
    ]
    candidates += [root / "bin/libcannsim_helper.so", model / "libcannsim_helper.so"]
    helper = next((Path(p) for p in candidates if p and Path(p).is_file()), None)
    return {
        "camodel": str(model),
        "model_available": model.is_dir(),
        "helper": receipt(helper) if helper else None,
    }


SIMULATION_ENV_KEYS = (
    "ASCEND_HOME_PATH",
    "ASCEND_TOOLKIT_HOME",
    "CAMODEL_SIM_RANK_SIZE",
    "CANNSIM_COLLECT",
    "BIPROF_OPTS",
    "NPUSIM_TIMEOUT",
    "CANNSIM_HELPER_REGISTER_DELAY_MS",
)


def invoke(args, result, options, cwd):
    action = args.action
    info = capabilities(args.tool, action)
    result["capabilities"] = info
    flags = info["flags"]
    configured = "CANNSIM_COLLECT" in os.environ or os.environ.get("BIPROF_OPTS")
    ca_defaults = result.get("model") == "ca" and not configured
    if args.features is None and "--feature-list" in flags and ca_defaults:
        result["features"] = ""
        options.append("--feature-list=")
    elif args.features is not None:
        require("--feature-list" in flags, f"{action} does not support --feature-list")
        options.append("--feature-list=" + args.features)
    if action == "report" and args.object_file:
        require("--object-file" in flags, "report does not support --object-file")
    if action == "record":
        require("--chip" in flags, "cannot enforce --chip 1 with this NPUSim")
        options.extend(["--chip", "1"])
        if "--sim_mode" in flags:
            options.extend(["--sim_mode", args.model])
        elif args.model == "pv":
            require("--pv" in flags, "PV mode unsupported")
            options.append("--pv")
        if args.timeout is not None:
            require(
                "--timeout" in flags
                and math.isfinite(args.timeout)
                and args.timeout >= 0,
                "record requires native --timeout support and nonnegative seconds",
            )
            options.append(f"--timeout={args.timeout}")
        options.extend(["--", result["app"]])
    env = simulation_env()
    log = args.out / f"{action}.log"
    command = [info["tool"]["path"], action, *options]
    result.update(
        command=command,
        cwd=str(cwd),
        started_at=now(),
        environment={k: env.get(k) for k in SIMULATION_ENV_KEYS},
    )
    start = time.monotonic()
    code = run_capture(command, cwd, env, log)
    result.update(
        returncode=code, log=receipt(log), tool_elapsed_seconds=time.monotonic() - start
    )
    result["evidence"].append(result["log"])


def record(args, result):
    runner = args.runner[1:] if args.runner[:1] == ["--"] else args.runner
    cwd = args.cwd.resolve(strict=True)
    require(
        runner and cwd.is_dir() and args.case_id.strip(),
        "need case, cwd and runner argv after --",
    )
    executable = runner[0]
    if "/" in executable:
        executable = cwd / executable
    found = shutil.which(str(executable))
    require(
        found and not str(found).endswith(".o"),
        "expected executable application or interpreter",
    )
    exe = Path(found).absolute()
    runner = [str(exe), *runner[1:]]
    # Upstream changes cwd for a direct ELF. Use the command form if cwd must differ.
    with exe.open("rb") as stream:
        direct = stream.read(4) == b"\x7fELF" and exe.resolve().parent == cwd
    sim_soc = model_soc(args.soc)
    result.update(
        case_id=args.case_id,
        target_soc=args.soc,
        sim_soc=sim_soc,
        model=args.model,
        runner=runner,
        golden_marker=args.golden_marker,
        dependencies=dependencies(sim_soc),
    )
    if sim_soc in MODEL_DIR:
        require(
            result["dependencies"]["model_available"], f"missing CAModel for {sim_soc}"
        )
    require(result["dependencies"]["helper"], "missing libcannsim_helper.so")
    result["evidence"].append(receipt(exe))
    if args.identity:
        identity, ref = read_json_with_receipt(args.identity)
        require(
            isinstance(identity, dict)
            and identity.get("case_id", args.case_id) == args.case_id,
            "runner identity case mismatch",
        )
        result["identity"] = ref
        result["evidence"].append(ref)
        result["evidence"].extend(
            check_receipt(item) for item in identity.get("evidence", [])
        )
    options = ["-s", sim_soc, "-n", args.cores, "-o", str(args.out / "raw")]
    if direct:
        result["app"] = str(exe)
        options.append("--user-option=" + shlex.join(runner[1:]))
    else:
        result["app"] = shlex.join(["env", *runner])
    invoke(args, result, options, cwd)
    archives = list((args.out / "raw").glob("npusim_*/record"))
    require(len(archives) == 1, "expected one new NPUSim archive, see record.log")
    root = archives[0]
    result["collection_root"] = str(root)
    for path in (
        root.parent / "npusim.log",
        root / "cannsim_helper.log",
        root / ".soc-version",
    ):
        if path.is_file():
            result["evidence"].append(receipt(path))
    entries = inventory(root)
    result["launches"] = list(entries.values())
    result["evidence"].extend(receipt(root / name) for name in entries)
    require(result["returncode"] == 0, "record failed, see record.log")
    require(
        args.model == "pv"
        or any(it["executed_instructions"] for it in entries.values()),
        "record produced no executed instructions, inspect cannsim_helper.log and core selection",
    )
    if args.golden_marker:
        with (root.parent / "npusim.log").open(errors="replace") as log:
            require(
                any(line.strip() == args.golden_marker for line in log),
                "golden marker missing",
            )


def report(args, result):
    capture, root = read_capture(args.record)
    if capture:
        result["capture"] = receipt(
            args.record
            if args.record.is_file()
            else args.record / "record-receipt.json"
        )
        for k, value in (
            ("case_id", args.case_id),
            ("target_soc", args.soc),
            ("model", args.model),
        ):
            require(value is None or value == capture[k], f"{k} differs from capture")
    case = capture.get("case_id", args.case_id)
    target = capture.get("target_soc", args.soc)
    model = capture.get("model", args.model)
    require(
        case and case.strip() and model and target,
        "provide --case-id, --soc and --model for import",
    )
    result.update(
        case_id=case,
        target_soc=target,
        sim_soc=model_soc(target),
        model=model,
        collection_root=str(root) if root else None,
        selected=args.select,
        basis=args.basis,
        existing_report=bool(args.existing_report),
    )
    if args.golden:
        result["golden"] = receipt(args.golden)
    if root:
        entries = inventory(root)
        require(
            model == "pv" or args.select, "choose target DB basename(s) with --select"
        )
        require(
            all(name in entries for name in args.select), "unknown target DB basename"
        )
        if capture:
            require(
                set(args.select) <= {entry["file"] for entry in capture["launches"]},
                "target DB was not in the original capture",
            )
        if model == "ca":
            recorded = core_ids(capture.get("cores", "unknown"))
            reported = core_ids(args.cores)
            require(
                recorded is None or (reported is not None and reported <= recorded),
                "reported cores exceed recorded cores",
            )
    if model == "pv":
        require(
            capture
            and not args.existing_report
            and not args.select
            and not args.object_file
            and args.features is None,
            "PV uses a functional record receipt only",
        )
        return
    if args.existing_report:
        require(
            args.features is None and not args.object_file,
            "offline import cannot change analysis options",
        )
        require(
            args.existing_report.is_dir(),
            "expected an existing NPUSim report directory",
        )
        result["report_root"] = str(args.existing_report.resolve(strict=True))
        return
    require(root, "report needs --record or --existing-report")
    work = args.out / "selected_record"
    result["evidence"].extend(copy_selection(root, args.select, work, entries))
    if (root / "aicore_objects").is_dir() and not args.object_file:
        objects = root / "aicore_objects"
        require(
            not objects.is_symlink() and not (objects / ".incomplete").exists(),
            "unusable AI Core object archive",
        )
        for path in sorted(objects.glob("*.o")):
            require(not path.is_symlink(), "unexpected AI Core object link")
            result["evidence"].append(receipt(path))
            (work / objects.name).mkdir(exist_ok=True)
            shutil.copyfile(path, work / objects.name / path.name)
    result["report_root"] = str(args.out / "report")
    options = ["-e", str(work), "-n", args.cores, "-o", result["report_root"]]
    if args.object_file:
        result["evidence"].append(receipt(args.object_file))
        options.extend(["--object-file", str(args.object_file.resolve())])
    invoke(args, result, options, args.out)
    for ref in result["evidence"]:
        check_receipt(ref)
    require(result["returncode"] == 0, "NPUSim report failed, see report.log")


def parser():
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    actions = cli.add_subparsers(dest="action", required=True)
    view = actions.add_parser(
        "inspect",
        help="probe installed CLI or inspect an existing single-chip record offline",
    )
    take = actions.add_parser(
        "record",
        help="record a single application launch sequence, without auto-report",
    )
    rep = actions.add_parser(
        "report",
        help="analyze selected DB copies or import an existing NPUSim report offline",
    )
    for sub in (view, take, rep):
        sub.add_argument("--workload", choices=("simt", "vector", "cube", "mix"))
        sub.add_argument("--size", choices=("micro", "small", "large"))
        sub.add_argument(
            "--tool", default="npusim", help="path to the selected NPUSim CLI"
        )
        sub.add_argument(
            "--soc",
            required=sub == take,
            help="target SKU, e.g. Ascend950PR_957b or Ascend950DT",
        )
    for sub in (view, rep):
        sub.add_argument(
            "--record",
            type=Path,
            help="record receipt, capture directory, NPUSim archive or record/",
        )
    for sub in (take, rep):
        sub.add_argument("--case-id", required=sub == take)
        sub.add_argument(
            "--model", choices=("ca", "pv"), default="ca" if sub == take else None
        )
        sub.add_argument(
            "--cores", default="0", help="logged/reported AI cores (0, 0-2,5 or all)"
        )
        sub.add_argument(
            "--features", help="exact upstream feature list, empty string for base only"
        )
        sub.add_argument(
            "--out", type=Path, required=True, help="fresh output directory"
        )
    take.add_argument("--timeout", type=float, help="native record timeout in seconds")
    take.add_argument("--cwd", type=Path, default=Path.cwd())
    take.add_argument(
        "--identity",
        type=Path,
        help="input, tiling and build identity JSON with optional evidence receipts",
    )
    take.add_argument(
        "--golden-marker", help="exact successful verification line in npusim.log"
    )
    take.add_argument(
        "runner", nargs=argparse.REMAINDER, help="-- executable [arg ...]"
    )
    rep.add_argument(
        "--select",
        action="append",
        default=[],
        help="exact target DB basename, repeat in launch order",
    )
    rep.add_argument("--basis", help="why these launches match the case")
    rep.add_argument(
        "--object-file", type=Path, help="matching device ELF for source correlation"
    )
    rep.add_argument(
        "--golden", type=Path, help="JSON with case_id, status and evidence receipts"
    )
    rep.add_argument(
        "--existing-report",
        type=Path,
        help="import a report directory without running NPUSim",
    )
    return cli


ERRORS = (
    OSError,
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
    sqlite3.Error,
    subprocess.TimeoutExpired,
)


FAILURE_CATEGORIES = (
    "timeout",
    "no executed instructions",
    "golden",
    "unsupported",
    "model",
    "helper",
)


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.action == "inspect":
            if args.record:
                _, root = read_capture(args.record)
                info = {
                    "collection_root": str(root),
                    "launches": list(inventory(root).values()),
                }
            else:
                info = {
                    name: capabilities(args.tool, name) for name in ("record", "report")
                }
                if args.soc:
                    info["dependencies"] = dependencies(model_soc(args.soc))
                    info["recent"] = {
                        k: capture_history.recent(
                            tool="npusim",
                            operation=k,
                            soc=model_soc(args.soc),
                            workload=args.workload,
                            size=args.size,
                            fingerprint=capture_history.capability_fingerprint(info[k]),
                        )[-6:]
                        for k in ("record", "report")
                    }
            emit_json(info, ensure_ascii=False)
            return 0
        args.out = args.out.resolve()
        if args.action == "report":
            for path in (args.record, args.existing_report):
                if path:
                    base = path.resolve() if path.is_dir() else path.resolve().parent
                    require(
                        not args.out.is_relative_to(base),
                        "report outside the original capture",
                    )
        args.out.mkdir(parents=True, exist_ok=False)
        path = args.out / f"{args.action}-receipt.json"
        result = {
            "schema_version": 1,
            "provider": "npusim",
            "source": "Simulation",
            "kind": "npusim_" + args.action,
            "features": args.features,
            "cores": args.cores,
            "status": "ok",
            "evidence": [],
        }
        try:
            cores = core_ids(args.cores)
            require(args.cores == "all" or cores, "invalid AI core range")
            (record if args.action == "record" else report)(args, result)
        except ERRORS as error:
            result.update(status="failed", reason=str(error))
        with path.open("x", encoding="utf-8") as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
        summary = {
            k: result[k] for k in ("status", "collection_root", "reason") if k in result
        }
        summary["receipt"] = str(path)
        if args.action == "report" and (
            result["status"] == "ok" or result.get("returncode")
        ):
            try:
                data = build_report(path)
                write_report_files(args.out, data, markdown(data))
                summary.update(
                    status=data["status"], report=str(args.out / "profile-report.json")
                )
            except ERRORS as error:
                summary.update(status="failed", reason=str(error))
                with (args.out / "validation-error.json").open("x") as stream:
                    json.dump(summary, stream, ensure_ascii=False)
        reason = summary.get("reason", "").lower()
        category = next(
            (word for word in FAILURE_CATEGORIES if word in reason),
            "other",
        )
        capture_history.remember(
            "npusim",
            args.action,
            result.get("tool_elapsed_seconds"),
            summary["status"],
            soc=result.get("sim_soc"),
            version=result.get("capabilities", {}).get("python_cannsim_version"),
            model=result.get("model"),
            cores=args.cores,
            features=result.get("features"),
            workload=args.workload,
            size=args.size,
            fingerprint=capture_history.capability_fingerprint(
                result.get("capabilities", {})
            ),
            failure=category.replace(" ", "_") if reason else None,
        )
        emit_json(summary, ensure_ascii=False)
        return 0 if summary["status"] in {"ok", "diagnostic_valid"} else 2
    except ERRORS as error:
        emit_json({"status": "failed", "reason": str(error)}, ensure_ascii=False)
        return 2


if __name__ == "__main__":
    sys.exit(main())
