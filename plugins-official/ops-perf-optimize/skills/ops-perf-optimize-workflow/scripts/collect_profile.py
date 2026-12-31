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

"""Execute a registered independent-capture plan; preserve every attempt."""

from __future__ import annotations

import argparse
import csv
import fcntl
import json
import os
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path

from receipts import check_receipt, read, receipt
from profile_evidence import (
    require,
    timestamp,
    validate_plan,
    measurement_standard,
)
import report_contract
from report_common import account, operation, timed


def now():
    return datetime.now(timezone.utc).isoformat()


def atomic(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False))
    temp.replace(path)


def sample_value(attempt, identity, plan):
    require(
        attempt.get("schema_version") == 1
        and attempt.get("status") == "valid"
        and attempt.get("returncode") == 0
        and all(
            attempt.get(key) == plan[key]
            for key in ("protocol", "physical_device", "logical_device", "environment")
        )
        and attempt["command"][0] == plan["tool"]["path"],
        "capture identity/protocol mismatch",
    )
    require(
        timestamp(attempt["started_at"]) <= timestamp(attempt["ended_at"]),
        "invalid capture time",
    )
    report_contract.check_command(attempt["command"], identity, plan)
    for key in ("run_log", "archive", "import_log", "summary"):
        check_receipt(attempt[key])
    return report_contract.publication_sample(
        attempt,
        Path(attempt["archive"]["path"]),
        Path(attempt["summary"]["path"]),
        Path(attempt["run_log"]["path"]).read_text(errors="replace"),
        Path(attempt["import_log"]["path"]).read_text(errors="replace"),
        plan,
    )


def sample_count(plan, variant):
    """The order includes reused samples and any extra samples for this side."""
    return sum(slot["variant"] == variant for slot in plan["order"])


def reused_samples(plan):
    reuse = plan.get("reuse", {})
    require(
        isinstance(reuse, dict) and set(reuse) <= set(plan["identities"]),
        "invalid reuse variants",
    )
    samples = {}
    for variant, source in reuse.items():
        collection = read(check_receipt(source["collection"])["path"])
        previous = read(check_receipt(collection["plan"])["path"])
        require(
            collection.get("schema_version") == 1
            and collection.get("kind") == previous.get("kind") == plan["kind"]
            and previous["identities"][source["variant"]] == plan["identities"][variant]
            and all(
                previous.get(key) == plan.get(key)
                for key in (
                    "effect_case_id",
                    "soc",
                    "physical_device",
                    "logical_device",
                    "device_binding",
                    "tool",
                    "protocol",
                    "environment",
                    "snapshot",
                    "precision_policy",
                )
            )
            and previous.get("frequency_policy", "rated")
            == plan.get("frequency_policy", "rated")
            and previous.get("rated_frequency_mhz") == plan.get("rated_frequency_mhz"),
            "reused measurement identity/conditions differ",
        )
        rows = [
            row for row in collection["samples"] if row["variant"] == source["variant"]
        ]
        # Reuse the entire old side as a prefix, never a handpicked subset.
        count = sample_count(previous, source["variant"])
        require(
            previous["samples_per_variant"] <= count <= sample_count(plan, variant)
            and sorted(row["sample_index"] for row in rows) == list(range(count)),
            "reuse requires the complete side's samples",
        )
        for row in rows:
            attempts = row["attempts"]
            require(attempts, "reused sample has no attempts")
            for index, ref in enumerate(attempts):
                attempt = read(check_receipt(ref)["path"])
                require(
                    attempt["sample_index"] == row["sample_index"],
                    "reused sample index differs",
                )
                if index < len(attempts) - 1:
                    require(
                        attempt.get("status") == "failed",
                        "attempt follows a published capture",
                    )
                    log = Path(check_receipt(attempt["run_log"])["path"]).read_text(
                        errors="replace"
                    )
                    report_contract.validate_failure(attempt, log, previous)
            # Version names belong to the collection; the frozen execution
            # identity must match even after candidate -> baseline promotions.
            value, pid = sample_value(
                {**attempt, "variant": source["variant"]},
                previous["identities"][source["variant"]],
                previous,
            )
            samples[variant, row["sample_index"]] = (
                {"attempts": attempts, "reused_from": source},
                value,
                pid,
            )
    return samples


def prepare_reuse(plan_path, source, destination):
    """Before registration, bind a matching full reference side, never selected rows."""
    plan = validate_plan(plan_path)
    measurement_standard(plan)
    key = plan["baseline_variant"]
    require(key not in plan.get("reuse", {}), "reference already bound")
    collection = read(source)
    previous = read(check_receipt(collection["plan"])["path"])
    candidates = [
        v
        for v, identity in previous["identities"].items()
        if identity == plan["identities"][key]
    ]
    require(len(candidates) == 1, "expected one identical reference")
    plan.setdefault("reuse", {})[key] = {
        "collection": receipt(source),
        "variant": candidates[0],
    }
    # Validate the original captures as well as the match. The collector will
    # check these receipts again before acquiring a device.
    samples = reused_samples(plan)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("x", encoding="utf-8") as stream:
        json.dump(plan, stream, ensure_ascii=False, indent=2, allow_nan=False)
    return {"plan": str(destination.resolve()), "reused_count": len(samples)}


def collect(
    plan_path, registration_path, output, report_context=None, *, wait_seconds=0
):
    with operation() as totals:
        try:
            _collect(
                plan_path,
                registration_path,
                output,
                report_context,
                totals,
                wait_seconds,
            )
        except (OSError, ValueError, KeyError) as error:
            error.timing = totals
            raise
    print(
        json.dumps(
            {
                "status": "complete",
                "collection": str(Path(output).resolve() / "collection.json"),
                "timing": totals,
            }
        )
    )
    return totals


def _bind_collection(output, plan_path, registration_path):
    binding = {
        "plan": receipt(plan_path),
        "registration": receipt(registration_path),
    }
    binding_path = output / "collection-binding.json"
    if binding_path.exists():
        require(
            read(binding_path) == binding,
            "collection belongs to another plan or registration",
        )
    else:
        require(
            not any(output.glob("sample-*/attempt-*")),
            "existing attempts have no plan binding; audit before resuming",
        )
        atomic(binding_path, binding)
    return binding["plan"]


def _recover(plan, identity, directory, attempt):
    attempt_path = directory / "attempt.json"
    check_receipt(plan["tool"])
    recovery = directory / f"recovery-{len(attempt.get('recovery_history', [])):02d}"
    recovery.mkdir()
    atomic(recovery / "attempt.json", attempt)
    history = [
        *attempt.get("recovery_history", []),
        receipt(recovery / "attempt.json"),
    ]
    with timed("parse_seconds"):
        attempt = report_contract.recover_attempt(plan, identity, attempt, recovery)
    attempt["recovery_history"] = history
    atomic(attempt_path, attempt)
    return attempt


def _resume(folder, slot, plan, reuse):
    attempts = []
    complete = None
    identity = plan["identities"][slot["variant"]]
    for directory in sorted(folder.glob("attempt-*")):
        require(reuse is None, "reused slot also has local captures")
        attempt_path = directory / "attempt.json"
        require(
            attempt_path.is_file(),
            f"retain/audit interrupted attempt before resuming: {directory}",
        )
        attempt = read(attempt_path)
        require(not complete, "attempt exists after a successful capture")
        require(
            {k: attempt.get(k) for k in slot} == slot,
            "existing attempt belongs to another slot",
        )
        check_receipt(attempt["run_log"])
        if attempt.get("status") == "needs_review":
            attempt = _recover(plan, identity, directory, attempt)
        if attempt.get("status") == "valid":
            complete = attempt
        else:
            require(
                attempt.get("status") == "failed" and not attempt.get("archive"),
                f"published/ambiguous capture needs review, not resampling: {directory}",
            )
            report_contract.validate_failure(
                attempt, Path(attempt["run_log"]["path"]).read_text(), plan
            )
        attempts.append(receipt(attempt_path))
    return attempts, complete


def _capture(plan, slot, folder, attempts, report_context):
    identity = plan["identities"][slot["variant"]]
    attempt_dir = folder / f"attempt-{len(attempts):02d}"
    attempt_dir.mkdir()
    try:
        attempt = report_contract.collect_attempt(
            plan, identity, slot, attempt_dir, report_context
        )
    except BaseException:
        # Pure preflight can fail before creating evidence. Preserve
        # any partial files, but do not let an empty directory block retry.
        try:
            attempt_dir.rmdir()
        except OSError:
            pass
        raise
    atomic(attempt_dir / "attempt.json", attempt)
    attempts.append(receipt(attempt_dir / "attempt.json"))
    require(
        attempt["status"] == "valid",
        f"retained {attempt['status']} attempt: {attempt_dir}; inspect before resuming",
    )
    return attempt


def _publish(output, plan, plan_receipt, statistic, rows, values, totals, start):
    import time

    collection = output / "collection.json"
    payload = dict(
        schema_version=1,
        kind=plan["kind"],
        plan=plan_receipt,
        statistic=statistic,
        samples=rows,
    )
    old = read(collection) if collection.exists() else {}
    if any(old.get(k) != v for k, v in payload.items()):
        # Unchanged offline reads must not alter a registered collection's SHA.
        atomic(
            collection,
            {
                **payload,
                "timing": {**totals, "wall_seconds": time.monotonic() - start},
            },
        )
    outputs = {plan["baseline_variant"]: "baseline.csv"}
    if "candidate_variant" in plan:
        outputs[plan["candidate_variant"]] = "candidate.csv"
    for variant, name in outputs.items():
        require(
            len(values[variant]) == sample_count(plan, variant),
            "missing independent captures",
        )
        with (output / name).open("w") as stream:
            writer = csv.writer(stream)
            writer.writerow(["case_id", "total_us"])
            writer.writerow(
                [
                    plan["effect_case_id"],
                    report_contract.reduce_samples(values[variant], statistic),
                ]
            )


def _validate_environment(plan):
    for key, value in plan["environment"].items():
        require(os.environ.get(key) == value, f"frozen environment changed: {key}")


def _collect_slot(
    plan, slot, folder, reuse, state, report_context, wait_seconds, registered_at
):
    attempts, complete = _resume(folder, slot, plan, reuse)
    if complete is not None or reuse is not None:
        account(reused_count=1)
    else:
        _validate_environment(plan)
        if attempts:
            account(retry_count=1)
        if not state["leased"] and "physical_device" in plan:
            from device_lease import wait_for_lease

            state["stack"].enter_context(
                wait_for_lease(
                    plan["physical_device"], state["output"] / "device.jsonl", wait_seconds
                )
            )
            if wait_seconds:
                require(
                    receipt(state["plan_path"]) == state["plan_receipt"],
                    "plan changed while queued",
                )
                validate_plan(state["plan_path"])
            state["leased"] = True
        complete = _capture(plan, slot, folder, attempts, report_context)
    if reuse is None:
        require(
            timestamp(complete["started_at"]) >= registered_at,
            "capture predates registration",
        )
        with timed("parse_seconds"):
            value, pid = sample_value(
                complete, plan["identities"][slot["variant"]], plan
            )
        row = {"attempts": attempts}
    else:
        row, value, pid = reuse
    return row, value, pid


def _collect(
    plan_path, registration_path, output, report_context, totals, wait_seconds
):
    import time

    start = time.monotonic()
    plan_path, output = Path(plan_path).resolve(), Path(output).resolve()
    plan = validate_plan(plan_path)
    statistic = measurement_standard(plan)["statistic"]
    report_context = report_context or plan.get("report_context")
    registration = read(registration_path)
    require(receipt(plan_path) in registration.get("artifacts", []), "register this plan before collecting")
    registered_at = timestamp(registration["issued_at"])
    require(registered_at < timestamp(now()), "registration is not in the past")
    account(prepare_seconds=time.monotonic() - start)
    with timed("parse_seconds"):
        reused = reused_samples(plan)
    output.mkdir(parents=True, exist_ok=True)
    rows, values = [], {v: [] for v in plan["identities"]}
    pids = set()
    with (output / ".collector.lock").open("a") as lock, ExitStack() as stack:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        plan_receipt = _bind_collection(output, plan_path, registration_path)
        state = {
            "leased": False,
            "stack": stack,
            "output": output,
            "plan_path": plan_path,
            "plan_receipt": plan_receipt,
        }
        for slot in plan["order"]:
            folder = output / f"sample-{slot['slot']:02d}"
            folder.mkdir(exist_ok=True)
            reuse = reused.get((slot["variant"], slot["sample_index"]))
            row, value, pid = _collect_slot(
                plan, slot, folder, reuse, state, report_context, wait_seconds, registered_at
            )
            require(pid not in pids, "replay is not an independent process sample")
            pids.add(pid)
            values[slot["variant"]].append(value)
            rows.append({**slot, **row})
            atomic(
                output / "collection.partial.json",
                {"schema_version": 1, "kind": plan["kind"], "plan": plan_receipt, "samples": rows},
            )
            print(now(), "complete", slot, "us", value, flush=True)
        stack.close()
        require(receipt(plan_path) == plan_receipt, "capture plan changed")
        _publish(output, plan, plan_receipt, statistic, rows, values, totals, start)


def calibration(baseline, probe):
    """Compare representative measurements of the same build, not candidate speedups."""
    from summarize_performance_effects import load_performance

    _, frozen = load_performance(baseline)
    _, live = load_performance(probe)
    require(live.keys() <= frozen.keys(), "calibration contains unknown cases")
    return {
        "tested": len(live),
        "total": len(frozen),
        "drift": [
            {
                "case_id": key,
                "baseline_us": frozen[key],
                "probe_us": value,
                "delta_us": value - frozen[key],
                "delta_percent": 100 * (value - frozen[key]) / frozen[key],
            }
            for key, value in live.items()
        ],
    }


def _parser():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan", type=Path)
    mode.add_argument(
        "--calibrate", nargs=2, type=Path, metavar=("BASE_CSV", "PROBE_CSV")
    )
    parser.add_argument("--registration", type=Path)
    parser.add_argument(
        "--wait-seconds", type=int, default=0, help="device queue timeout"
    )
    parser.add_argument(
        "--reuse-from",
        type=Path,
        help="match a previous collection against a draft --plan and write an unregistered plan to --out",
    )
    parser.add_argument("--out", type=Path)
    parser.add_argument(
        "--report-context",
        type=Path,
        help="optional context returned by the report entry",
    )
    return parser


def _dispatch(args, parser):
    if args.reuse_from:
        if not args.plan or not args.out:
            parser.error("--reuse-from requires a draft --plan and a new --out only")
        if args.registration or args.report_context:
            parser.error("--reuse-from requires a draft --plan and a new --out only")
        print(json.dumps(prepare_reuse(args.plan, args.reuse_from, args.out)))
        return 0
    if args.calibrate:
        print(json.dumps(calibration(*args.calibrate), ensure_ascii=False))
        return 0
    if not args.registration or not args.out:
        parser.error("collection requires --registration and --out")
    if args.wait_seconds < 0:
        parser.error("--wait-seconds must be nonnegative")
    collect(
        args.plan,
        args.registration,
        args.out,
        args.report_context,
        wait_seconds=args.wait_seconds,
    )
    return 0


def main():
    parser = _parser()
    args = parser.parse_args()
    try:
        return _dispatch(args, parser)
    except (OSError, ValueError, KeyError) as error:
        print(
            json.dumps(
                {
                    "status": "incomplete",
                    "reason": str(error),
                    "timing": getattr(error, "timing", {}),
                },
                ensure_ascii=False,
            )
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
