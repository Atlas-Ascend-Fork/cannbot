# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Pinned, diagnostic msprof simulator capture for a passing operator snapshot."""

import csv
import hashlib
import json
import math
import shlex
import statistics
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

from ._fcntl_compat import campaign_locks
from .execution import CannBenchSteps
from .operator_identity import operator_symbol
from .process import DirtyEnvironment, ProcessRunner
from .profiling import (
    passing_candidate,
    profiler_path,
    save_case_summary,
)
from .report import validate_success_report
from .state import _digest


def _has_valid_simulation_limits(plan):
    if not plan.case_ids or len(set(plan.case_ids)) != len(plan.case_ids):
        return False
    if not math.isfinite(plan.max_kernel_s) or plan.max_kernel_s <= 0:
        return False
    if type(plan.timeout_s) is not int or plan.timeout_s <= 0:
        return False
    return not (type(plan.max_proxy_elements) is not int or plan.max_proxy_elements < 0)


@dataclass(frozen=True)
class SimulatorPlan:
    case_ids: tuple[str, ...]
    max_kernel_s: float = 6.0
    timeout_s: int = 1200
    max_proxy_elements: int = 0

    def __post_init__(self):
        if not _has_valid_simulation_limits(self):
            raise ValueError("invalid simulator plan")


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _simulator_case_rows(stream, operator, case_id):
    items = []
    for row in csv.DictReader(stream):
        if not (
            row["operator"] == operator
            and int(row["case_id"]) == int(case_id.rsplit("_", 1)[1])
        ):
            continue
        items.append(row)
    return items


def _proxy_size(cases_csv, case_id, cap, operator):
    with Path(cases_csv).open(newline="", encoding="utf-8") as stream:
        rows = _simulator_case_rows(stream, operator, case_id)
    if len(rows) != 1:
        raise ValueError("expected one pinned simulator case")
    shapes = json.loads(rows[0]["input_shape"])
    if len(shapes) != 1:
        raise ValueError("simulator requires one tensor input per case")
    shape = shapes[0]
    original = math.prod(shape)
    sample = cap - ((cap - original) % 128) if cap and original > cap else original
    if sample <= 0:
        raise ValueError("simulator proxy cap is too small")
    return original, sample


def _merge(intervals):
    merged = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(end, merged[-1][1])
        else:
            merged.append([start, end])
    return merged


def _collect_core_trace(path, cores):
    events = json.loads(path.read_text()).get("traceEvents", [])
    names = {
        event.get("pid"): event.get("args", {}).get("name", "")
        for event in events
        if event.get("ph") == "M" and event.get("name") == "process_name"
    }
    pipes = {}
    starts, ends = [], []
    for event in events:
        if event.get("ph") != "X":
            continue
        pipe = names.get(event.get("pid"))
        if not pipe:
            continue
        start = float(event.get("ts", 0))
        end = start + float(event.get("dur", 0))
        if end <= start:
            continue
        starts.append(start)
        ends.append(end)
        pipes.setdefault(pipe, []).append((start, end))
    if starts:
        span = max(ends) - min(starts)
        busy = {
            pipe: sum(end - start for start, end in _merge(times))
            for pipe, times in pipes.items()
        }
        cores.append(
            {
                "name": path.parent.name,
                "span_us": round(span, 3),
                "pipe_busy_us": {k: round(v, 3) for k, v in busy.items()},
                "pipe_share": {k: round(v / span, 3) for k, v in busy.items()}
                if span > 0
                else {},
                "trace": str(path),
            }
        )


def _read_instruction_timings(stream, instructions):
    for row in csv.DictReader(stream):
        try:
            duration = float(row.get("running_time(us)") or 0)
        except ValueError:
            continue
        if duration > 0:
            instructions.append(
                {
                    "name": row.get("instr", ""),
                    "pipe": row.get("pipe", ""),
                    "calls": row.get("call_count", ""),
                    "running_us": round(duration, 3),
                    "detail": (row.get("detail") or "")[:100],
                }
            )


def _critical_instructions(critical):
    instructions = []
    for path in Path(critical["trace"]).parent.glob("*_instr_exe.csv"):
        with path.open(newline="") as stream:
            _read_instruction_timings(stream, instructions)
    return instructions


def _trace_summary(raw_dir):
    traces = sorted(raw_dir.glob("OPPROF_*/**/core*/trace.json"))
    if not traces:
        raise RuntimeError(f"simulator produced no per-core trace.json under {raw_dir}")
    cores = []
    for path in traces:
        _collect_core_trace(path, cores)
    if not cores:
        raise RuntimeError("simulator traces contain no timed pipe events")
    critical = max(cores, key=lambda item: item["span_us"])
    spans = [item["span_us"] for item in cores]
    instructions = _critical_instructions(critical)
    return {
        "available": True,
        "core_count": len(cores),
        "critical_core": critical,
        "median_core_span_us": round(statistics.median(spans), 3),
        "max_core_span_us": round(max(spans), 3),
        "top_instructions_critical_core": sorted(
            instructions, key=lambda row: -row["running_us"]
        )[:12],
        "raw_traces": [str(path) for path in traces],
        "note": "Simulated instruction timing; never an official CANN Bench score.",
    }


def _can_reuse_simulation(
    saved, candidate_id, row, saved_report, campaign, plan_record
):
    if not (
        saved.get("candidate") == candidate_id
        and saved.get("source_sha256") == row["sha256"]
    ):
        return False
    if not (
        saved_report.is_file()
        and _sha256(saved_report) == saved.get("official_report_sha256")
        and (validate_success_report(saved_report, campaign.config) is not None)
    ):
        return False
    return saved.get("plan") == plan_record and all(
        (
            Path(item["summary_path"]).is_file()
            and _sha256(item["summary_path"]) == item["summary_sha256"]
            for item in saved["cases"]
        )
    )


class _SimulatorCapture:
    def __init__(self, campaign, candidate_id, plan, cases, row, directory):
        self.campaign = campaign
        self.candidate_id = candidate_id
        self.plan = plan
        self.cases = cases
        self.row = row
        device_file = self.campaign.root / "hardware" / f"{self.candidate_id}.json"
        self.exact_soc = json.loads(device_file.read_text())["device_name"]
        if not self.exact_soc.startswith("Ascend910B"):
            raise ValueError("simulator requires an exact Ascend910B device identity")
        self.msprof = profiler_path(self.campaign.config)
        directory.mkdir(parents=True, exist_ok=True)
        self.run_dir = directory / uuid.uuid4().hex
        self.run_dir.mkdir()
        self.target = Path(__file__).with_name("_sim_target.py")
        self.cases_csv = (
            Path(self.campaign.config.bench_checkout)
            / "tasks"
            / self.campaign.config.rel_path
            / "cases.csv"
        )

    def capture_case(self, case_id):
        original_elements, proxy_elements = _proxy_size(
            self.cases_csv,
            case_id,
            self.plan.max_proxy_elements,
            self.campaign.config.operator,
        )
        output = self.run_dir / case_id.replace("/", "_")
        output.mkdir()
        application = self._application(case_id)
        self._run_case(case_id, output, application)
        summary = _trace_summary(output)
        summary.update(
            {
                "case_id": case_id,
                "official_elapsed_us": self.cases[case_id]["elapsed_us"],
                "source_sha256": self.row["sha256"],
                "exact_soc": self.exact_soc,
                "input_values": "finite proxy",
                "official_case_elements": original_elements,
                "simulated_elements": proxy_elements,
                "shape_is_sampled": proxy_elements != original_elements,
            }
        )
        return save_case_summary(case_id, output, summary)

    def _application(self, case_id):
        application = shlex.join(
            [
                sys.executable,
                str(self.target),
                "--cases-csv",
                str(self.cases_csv),
                "--case-id",
                case_id.rsplit("_", 1)[1],
                "--operator",
                self.campaign.config.operator,
                "--device",
                str(self.campaign.config.device),
                "--max-proxy-elements",
                str(self.plan.max_proxy_elements),
            ]
        )
        return application

    def _run_case(self, case_id, output, application):
        command = [
            str(self.msprof),
            "op",
            "simulator",
            f"--soc-version={self.exact_soc}",
            f"--output={output}",
            "--launch-count=1",
            "--aic-metrics=PipeUtilization",
            f"--timeout={max(1, math.ceil(self.plan.timeout_s / 60))}",
            f"--application={application}",
        ]
        ProcessRunner(self.campaign, self.candidate_id).run(
            f"simulator_{case_id.replace('/', '_')}",
            command,
            self.campaign.root,
            self.plan.timeout_s + 120,
        )


def _read_simulator_report(row, campaign, plan):
    official_report = Path(row["report"])
    score = validate_success_report(official_report, campaign.config)
    cases = {
        case["case_id"]: case
        for case in json.loads(official_report.read_text())["operators"][0]["cases"]
    }
    for case_id in plan.case_ids:
        if cases[case_id]["elapsed_us"] > plan.max_kernel_s * 1_000_000:
            raise ValueError(f"{case_id} exceeds the pinned NPU-kernel duration limit")
    report_sha = _sha256(official_report)
    return official_report, score, report_sha, cases


def _simulation_manifest_path(plan, campaign, candidate_id):
    plan_record = {
        "case_ids": list(plan.case_ids),
        "max_kernel_s": plan.max_kernel_s,
        "timeout_s": plan.timeout_s,
        "max_proxy_elements": plan.max_proxy_elements,
    }
    plan_id = hashlib.sha256(
        json.dumps(plan_record, sort_keys=True).encode()
    ).hexdigest()[:16]
    directory = campaign.root / "simulator" / candidate_id / plan_id
    manifest = directory / "manifest.json"
    return plan_record, directory, manifest


def _verify_saved_simulation(manifest, candidate_id, row, campaign, plan_record):
    saved = json.loads(manifest.read_text())
    saved_report = Path(saved.get("official_report", ""))
    if _can_reuse_simulation(
        saved, candidate_id, row, saved_report, campaign, plan_record
    ):
        return manifest
    raise ValueError("saved simulator manifest does not match pinned inputs")


def collect(campaign, candidate_id: str, plan: SimulatorPlan, *, steps=None):
    """Build/install and simulate under one host lock; preserve official score."""
    if not set(plan.case_ids).issubset(campaign.config.case_ids):
        raise ValueError("simulator cases must be open campaign cases")
    operator_symbol(campaign.config.operator)
    campaign.config.verify_sources()
    row = passing_candidate(
        campaign, candidate_id, "simulator requires a successful full-suite candidate"
    )
    source = Path(row["snapshot"])
    if _digest(source) != row["sha256"]:
        raise ValueError("candidate source changed")
    official_report, score, report_sha, cases = _read_simulator_report(
        row, campaign, plan
    )
    plan_record, directory, manifest = _simulation_manifest_path(
        plan, campaign, candidate_id
    )
    if manifest.exists():
        return _verify_saved_simulation(
            manifest, candidate_id, row, campaign, plan_record
        )

    steps = steps or CannBenchSteps(campaign, candidate_id)
    with campaign_locks(campaign):
        if campaign.host_marker.exists() or campaign.active_process():
            raise DirtyEnvironment("process marker requires recovery before simulation")
        steps.build(source)
        steps.install(source)
        session = _SimulatorCapture(campaign, candidate_id, plan, cases, row, directory)
        results = [session.capture_case(case_id) for case_id in plan.case_ids]
        record = {
            "candidate": candidate_id,
            "source_sha256": row["sha256"],
            "official_report": str(official_report),
            "official_report_sha256": report_sha,
            "official_score": score,
            "exact_soc": session.exact_soc,
            "cann_version": campaign.config.cann_version,
            "plan": plan_record,
            "cases": results,
            "evidence_kind": "diagnostic simulator; official report remains sole score gate",
        }
        manifest.write_text(json.dumps(record, indent=2))
        campaign.record_event(
            candidate_id,
            "simulator",
            f"completed {len(results)} cases: {manifest}",
        )
        return manifest
