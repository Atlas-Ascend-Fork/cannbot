# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Attach archived, fixed OpModel services to a producer-authored v3 plan."""

from typing import NamedTuple
import copy
from collections import Counter, defaultdict

from .plan import index_events, json_number, templates
from .records import cycles, digest, file_hash, number, read_json
from .opmodel_trace import (
    observed_selector,
    physical_core,
    physical_engine,
    service_catalog,
    source_frequency,
    strict_selector,
)
from .plan_semantics import require_semantics

ARTIFACTS = ("result.json", "trace.json", "assignment.json", "params.json")
REQUIRED_GATES = (
    "assignment_coverage",
    "capacity",
    "region_coverage",
    "quantity",
    "runtime",
)


class FixedReport(NamedTuple):
    report: dict
    trace: dict
    assignments: list
    frequency: object
    elapsed: object
    hashes: dict


def fixed_report(directory):
    files = {name: directory / name for name in ARTIFACTS}
    report, trace, assignment, params = (read_json(files[name]) for name in ARTIFACTS)
    evaluation = report["evaluation"]
    scope = evaluation["evaluation"]["context"]["scope"]
    if (
        report.get("kind") != "physical_case_run"
        and evaluation.get("execution_contract", {}).get("kind") != "physical_execution"
    ):
        raise ValueError("需要固定 physical_execution 结果")
    if (
        scope != "all_physical_engines"
        or not report.get("passed")
        or any(
            report["validation"].get(gate, {}).get("status") != "passed"
            for gate in REQUIRED_GATES
        )
    ):
        raise ValueError("物理结果缺全引擎范围或必要校验门")
    if report["params"] != params:
        raise ValueError("物理结果与生效参数不一致")
    freq = source_frequency(trace)
    elapsed = number(report["total_cycles"], "OpModel window", positive=True)
    if abs(report["theoretical_us"] - float(elapsed / freq)) > 1e-9:
        raise ValueError("原始 trace clock 与模型时间窗不一致")
    return FixedReport(
        report,
        trace,
        assignment,
        freq,
        elapsed,
        {name: file_hash(path) for name, path in files.items()},
    )


def check_placement(event, task, instance, assignments):
    spec = event["model_selector"]
    raw = instance.get("model_assignment")
    if raw not in assignments:
        raise ValueError(f"{event['id']}: 缺明确匹配的 tile/owner/lane 分工")
    if raw["role"] not in {"cube", "vector"}:
        raise ValueError(f"{event['id']}: 当前映射要求明确的 cube/vector 分工")
    kind = "AIC" if raw["role"] == "cube" else "AIV"
    owner, lane = raw["owner"], raw["lane"]
    core = physical_core(owner, kind, lane)
    wrong_tile = spec["tile"] != raw["tile"] or task.get("tile") != raw["tile"]
    if (
        wrong_tile
        or spec["pid"] != f"g{owner}:{kind}:{lane}"
        or instance["core"] != core
    ):
        raise ValueError(f"{event['id']}: tile、核或固定分工不符")
    engine = physical_engine(spec["tid"])
    if engine is None or engine != physical_engine(event["engine"]):
        raise ValueError(f"{event['id']}: 引擎不符")
    return {"group": owner, "kind": kind, "lane": lane}


def _select_physical_template(plan, template_id):
    require_semantics(plan, strict=True)
    output = copy.deepcopy(plan)
    values = templates(output)
    matches = [
        item for item in values if template_id is None or item["id"] == template_id
    ]
    if len(matches) != 1:
        raise ValueError("需要选择唯一的模板")
    template = matches[0]
    return output, template


def _raw_service(raw, expected_engine, eid, event, elapsed):
    args = raw["args"]
    if args.get("engine") != expected_engine or args.get("op") not in {
        "mov",
        "vec",
        "mmad",
    }:
        raise ValueError(f"{eid}: 模型原始核身份或服务类型不符")
    if "bytes" in event and (
        args.get("op") != "mov" or event["bytes"] != args.get("bytes")
    ):
        raise ValueError(f"{eid}: 计划搬运净载荷与模型原始记录不符")
    start = number(raw["ts"], f"{eid} start")
    duration = number(raw["dur"], f"{eid} duration", positive=True)
    if start + duration > elapsed or duration != number(
        args["cycles"], f"{eid} cycles"
    ):
        raise ValueError(f"{eid}: 模型服务边界或时间超出原始窗")
    return args, start, duration


def _check_boundaries(
    freq, reference, start, duration, source_time, template, eid, event
):
    converted_start, converted_end = [
        cycles(v, "cycle", freq, reference) for v in (start, start + duration)
    ]
    if source_time == "estimated":
        if template["clock"] == "estimated_us":
            converted_start, converted_end = (
                converted_start / reference,
                converted_end / reference,
            )
        expected_start = number(json_number(converted_start), f"{eid} model start")
        expected_duration = number(
            json_number(converted_end - converted_start), f"{eid} model duration"
        )
        if (
            number(event["start"], f"{eid} plan start") != expected_start
            or number(event["duration"], f"{eid} plan duration") != expected_duration
        ):
            raise ValueError(f"{eid}: 模型边界与计划不符。局部建模请使用逻辑时钟")


def _service_cost(event, eid, cid, version, duration, freq, reference):
    synthetic = event.get("model_evidence") == "synthetic"
    if synthetic and not event.get("model_evidence_reason"):
        raise ValueError(f"{eid}: 合成费用须注明来源")
    cost = {
        "cost_id": cid,
        "source": "OpModel physical_execution service",
        "version": version,
        "evidence": "synthetic" if synthetic else "proxy",
        "source_unit": "cycle",
        "source_value": json_number(duration),
        "source_frequency_mhz": json_number(freq),
        "service_cycles": json_number(cycles(duration, "cycle", freq, reference)),
        "scope": "single modeled service",
        "excludes": ["device timing", "unmodeled contention and notification cost"],
    }
    if synthetic:
        cost["assumptions"] = [event["model_evidence_reason"]]
    event["cost"] = cost
    return cost


def _set_origin(event, index, raw, args, start, duration, freq):
    event["model_origin"] = {
        "raw_event_index": index,
        "selector": observed_selector(raw),
        "engine": args["engine"],
        "engine_name": raw["tid"],
        "start_cycles": json_number(start),
        "duration_cycles": json_number(duration),
        "clock_mhz": json_number(freq),
        "native_operation": args["op"],
    }
    for field in (
        "shape",
        "dtype",
        "dst_dtype",
        "source_bytes",
        "destination_bytes",
        "transfer_scope",
        "cost_scope",
    ):
        if field in args:
            event["model_origin"][field] = args[field]
    if args["op"] == "vec":
        event["model_origin"]["service_granularity"] = (
            "declared Vector service; no instruction breakdown"
        )


def _unmapped_services(raw_index, observed, mapped):
    unmapped = [
        {
            "raw_event_index": i,
            "pid": raw.get("pid"),
            "tid": raw.get("tid"),
            "dag_id": raw.get("args", {}).get("dag_id"),
            "reason": reason
            or (
                "固定身份重复，无法归属"
                if len(raw_index[key]) > 1
                else "计划没有声明该原始事件的映射"
            ),
        }
        for i, key, raw, reason in observed
        if i not in mapped
    ]
    return unmapped


class _PhysicalImport:
    def __init__(self, plan, source, version, expected_hashes, template_id):
        self.plan = plan
        self.source = source
        self.version = version
        self.expected_hashes = expected_hashes
        self.template_id = template_id
        self.output, self.template = _select_physical_template(
            self.plan, self.template_id
        )

        (
            self.report,
            self.trace,
            self.assignments,
            self.freq,
            self.elapsed,
            self.hashes,
        ) = fixed_report(self.source)
        if self.hashes != self.expected_hashes:
            raise ValueError("原始模型产物的 SHA-256 与指定快照不一致")
        self.observed, self.raw_index = (
            service_catalog(self.trace, exact=True),
            defaultdict(list),
        )
        for index, selector, event, _ in self.observed:
            if selector is not None:
                self.raw_index[selector].append((index, event))
        self.mapped, self.costs, self.gaps = {}, {}, {}
        self.event_index = {
            key[-1]: (task, inst, event)
            for key, (item, task, inst, event) in index_events(self.output).items()
            if item is self.template and event["kind"] == "service"
        }
        self.reference = number(
            self.template.get("reference_frequency_mhz"),
            "plan reference frequency",
            positive=True,
        )
        self.window_start = self.template["id"] + "/" + self.template["revision"]
        self.source_time = (
            "logical" if self.template["clock"] == "logical" else "estimated"
        )
        self.theoretical_window = cycles(
            self.elapsed, "cycle", self.freq, self.reference
        )
        self.unmapped = []

    def run(self):
        for eid, (task, inst, event) in self.event_index.items():
            self.map_event(eid, task, inst, event)
        self.check_coverage()
        return self.result()

    def map_event(self, eid, task, inst, event):
        if "model_selector" not in event:
            self.gaps[eid] = "计划事件没有明确的模型选择键"
            return
        key = strict_selector(event["model_selector"])
        match = self.raw_index[key]
        expected_engine = check_placement(event, task, inst, self.assignments)
        if len(match) != 1:
            self.gaps[eid] = (
                "原始 trace 未找到该固定身份"
                if not match
                else "原始 trace 中同一固定身份出现多次"
            )
            return
        index, raw = match[0]
        if index in self.mapped:
            raise ValueError(f"{eid}: 原始模型事件已绑定到 {self.mapped[index]}")
        args, start, duration = _raw_service(
            raw, expected_engine, eid, event, self.elapsed
        )

        _check_boundaries(
            self.freq,
            self.reference,
            start,
            duration,
            self.source_time,
            self.template,
            eid,
            event,
        )
        self.record_service(
            eid, task, inst, event, key, index, (raw, args, start, duration)
        )

    def record_service(self, eid, task, inst, event, key, index, sample):
        raw, args, start, duration = sample
        full_ref = f"{self.window_start}/{eid}"
        cid = digest(
            {
                "trace_sha256": self.hashes["trace.json"],
                "selector": key.decode(),
                "reference_mhz": str(self.reference),
            }
        )
        cost = _service_cost(
            event, eid, cid, self.version, duration, self.freq, self.reference
        )

        _set_origin(event, index, raw, args, start, duration, self.freq)

        self.mapped[index] = full_ref
        self.costs[cid] = {
            **cost,
            "ref": full_ref,
            "task_id": task["id"],
            "op_ids": [event["op_id"]] if "op_id" in event else task["ops"],
            "core": inst["core"],
            "raw": event["model_origin"],
        }

    def check_coverage(self):
        self.unmapped = _unmapped_services(self.raw_index, self.observed, self.mapped)

        coarse = any(not task.get("instances") for task in self.template["tasks"])
        if self.source_time == "estimated" and any((self.gaps, self.unmapped, coarse)):
            raise ValueError(
                "定量模型窗口需要模型服务和计划服务完整对应。局部建模请使用逻辑时钟"
            )
        for eid, reason in self.gaps.items():
            note = f"{self.window_start}/{eid}: {reason}"
            if note not in self.template.setdefault("unknowns", []):
                self.template["unknowns"].append(note)
        require_semantics(self.output, strict=True)

    def result(self):
        return self.output, {
            "version": 3,
            "template": self.template["id"],
            "revision": self.template["revision"],
            "model": "OpModel",
            "model_version": self.version,
            "artifact_sha256": self.hashes,
            "input_plan_sha256": digest(self.plan),
            "plan_sha256": digest(self.output),
            "clock_source_mhz": json_number(self.freq),
            "raw_window_cycles": [0, json_number(self.elapsed)],
            "raw_window_reference_cycles": [0, json_number(self.theoretical_window)],
            "reference_frequency_mhz": json_number(self.reference),
            "trace_events": len(self.observed),
            "mapped": len(self.mapped),
            "plan_service_events": len(self.event_index),
            "covered_cores": sorted({cost.get("core") for cost in self.costs.values()}),
            "covered_tracks": len(
                {(c["core"], c["raw"]["engine_name"]) for c in self.costs.values()}
            ),
            "synthetic_services": sum(
                c["evidence"] == "synthetic" for c in self.costs.values()
            ),
            "unmapped_source": self.unmapped,
            "unmapped_plan": self.gaps,
            "nonservice_trace_events": dict(
                Counter(e["ph"] for e in self.trace["traceEvents"] if e["ph"] != "X")
            ),
            "window": self.source_time,
            "execution_contract": self.report["evaluation"]["execution_contract"],
            "validation": {
                key: value.get("status")
                for key, value in self.report["validation"].items()
            },
            "execution_signature": self.report["provenance"]["execution_signature"],
            "hardware_sha256": self.report["provenance"]["files"]["hardware"],
            "costs": self.costs,
        }


def import_physical(plan, source, version, expected_hashes, template_id=None):
    return _PhysicalImport(plan, source, version, expected_hashes, template_id).run()
