# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Prepare and check execution plans before any renderer needs a model."""

from collections import Counter
from dataclasses import dataclass, field
import re

from .data_contract import contract_of, proof_views
from .schema import prepare
from .model import prepare_v3
from .trace import validate as validate_v1
from .facts import analyze, analyze_legacy
from .timebase import freq
from .validation_error import ScheduleError


def timing_evidence(model):
    """Report local clock checks separately from legality or full-chip coverage."""
    plan = model.plan
    quantitative = plan["clock"] != "logical"
    scale = (
        freq(plan["reference_frequency_mhz"], "reference_frequency_mhz")
        if plan["clock"] == "estimated_us"
        else 1
    )
    counts = Counter()
    subcycle = 0
    samples = []
    for eid, event in model.events.items():
        record = event["record"]
        if record["kind"] != "service":
            continue
        counts[(record.get("cost") or {}).get("evidence", "unknown")] += 1
        if quantitative and (event["end"] - event["start"]) * scale < 1:
            subcycle += 1
            if len(samples) < 3:
                samples.append(eid)
    return dict(
        service_events=sum(counts.values()),
        service_evidence=dict(counts),
        checked_durations=len(model.checked_durations),
        missing_evidence=counts["unknown"],
        subcycle_services=subcycle if quantitative else None,
        subcycle_examples=samples,
        schedule_coverage=(plan.get("schedule_contract") or {}).get(
            "coverage", "unknown"
        ),
        coarse_tasks=sum(not task.get("instances") for task in model.tasks.values()),
    )


@dataclass
class CheckedTemplate:
    template: str = None
    revision: str = None
    version: int = None
    diagnostics: list = field(default_factory=list)
    plan: dict = None
    legacy: dict = None
    model: object = None
    analysis: dict = None
    warnings: list = field(default_factory=list)
    projection_checked: bool = False
    timing_evidence: dict = None

    @property
    def status(self):
        if any(i["severity"] == "error" for i in self.diagnostics):
            return "invalid"
        return (
            "conditional"
            if any(
                i["severity"] == "warning" and i["category"] != "projection"
                for i in self.diagnostics
            )
            else "valid"
        )

    @property
    def projection_status(self):
        if not self.projection_checked:
            return None
        return (
            "conditional"
            if any(i["category"] == "projection" for i in self.diagnostics)
            else "valid"
        )

    def emit(
        self,
        code,
        severity,
        message,
        *,
        objects=None,
        location=None,
        witness=None,
        repair=None,
        category="schedule",
    ):
        self.diagnostics.append(
            dict(
                code=code,
                severity=severity,
                message=message,
                objects=objects or {},
                location=location or "$",
                witness=witness or {},
                repair=repair,
                category=category,
                template=self.template,
                revision=self.revision,
            )
        )

    def error(self, exc):
        if isinstance(exc, ScheduleError):
            self.emit(**exc.details)
        else:
            message = str(exc)
            if "cyclic dependency" in message:
                code = "DEPENDENCY_CYCLE"
            elif "missing explicit dependency" in message:
                code = "PROTOCOL_PATH_MISSING"
            elif "overlaps" in message:
                code = "RESOURCE_OVERLAP"
            elif "reference_frequency_mhz" in message:
                code = "CLOCK_REFERENCE_INVALID"
            else:
                code = "MODEL_INVALID"
            self.emit(
                code,
                "error",
                message,
                location=message.split(": ", 1)[0] if ": " in message else "$",
                repair="Correct the identified field or dependency and revalidate the same revision.",
            )

    def summary(self):
        result = dict(
            id=self.template,
            revision=self.revision,
            plan_version=self.version,
            status=self.status,
            projection_status=self.projection_status,
            diagnostics=self.diagnostics,
        )
        if self.timing_evidence is not None:
            result["timing_evidence"] = self.timing_evidence
        if self.analysis and "view_coverage" in self.analysis:
            result["view_coverage"] = self.analysis["view_coverage"]
        return result

    def check_projection(self):
        for task in self.plan["tasks"]:
            if len(task["ops"]) < 2:
                continue

            self._check_projection_task(task)

        self.projection_checked = True

    def _check_event_projection(self, task, emit):
        for instance in task["instances"]:
            for record in instance["events"]:
                event = self.model.events[record["id"]]
                ops = event["operations"]
                attributed = len(ops) == 1 or (task.get("fused") and ops)
                if (
                    record["kind"] != "service"
                    or attributed
                    or event["invalid_attribution"]
                ):
                    continue
                message = (
                    "Shared service has no independently timed operation slices"
                    if ops
                    else "Fused service has no explicit operation attribution"
                )
                emit(
                    "OPERATION_TIME_SHARED" if ops else "OPERATION_TIME_UNATTRIBUTED",
                    message,
                    f"{record['id']}.ops",
                    dict(
                        event=record["id"],
                        core=instance["core"],
                        event_ops=ops,
                        start=event["start"],
                        end=event["end"],
                    ),
                )

    def _check_projection_task(self, task):
        def emit(code, message, location, witness):
            self.emit(
                code,
                "warning",
                message,
                location=location,
                category="projection",
                objects=dict(task=task["id"], operation_ids=task["ops"]),
                witness=witness,
                repair=(
                    "Supply separate operation boundaries where supported; keep shared or "
                    "unknown time unpartitioned."
                ),
            )

        if self.model is None or not task.get("instances"):
            emit(
                "OPERATION_TIME_UNATTRIBUTED",
                "Coarse fused task has no operation-specific boundaries",
                f"{task['id']}.instances",
                dict(start=task["start"], duration=task["duration"]),
            )
            return
        self._check_event_projection(task, emit)


def _check_annotations(plan, model):
    annotations = plan.get("annotations", [])
    if not isinstance(annotations, list):
        raise ValueError("annotations must be an array")
    for index, note in enumerate(annotations):
        ref = note.get("anchor") if isinstance(note, dict) else None
        bad_ref = not isinstance(ref, dict) or ref.get("event") not in model.events
        bad_title = not isinstance(note.get("title"), str) or not note["title"].strip()
        if bad_ref or bad_title or not isinstance(note.get("description", ""), str):
            raise ValueError(
                f"annotations[{index}]: expected title, optional description and valid anchor.event"
            )


def check_presentation(plan, model):
    _check_annotations(plan, model)

    stages = plan.get("presentation", {}).get("stages", [])
    if not isinstance(stages, list):
        raise ValueError("presentation.stages must be an array")
    used, labels = set(), set()
    for i, stage in enumerate(stages):
        where = f"presentation.stages[{i}]"
        if not isinstance(stage, dict):
            raise ValueError(f"{where}: expected a stage object")
        label, shade = stage.get("label"), stage.get("color")
        if not isinstance(label, str) or not label.strip() or label in labels:
            raise ValueError(f"{where}: expected a unique stage label")
        if not isinstance(shade, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", shade):
            raise ValueError(f"{where}: expected a #RRGGBB color")
        labels.add(label)
        if not isinstance(stage.get("ops"), list) or not stage["ops"]:
            raise ValueError(f"{where}: expected a nonempty ops array")
        for op in stage["ops"]:
            if op not in plan["ops"] or op in used:
                raise ValueError(f"{where}: unknown or repeated operation {op}")
            used.add(op)


def _check_evidence(plan, checked, model):
    for index, text in enumerate(plan.get("unknowns", [])):
        checked.emit(
            "DECLARED_EVIDENCE_NOTE",
            "info",
            text,
            location=f"unknowns[{index}]",
            category="evidence",
        )
    for eid, event in model.events.items():
        record = event["record"]
        if (
            record["kind"] == "service"
            and (record.get("cost") or {}).get("evidence", "unknown") == "unknown"
        ):
            checked.emit(
                "SERVICE_COST_UNVERIFIED",
                "info",
                "Service cost lacks a verified source",
                location=f"{eid}.cost",
                objects=dict(event=eid),
                category="performance",
            )
        if record["kind"] == "wait" and not record.get("wait_for"):
            checked.emit(
                "WAIT_CAUSE_UNVERIFIED",
                "warning",
                "Wait has no named completion signal",
                location=f"{eid}.wait_for",
                objects=dict(event=eid),
                witness=dict(core=event["core"]),
                repair="Identify the signal event or declare partial scheduling coverage.",
            )


def _analyze_projection(checked, model):
    from .operation_lanes import project_tasks, view_coverage

    checked.analysis = analyze(model)
    coverage = checked.analysis["coverage"]
    checked.timing_evidence.update(
        event_cores=coverage["counts"], capacity=coverage["capacity"]
    )
    index, instances = project_tasks(model)
    checked.analysis["operation_tasks"] = index
    checked.analysis["task_instances"] = instances
    checked.analysis["view_coverage"] = view_coverage(checked.analysis)
    checked.check_projection()
    for op, entry in checked.analysis["operation_tasks"].items():
        if entry["coverage_notes"]:
            partial = bool(entry["segments"] or entry.get("fused_segment_ids"))
            checked.emit(
                "OPERATION_INTERVAL_PARTIAL" if partial else "OPERATION_NO_INTERVAL",
                "warning",
                "Some operation boundaries are unconfirmed"
                if partial
                else "No independently projected interval",
                location=f"ops.{op}",
                objects=dict(operation_id=op),
                # Keep the full per-core list in analysis, not every CLI diagnostic.
                witness=dict(
                    notes=entry["coverage_notes"][:3],
                    note_count=len(entry["coverage_notes"]),
                ),
                category="projection",
                repair="Keep exact per-event trace evidence or provide an attributable interval.",
            )
    checked.analysis["operation_projection"] = {
        "status": checked.projection_status,
        "diagnostics": [
            d for d in checked.diagnostics if d["category"] == "projection"
        ],
    }


def _check_model(plan, checked):
    from .owner_contract import validate_owners

    if "scheduling" in plan or "cost_table" in plan:
        raise ScheduleError(
            "PLAN_UNRESOLVED",
            "Use resolve to materialize the rule plan first.",
            location="scheduling" if "scheduling" in plan else "cost_table",
        )
    model = prepare_v3(plan)
    check_presentation(plan, model)
    checked.model = model
    checked.plan = model.plan
    checked.warnings = model.warnings
    checked.timing_evidence = timing_evidence(model)
    if checked.timing_evidence["subcycle_services"]:
        checked.emit(
            "SUBCYCLE_SERVICE_REVIEW",
            "info",
            "Some services span less than one reference cycle. Check the time unit and granularity.",
            category="performance",
            witness=dict(events=checked.timing_evidence["subcycle_examples"]),
            repair="Compare raw units and frequency before interpreting these durations.",
        )
    strict = contract_of(plan) is not None
    for issue in model.attribution_issues:
        checked.emit(**dict(issue, severity="warning", category="projection"))
    validate_owners(model, checked.emit, strict=strict)
    proof_views(model, checked.emit)
    if strict:
        _check_evidence(plan, checked, model)

    else:
        checked.emit(
            "LEGACY_UNVERIFIED",
            "warning",
            "Legacy v3 declares no strict scheduling contract",
            location="schedule_contract",
            repair="Add independent consumer domains and explicit owner evidence for verified ranking.",
        )
    if checked.status != "invalid":
        _analyze_projection(checked, model)


def check_item(item, version, expand):
    checked = CheckedTemplate(item.get("id"), item.get("revision"), version)
    try:
        plan = expand(item)
        if version == 3:
            _check_model(plan, checked)

        elif version == 2:
            checked.plan, checked.legacy, checked.warnings = prepare(plan)
            checked.analysis = analyze_legacy(checked.plan, checked.warnings)
            checked.check_projection()
            checked.emit(
                "LEGACY_UNVERIFIED",
                "warning",
                "Legacy v2 contains no strict owner and publication proof",
                repair="Keep the report for historical comparison or re-express the candidate in strict v3.",
            )
        else:
            validate_v1(plan)
            checked.plan = plan
            checked.emit(
                "LEGACY_UNVERIFIED",
                "warning",
                "Legacy trace lacks a mathematical DAG and consumer proof",
                repair="Use the legacy reader for history or supply a strict v3 plan.",
            )
    except (ValueError, TypeError, KeyError, AttributeError, IndexError) as exc:
        checked.error(exc)
    return checked


def as_bundle(raw):
    """A standalone v3 template uses the same asset directory rules as a bundle."""
    if "templates" in raw:
        return raw
    return dict(version=3, title=raw.get("title"), templates=[raw])


def _check_templates(raw, version, expand):
    seen, result = set(), []
    for index, item in enumerate(raw["templates"]):
        obj = item if isinstance(item, dict) else {}
        slug = obj.get("id")
        location = f"templates[{index}]"
        failure = CheckedTemplate(slug, obj.get("revision"), version)
        if obj.get("version") != version:
            failure.emit(
                "BUNDLE_TEMPLATE_VERSION",
                "error",
                "Template object and version must match the bundle",
                location=location,
                repair="Provide a complete template with the bundle version.",
            )
        elif (
            not isinstance(slug, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", slug)
            or re.fullmatch(r"con|prn|aux|nul|com[1-9]|lpt[1-9]", slug, re.I)
        ):
            failure.emit(
                "BUNDLE_TEMPLATE_ID",
                "error",
                "Template directory requires a portable slug",
                location=location + ".id",
                objects=dict(id=slug),
                repair="Assign this template a unique portable ID.",
            )
        elif slug.casefold() in seen:
            failure.emit(
                "BUNDLE_TEMPLATE_ID",
                "error",
                "Duplicate template ID",
                location=location + ".id",
                objects=dict(id=slug),
                repair="Assign this template a unique portable ID.",
            )
        else:
            seen.add(slug.casefold())
            result.append(check_item(obj, version, expand))
            continue
        result.append(failure)
    return result


def check_input(raw, expand):
    if not isinstance(raw, dict):
        failure = CheckedTemplate()
        failure.emit(
            "PLAN_FORMAT",
            "error",
            "Expected a design object",
            repair="Supply a v2/v3 design object.",
        )
        return [failure]
    version = raw.get("version")
    if version is None and "classes" in raw and "tasks" in raw:
        return [check_item(raw, 1, expand)]
    head = CheckedTemplate(raw.get("id"), raw.get("revision"), version)
    if type(version) is not int or version not in (2, 3):
        head.emit(
            "PLAN_VERSION",
            "error",
            "Expected version 2 or 3",
            location="version",
            repair="Use the documented versioned design entrypoint.",
        )
        return [head]
    if version == 3:
        raw = as_bundle(raw)
    elif "templates" not in raw:
        return [check_item(raw, version, expand)]
    if (
        not isinstance(raw["templates"], list)
        or not raw["templates"]
        or not isinstance(raw.get("title"), str)
    ):
        head.emit(
            "BUNDLE_FORMAT",
            "error",
            "Bundle requires a title and a nonempty templates list",
            location="templates",
            repair="Supply a title and complete versioned templates.",
        )
        return [head]
    return _check_templates(raw, version, expand)


def report(checked, digest=None):
    statuses = {c.status for c in checked}
    status = (
        "invalid"
        if "invalid" in statuses
        else "conditional"
        if "conditional" in statuses
        else "valid"
    )
    first = checked[0]
    projections = {c.projection_status for c in checked}
    projection = (
        None
        if None in projections
        else ("conditional" if "conditional" in projections else "valid")
    )
    return dict(
        version=1,
        status=status,
        projection_status=projection,
        id=first.template if len(checked) == 1 else None,
        revision=first.revision if len(checked) == 1 else None,
        input_sha256=digest,
        diagnostics=[issue for item in checked for issue in item.diagnostics],
        templates=[item.summary() for item in checked],
    )
