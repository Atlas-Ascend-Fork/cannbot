# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Pinned on-device pipe counters for passing official CANN Bench candidates."""

import csv
import hashlib
import json
import os
import shlex
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

from ._fcntl_compat import campaign_locks
from .execution import CannBenchSteps
from .operator_identity import pinned_operator_symbol
from .process import DirtyEnvironment, ProcessRunner
from .profiling import (
    passing_candidate,
    profiler_path,
    save_case_summary,
)
from .report import validate_success_report
from .state import _digest


def _has_valid_profile_limits(plan):
    if not plan.case_ids or len(set(plan.case_ids)) != len(plan.case_ids):
        return False
    return not (type(plan.timeout_s) is not int or plan.timeout_s <= 0)


@dataclass(frozen=True)
class DeviceProfilePlan:
    case_ids: tuple[str, ...]
    timeout_s: int = 900

    def __post_init__(self):
        if not _has_valid_profile_limits(self):
            raise ValueError("invalid device profile plan")


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _summary(output, operator, case_id, official_us, source_sha):
    files = sorted(output.glob("PROF_*/mindstudio_profiler_output/op_summary*.csv"))
    if len({_sha(path) for path in files}) != 1:
        raise RuntimeError(f"expected one on-device op_summary.csv under {output}")
    with files[0].open(newline="", encoding="utf-8-sig") as stream:
        rows = list(csv.DictReader(stream))
    matches = [row for row in rows if row.get("OP Type") == operator]
    if not matches:
        # A direct AscendC launch may have only a mangled name and no OP Type.
        matches = [row for row in rows if row.get("Task Type") == "AI_VECTOR_CORE"]
    if len(matches) != 1:
        raise RuntimeError(
            f"expected one profiled {operator} kernel for {case_id}, got {len(matches)}"
        )
    row = matches[0]
    pipe_keys = (
        "aiv_vec_ratio",
        "aiv_scalar_ratio",
        "aiv_mte2_ratio",
        "aiv_mte3_ratio",
    )
    if any(not row.get(key) for key in pipe_keys):
        raise RuntimeError("on-device profile lacks vector pipe counters")
    return {
        "case_id": case_id,
        "source_sha256": source_sha,
        "official_elapsed_us": official_us,
        "profiled_kernel_us": float(row["Task Duration(us)"]),
        "block_count": int(row["Block Num"]),
        "pipe_utilization": {
            key.removeprefix("aiv_").removesuffix("_ratio"): float(row[key])
            for key in pipe_keys
        },
        "profile_csv": str(files[0]),
        "profile_csv_sha256": _sha(files[0]),
        "input_values": "finite proxy with the official shape, dtype, and attrs",
        "interpretation": (
            "On-device diagnostic counters; ratios can overlap "
            "and profiled duration is not an official score."
        ),
    }


def _unpack_candidate(dist, runtime):
    wheels = list(dist.glob("*.whl"))
    if len(wheels) != 1:
        raise ValueError("device profiling needs exactly one built candidate wheel")
    with ZipFile(wheels[0]) as wheel:
        package = [name for name in wheel.namelist() if name.startswith("cann_bench/")]
        extensions = [
            name
            for name in package
            if name.startswith("cann_bench/_C") and name.endswith(".so")
        ]
        if len(extensions) != 1:
            raise ValueError("candidate wheel must contain one cann_bench/_C extension")
        if len(package) != len(set(package)) or any(
            "\\" in name or ".." in PurePosixPath(name).parts for name in package
        ):
            raise ValueError("candidate wheel contains invalid package member paths")
        wheel.extractall(runtime, members=package)
    return _sha(runtime / extensions[0])


def _can_reuse_device_profile(
    saved, candidate_id, row, saved_report, campaign, plan_record
):
    if not (
        saved.get("candidate") == candidate_id
        and saved.get("source_sha256") == row["sha256"]
    ):
        return False
    if not (
        saved_report.is_file()
        and _sha(saved_report) == saved.get("official_report_sha256")
        and (validate_success_report(saved_report, campaign.config) is not None)
    ):
        return False
    return saved.get("plan") == plan_record and all(
        (
            Path(item["summary_path"]).is_file()
            and _sha(item["summary_path"]) == item["summary_sha256"]
            for item in saved.get("cases", [])
        )
    )


class _DeviceCapture:
    def __init__(self, campaign, candidate_id, plan, case_times, row, directory):
        self.campaign = campaign
        self.candidate_id = candidate_id
        self.plan = plan
        self.case_times = case_times
        self.row = row
        if self.campaign.host_marker.exists() or self.campaign.active_process():
            raise DirtyEnvironment(
                "process marker requires recovery before device profiling"
            )
        self.msprof = profiler_path(self.campaign.config)
        self.cases_csv = (
            Path(self.campaign.config.bench_checkout)
            / "tasks"
            / self.campaign.config.rel_path
            / "cases.csv"
        )
        if _sha(self.cases_csv) != self.campaign.config.task_hashes["cases.csv"]:
            raise ValueError("profile case CSV changed after campaign pin")
        self.run_dir = directory / uuid.uuid4().hex
        self.run_dir.mkdir(parents=True)
        self.target = Path(__file__).with_name("_sim_target.py")
        self.symbol = pinned_operator_symbol(self.campaign.config)
        self.runtime = self.run_dir / "runtime"
        self.extension_sha = _unpack_candidate(
            self.campaign.root / "work" / self.candidate_id / "dist", self.runtime
        )
        op_lib = Path(
            f"/usr/local/Ascend/cann-{self.campaign.config.cann_version}/opp/vendors/custom_ops/op_api/lib"
        )
        self.library_path = f"{op_lib}:{os.environ.get('LD_LIBRARY_PATH', '')}"

    def capture_case(self, case_id):
        output = self.run_dir / case_id.replace("/", "_")
        output.mkdir()
        receipt = output / "invocation.json"
        case_number = case_id.rsplit("_", 1)[1]
        application = self._application(case_number, receipt)
        log = self._run_case(case_id, output, application)
        if not receipt.is_file():
            raise RuntimeError(
                f"msprof target did not complete for {case_id}; see {log / 'stderr.log'}"
            )
        invoked = json.loads(receipt.read_text(encoding="utf-8"))
        if invoked.get("symbol") != self.symbol or invoked.get("case_id") != int(
            case_number
        ):
            raise ValueError(f"profiled invocation differs from {case_id}")
        summary = _summary(
            output,
            self.campaign.config.operator,
            case_id,
            self.case_times[case_id],
            self.row["sha256"],
        )
        summary.update(
            extension_sha256=self.extension_sha, invocation_sha256=_sha(receipt)
        )
        return save_case_summary(case_id, output, summary)

    def _application(self, case_number, receipt):
        application = shlex.join(
            [
                sys.executable,
                str(self.target),
                "--cases-csv",
                str(self.cases_csv),
                "--case-id",
                case_number,
                "--operator",
                self.campaign.config.operator,
                "--symbol",
                self.symbol,
                "--device",
                str(self.campaign.config.device),
                "--runtime",
                str(self.runtime),
                "--extension-sha256",
                self.extension_sha,
                "--result-path",
                str(receipt),
            ]
        )
        return application

    def _run_case(self, case_id, output, application):
        command = [
            "env",
            f"LD_LIBRARY_PATH={self.library_path}",
            str(self.msprof),
            f"--output={output}",
            "--task-time=on",
            "--ascendcl=on",
            "--aic-metrics=PipeUtilization",
            f"--application={application}",
        ]
        log = ProcessRunner(self.campaign, self.candidate_id).run(
            f"device_profile_{case_id.replace('/', '_')}",
            command,
            self.campaign.root,
            self.plan.timeout_s,
        )
        return log


def collect(
    campaign,
    candidate_id,
    plan: DeviceProfilePlan,
    *,
    steps=None,
    already_installed=False,
):
    """Capture one kernel per case. An installed caller must hold both campaign locks."""
    if not set(plan.case_ids).issubset(campaign.config.case_ids):
        raise ValueError("device profile cases must be open campaign cases")
    campaign.config.verify_sources()
    row = passing_candidate(
        campaign, candidate_id, "device profile requires a passing full-suite candidate"
    )
    source = Path(row["snapshot"])
    if _digest(source) != row["sha256"]:
        raise ValueError("device profile source changed")
    report = Path(row["report"])
    validate_success_report(report, campaign.config)
    case_times = {
        case["case_id"]: case["elapsed_us"]
        for case in json.loads(report.read_text())["operators"][0]["cases"]
    }
    plan_record = {"case_ids": list(plan.case_ids), "timeout_s": plan.timeout_s}
    plan_id = hashlib.sha256(
        json.dumps(plan_record, sort_keys=True).encode()
    ).hexdigest()[:16]
    directory = campaign.root / "device_profile" / candidate_id / plan_id
    manifest = directory / "manifest.json"
    if manifest.exists():
        saved = json.loads(manifest.read_text())
        saved_report = Path(saved.get("official_report", ""))
        if _can_reuse_device_profile(
            saved, candidate_id, row, saved_report, campaign, plan_record
        ):
            return manifest
        raise ValueError("saved device profile differs from pinned inputs")

    def capture():
        session = _DeviceCapture(
            campaign, candidate_id, plan, case_times, row, directory
        )
        results = [session.capture_case(case_id) for case_id in plan.case_ids]
        manifest.write_text(
            json.dumps(
                {
                    "candidate": candidate_id,
                    "source_sha256": row["sha256"],
                    "official_report": str(report),
                    "official_report_sha256": _sha(report),
                    "official_score": row["score"],
                    "plan": plan_record,
                    "cases": results,
                    "evidence_kind": "on-device diagnostic counters; official report remains score gate",
                },
                indent=2,
            )
        )
        return manifest

    if already_installed:
        return capture()

    steps = steps or CannBenchSteps(campaign, candidate_id)
    with campaign_locks(campaign):
        if campaign.host_marker.exists() or campaign.active_process():
            raise DirtyEnvironment(
                "process marker requires recovery before device profiling"
            )
        steps.build(source)
        steps.install(source)
        return capture()
