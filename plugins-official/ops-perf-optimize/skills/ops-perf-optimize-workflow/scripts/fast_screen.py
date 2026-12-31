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

"""Screen one candidate in one Python process. Never publish formal samples."""

from __future__ import annotations

import argparse
from contextlib import contextmanager, ExitStack
import json
import os
from pathlib import Path
import runpy
import sys
import time

from cli_output import atomic_json, emit
from fast_screen_cache import Inputs, offline_build
from workflow_backend import validate_backend

sys.path.insert(
    0, str(Path(__file__).resolve().parents[2] / "ops-profiling-report/scripts")
)
import device_context
import device_lease
from report_common import positive, read_json_with_receipt, require
from report_contract import reduce_samples


@contextmanager
def timed(report, phase):
    start = time.monotonic()
    try:
        yield
    finally:
        report["timing"][phase + "_seconds"] = time.monotonic() - start


@contextmanager
def queued_lease(device, log, timeout, report):
    with ExitStack() as stack:
        with timed(report, "device_wait"):
            stack.enter_context(device_lease.wait_for_lease(device, log, timeout))
        yield


def validate(plan):
    require(isinstance(plan, dict) and "backend" in plan, "missing backend")
    validate_backend(plan)
    for key in ("application_device", "physical_device"):
        device_context.index(plan.get(key), key)
    cases = plan.get("cases")
    require(
        isinstance(cases, list)
        and cases
        and all(isinstance(case, str) and case.strip() for case in cases)
        and len(set(cases)) == len(cases),
        "expected unique case IDs",
    )
    hardware = plan.get("hardware")
    require(
        isinstance(hardware, dict)
        and all(
            isinstance(hardware.get(key), str) and hardware[key].strip()
            for key in ("soc", "arch")
        ),
        "hardware.soc and hardware.arch required",
    )
    require(isinstance(plan.get("parameters"), dict), "compile parameters required")


def batch(session, inputs, targets, repeats, report):
    plan = inputs.plan
    samples = {case: [] for case in plan["cases"]}

    def check_identity(case):
        inputs.verify()
        actual = session.identity(case)
        require(
            type(actual.get("application_device")) is int
            and actual
            == {
                "application_device": plan["application_device"],
                "hardware": plan["hardware"],
                "loaded_artifacts": targets[case],
            },
            f"loaded identity mismatch: {case}",
        )

    with timed(report, "check"):
        for case in samples:
            check_identity(case)
            require(session.check(case) is True, f"golden check failed: {case}")
            check_identity(case)
            report["checked"].append(case)
    with timed(report, "measure"):
        for _ in range(repeats):
            for case in samples:
                check_identity(case)
                value = session.measure(case)
                check_identity(case)
                require(positive(value), f"invalid screening time: {case}")
                samples[case].append(value)
    return samples


def _prepare_screen(args, report):
    with timed(report, "fingerprint"):
        plan, report["plan"] = read_json_with_receipt(args.plan)
        validate(plan)
        # Resolve the same packages for the cache key and for runner imports.
        sys.path.insert(0, str(Path(plan["runner"]).parent))
        inputs = Inputs(plan, report["plan"])
    with timed(report, "offline"):
        adapter = runpy.run_path(plan["runner"])
        root, targets = offline_build(
            inputs, adapter["build"], args.cache, args.clean, report
        )
    return plan, inputs, adapter, root, targets


def _probe_screen(plan, report):
    with timed(report, "probe"):
        binding = device_context.probe(plan["application_device"], dict(os.environ))
        require(
            binding["physical_device"] == plan["physical_device"]
            and binding["application_device"] == plan["application_device"],
            "runtime mapping differs from authorized physical device",
        )
        report["device_binding"] = binding
    return binding


def _run_loaded_screen(args, report, plan, inputs, adapter, root, targets, prepared, binding):
    with _loaded_session(args, report, plan, inputs, adapter, root, prepared, binding) as session:
        return batch(session, inputs, targets, args.repeat, report)


@contextmanager
def _loaded_session(args, report, plan, inputs, adapter, root, prepared, binding):
    with queued_lease(
        binding["physical_device"], args.out / "device.jsonl", args.wait_seconds, report
    ):
        session = _load_session(report, plan, inputs, adapter, root, prepared, binding)
        try:
            yield session
        finally:
            with timed(report, "close"):
                session.close()


def _load_session(report, plan, inputs, adapter, root, prepared, binding):
    with timed(report, "device"):
        with timed(report, "load"):
            require(
                device_context.probe(plan["application_device"], dict(os.environ))
                == binding,
                "runtime device changed while waiting",
            )
            inputs.verify()
            return adapter["load"](plan, root, prepared)


def _write_screen_summary(report, inputs, samples):
    with timed(report, "summary"):
        inputs.verify()
        report["cases"] = [
            dict(case_id=case, samples_us=values, median_us=reduce_samples(values))
            for case, values in samples.items()
        ]


def execute(args, report):
    plan, inputs, adapter, root, targets = _prepare_screen(args, report)
    if args.prepare_only:
        report["status"] = "prepared"
        return
    with timed(report, "prepare"):
        prepared = adapter["prepare"](plan, root) if "prepare" in adapter else None
        inputs.verify()
    binding = _probe_screen(plan, report)
    samples = _run_loaded_screen(
        args, report, plan, inputs, adapter, root, targets, prepared, binding
    )
    _write_screen_summary(report, inputs, samples)
    report["status"] = "screening_only"


def _parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument(
        "--out", type=Path, required=True, help="new screening directory"
    )
    parser.add_argument(
        "--clean", action="store_true", help="build in a fresh generation"
    )
    parser.add_argument(
        "--prepare-only", action="store_true", help="offline build only"
    )
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--wait-seconds", type=int, default=300)
    return parser


def _prepare_args(parser):
    args = parser.parse_args()
    if args.repeat < 1 or args.wait_seconds < 0:
        parser.error("repeat must be positive and wait-seconds nonnegative")
    args.out = args.out.resolve()
    args.cache = args.cache.resolve()
    return args


def _new_report(args, parser):
    try:
        args.out.mkdir(parents=True, exist_ok=False)
    except OSError as error:
        parser.error(str(error))
    return dict(
        schema_version=1,
        kind="fast_screen",
        screening_only=True,
        performance_eligible=False,
        status="failed",
        pid=os.getpid(),
        checked=[],
        timing={},
    )


def main():
    parser = _parser()
    args = _prepare_args(parser)
    report = _new_report(args, parser)
    previous = sys.pycache_prefix, sys.dont_write_bytecode, sys.path[:]
    try:
        # A new prefix also prevents imports from reading stale timestamp-based pyc.
        sys.pycache_prefix = str(args.out / "pycache")
        sys.dont_write_bytecode = True
        with timed(report, "wall"):
            execute(args, report)
    except (Exception, SystemExit) as error:
        report["error"] = f"{type(error).__name__}: {error}"
    finally:
        sys.pycache_prefix, sys.dont_write_bytecode, sys.path[:] = previous
        path = args.out / "screening.json"
        atomic_json(path, report)
        emit(
            json.dumps(
                dict(
                    status=report["status"], report=str(path), error=report.get("error")
                )
            )
        )
    return 2 if report["status"] == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
