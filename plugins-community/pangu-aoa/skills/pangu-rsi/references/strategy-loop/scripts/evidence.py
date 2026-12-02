# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Read controller-owned CannBench receipts. Paths are relative to the operator ledger."""

import hashlib
import json
import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import NamedTuple


def digest(path):
    with path.open("rb") as stream:
        h = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            h.update(chunk)
        return h.hexdigest()


def checked(root, ref):
    path = root / ref["path"]
    if digest(path) != ref["sha256"]:
        raise ValueError(f"changed evidence: {path}")
    return path


def physical_board(value):
    if type(value) is not int or value < 0:
        raise ValueError("physical NPU must be a nonnegative integer")
    return value


def device_assignment(device):
    board = physical_board(device["board"])
    leases = Path(device["lease_directory"])
    if not leases.is_absolute():
        raise ValueError("use the absolute machine-wide NPU lease directory")
    return board, leases


AOA_FAST = "aoa-fast-perf"


def aoa_benchmark(config):
    if not isinstance(config, dict):
        raise ValueError(
            "freeze the AOA benchmark mode, absolute checkout path, and full revision"
        )
    if config.get("mode") != AOA_FAST:
        raise ValueError(
            "freeze the AOA benchmark mode, absolute checkout path, and full revision"
        )
    if not Path(config.get("root", "")).is_absolute():
        raise ValueError(
            "freeze the AOA benchmark mode, absolute checkout path, and full revision"
        )
    if not re.fullmatch(r"[0-9a-f]{40}", config.get("revision", "")):
        raise ValueError(
            "freeze the AOA benchmark mode, absolute checkout path, and full revision"
        )
    return config


class Run(NamedTuple):
    score: Decimal
    cases: frozenset
    wheel: str
    conditions: tuple
    environment: tuple
    timestamp: datetime
    case_times: dict
    protocol: str


def report_data(root, ref, operator):
    return evaluation_report(root, ref, operator, "final")


def evaluation_report(root, ref, operator, stage):
    receipt = json.loads(checked(root, ref).read_text())
    report = checked(root, receipt["report"])
    d = json.loads(report.read_text(), parse_float=Decimal)
    if (
        d["result_stage"] != stage
        or d["contains_performance"] is not (stage == "final")
        or len(d["operators"]) != 1
    ):
        raise ValueError(f"expected a single-operator {stage} report")
    op = d["operators"][0]
    if op["rel_path"] != operator:
        raise ValueError("receipt identifies a different operator")
    return receipt, report, d, op


def positive(value):
    if value is None:
        return False
    number = Decimal(str(value))
    return number.is_finite() and number > 0


class ReportEnvironment(NamedTuple):
    tasks_version: str
    framework_version: str
    perf_metric: str
    score_weight_profile: str
    npu: str
    cann: str


def report_environment(report):
    env = report["setup_info"]["environment"]
    return ReportEnvironment(
        report["tasks_version"],
        report["framework_version"],
        report["perf_metric"],
        report["score_weight_profile"],
        str(env["npu"]),
        str(env["cann"]),
    )


def admitted_device(root, receipt, assigned, phase):
    board = physical_board(receipt["board"])
    if assigned:
        ref = receipt.get("device_lease")
        if not ref:
            raise ValueError(f"missing this session's {phase} lease")
        if checked(root, ref).resolve().parent != root.resolve():
            raise ValueError(f"missing this session's {phase} lease")
        lease = json.loads(checked(root, ref).read_text())
        if lease["phase"] != phase:
            raise ValueError(f"wrong {phase} lease for this session")
        if board != device_assignment(assigned)[0]:
            raise ValueError(f"wrong {phase} lease for this session")
        if physical_board(lease["board"]) != board:
            raise ValueError(f"wrong {phase} lease for this session")
        if lease["root"] != str(root.resolve()):
            raise ValueError(f"wrong {phase} lease for this session")
    return board


def passed_ids(op, report):
    cases = op["cases"]
    ids = frozenset(c["case_id"] for c in cases)
    if not ids or len(ids) != len(cases):
        raise ValueError("incomplete or incorrect report")
    if op["total_cases"] != len(ids) or op["passed_cases"] != len(ids):
        raise ValueError("incomplete or incorrect report")
    if any(c["status"] != "success" for c in cases):
        raise ValueError("incomplete or incorrect report")
    if report["summary"].get("failed_cases", 0) != 0:
        raise ValueError("incomplete or incorrect report")
    if report["summary"].get("reference_invalid_cases", 0) != 0:
        raise ValueError("incomplete or incorrect report")
    return ids


def binary_rows(report, receipt):
    binary = report.parent.parent / "binary.sha256"
    rows = [line.split(maxsplit=1) for line in binary.read_text().splitlines()]
    if digest(binary) != receipt["binary_sha256"]:
        raise ValueError("missing measured wheel/library identity")
    if len(rows) < 2:
        raise ValueError("missing measured wheel/library identity")
    return rows


def aoa_correctness(root, ref, ledger, wheel):
    receipt, report, data, op = evaluation_report(
        root, ref, ledger["operator"], "correctness"
    )
    admitted_device(root, receipt, ledger["device"], "correctness")
    if receipt.get("benchmark") != ledger["benchmark"]:
        raise ValueError(
            "correctness must pass the full suite on the same wheel and benchmark"
        )
    if receipt.get("seed") != 0:
        raise ValueError(
            "correctness must pass the full suite on the same wheel and benchmark"
        )
    if passed_ids(op, data) != frozenset(ledger["case_ids"]):
        raise ValueError(
            "correctness must pass the full suite on the same wheel and benchmark"
        )
    if binary_rows(report, receipt)[0][0] != wheel:
        raise ValueError(
            "correctness must pass the full suite on the same wheel and benchmark"
        )
    return report_environment(data)


def measurement(root, ref, operator):
    receipt, report, data, op = report_data(root, ref, operator)
    ledger_path = root / "loop-ledger.json"
    ledger = json.loads(ledger_path.read_text()) if ledger_path.exists() else {}
    board = admitted_device(root, receipt, ledger.get("device"), "performance")
    ids = passed_ids(op, data)
    cases = op["cases"]
    if data["summary"]["performance_measured_cases"] != len(ids):
        raise ValueError(f"incomplete performance measurement: {report}")
    if any(not positive(case["elapsed_us"]) for case in cases):
        raise ValueError(f"incomplete performance measurement: {report}")
    wheel = binary_rows(report, receipt)[0][0]
    version = report_environment(data)
    benchmark = ledger.get("benchmark")
    if receipt.get("benchmark") != benchmark:
        raise ValueError("benchmark protocol must match the frozen ledger")
    protocol = "staged"
    if benchmark:
        protocol = aoa_benchmark(benchmark)["mode"]
        if receipt["seed"] != 0:
            raise ValueError("fast-perf must use seed 0 and the official full case set")
        if ids != frozenset(ledger["case_ids"]):
            raise ValueError("fast-perf must use seed 0 and the official full case set")
        if not receipt.get("correctness"):
            raise ValueError("fast-perf needs an independent correctness receipt")
        if aoa_correctness(root, receipt["correctness"], ledger, wheel) != version:
            raise ValueError(
                "correctness and fast-perf used different scoring or device environments"
            )
        version += (protocol, benchmark["revision"])
    value = Decimal(str(op["avg_speedup"]))
    if not value.is_finite() or value <= 0:
        raise ValueError("invalid suite speedup")
    return Run(
        value,
        ids,
        wheel,
        (board, receipt["seed"]),
        version,
        datetime.fromisoformat(data["timestamp"]),
        {case["case_id"]: Decimal(str(case["elapsed_us"])) for case in cases},
        protocol,
    )


def artifact(root, ref, wheel):
    data = json.loads(checked(root, ref).read_text())
    if data["wheel_sha256"] != wheel:
        raise ValueError("clean-build wheel differs from the measured wheel")
    return checked(root, data["archive"])


def comparable(left, right, *, paired=True):
    if left.cases != right.cases:
        raise ValueError("different case set, environment, board or seed")
    if left.environment != right.environment:
        raise ValueError("different case set, environment, board or seed")
    if paired and left.conditions != right.conditions:
        raise ValueError("different case set, environment, board or seed")
