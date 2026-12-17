# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Validate the v3 hierarchy and build a participant-level causal graph."""

from collections import defaultdict
from dataclasses import dataclass, field

from .schema import (
    DEP_TYPES,
    array,
    check_edges,
    check_graph,
    check_presentation,
    check_protocols,
    check_tasks,
    field_text,
    mapping,
    names,
    resource_groups,
    topological,
)
from .segment_tiling import match_bindings
from .trace import CORE
from .timebase import cost_number, freq, number, same_time, service_duration, to_cycles
from .validation_error import ScheduleError


ENGINES = {
    "M": "MAD",
    "CUBE": "MAD",
    "MMAD": "MAD",
    "FIX": "FIXP",
    "VEC": "VF",
    "MTE2_AIC": "MTE2",
    "MTE2_AIV": "MTE2",
    "VECTOR": "VF",
}
KINDS = {"service", "wait", "control", "instant"}
EVIDENCE = {"calibrated", "analytical", "lower_bound", "proxy", "unknown", "synthetic"}


def local_id(record, where, parent=None):
    key = field_text(record, "id", where)
    relative = key.removeprefix(parent + ".") if parent else key
    invalid = relative == key or not relative or "." in relative
    if "/" in key or (parent and invalid):
        raise ValueError(f"{key}: invalid local ID under {parent or where}")
    return key


def bounds(record, where, *, positive=False):
    start = number(record.get("start"), f"{where}.start")
    return start, start + number(
        record.get("duration"), f"{where}.duration", positive=positive
    )


def envelope(record, spans, key):
    left = min(start for start, _ in spans)
    right = max(end for _, end in spans)
    for attr, expected in (("start", left), ("duration", right - left)):
        if attr in record and number(record[attr], f"{key}.{attr}") != expected:
            raise ValueError(
                f"{key}: {attr} disagrees with child envelope (expected {expected})"
            )
        record[attr] = expected
    return left, right


def check_cost(event, plan, warnings):
    key = event["id"]
    if event.get("cost") is None:
        if event["kind"] == "service":
            warnings.append(f"{key}: 服务时长缺少成本证据")
        return False
    cost = mapping(event["cost"], f"{key}.cost")
    for name in ("cost_id", "source", "evidence"):
        field_text(cost, name, f"{key}.cost")
    if cost["evidence"] not in EVIDENCE:
        raise ValueError(f"{key}: unknown cost evidence {cost['evidence']!r}")
    expected = service_duration(cost, plan, f"{key}.cost")
    if expected is not None and event["kind"] == "service":
        actual = number(event["duration"], f"{key}.duration")
        if not same_time(actual, expected):
            raise ScheduleError(
                "SERVICE_DURATION_MISMATCH",
                f"{key}: duration disagrees with the local service price",
                location=f"{key}.duration",
                witness=dict(
                    clock=plan["clock"], expected=str(expected), actual=str(actual)
                ),
                repair="Check the source unit and frequencies or derive duration via cost_ref.",
            )
        return True
    source_mhz = None
    if cost.get("source_frequency_mhz") is not None:
        source_mhz = cost_number(
            cost["source_frequency_mhz"],
            f"{key}.cost.source_frequency_mhz",
            positive=True,
        )
    if "service_cycles" in cost:
        cost_number(cost["service_cycles"], f"{key}.cost.service_cycles")
    if "source_value" in cost:
        source_value = cost_number(cost["source_value"], f"{key}.cost.source_value")
        if plan["clock"] == "estimated_cycles" and "source_unit" in cost:
            to_cycles(
                source_value,
                cost["source_unit"],
                plan["reference_frequency_mhz"],
                source_mhz,
                where=f"{key}.cost",
            )
    return False


@dataclass
class Schedule:
    plan: dict
    groups: dict
    roles: dict
    warnings: list
    tasks: dict
    tiling_bindings: dict = field(default_factory=dict)
    checked_durations: set = field(default_factory=set)
    bounds: dict = field(default_factory=dict)
    records: dict = field(default_factory=dict)
    events: dict = field(default_factory=dict)
    participants: dict = field(default_factory=dict)
    graph: list = field(default_factory=list)
    trace_links: list = field(default_factory=list)
    contract_links: list = field(default_factory=list)
    attribution_issues: list = field(default_factory=list)
    order: list = field(default_factory=list)
    adjacent: dict = field(default_factory=dict)
    visible_predecessors: dict = field(default_factory=lambda: defaultdict(list))

    def members(self, task):
        return task.get("members", self.groups[task["group"]])

    def require(self, src, dst, mode, context):
        """Prove arrival per participating consumer, respecting non-publication edges."""
        left, right = self.participants[src], self.participants[dst]
        if mode == "zip" and len(left) != len(right):
            raise ValueError(f"{context}: {src} -> {dst} zip has unequal participants")
        for i, (_, _, target, _, _) in enumerate(right):
            expected = {left[i][2]} if mode == "zip" else {p[2] for p in left}
            if context == "joins":
                entries = target[:-1] or target
            else:
                entries = target[
                    :1
                ]  # Task-level reads/reuse have no named access event.
            best = set()
            for endpoint in entries:
                found = self._visible_sources(endpoint, expected, context)

                if len(found) > len(best):
                    best = found
                if best == expected:
                    break
            passed = bool(best) if mode == "any" else best == expected
            if not passed:
                missing = sorted(str(p[-1]) for p in expected - best)
                raise ValueError(
                    f"{context}: missing explicit dependency {src} {missing} -> {dst} {target[0]}"
                )

    def _visible_sources(self, endpoint, expected, context):
        seen, pending = set(), [endpoint]
        while pending:
            node = pending.pop()
            if node in seen:
                continue
            seen.add(node)
            pending.extend(self.visible_predecessors[node])
        found = set()
        for p in expected:
            nodes = (p[-1],) if context == "reuse" else p[1:] or p
            if any(node in seen for node in nodes):
                found.add(p)

        return found


def resolve_operations(event, task):
    """An explicit event attribution must be a nonempty subset of its task."""
    has_id, has_list = "op_id" in event, "ops" in event
    if not has_id and not has_list:
        return tuple(task["ops"]) if len(task["ops"]) == 1 else ()
    key = "op_id" if has_id else "ops"
    where = f"{event['id']}.{key}"
    provided = [event[key]] if has_id else event[key]
    try:
        if has_id and has_list:
            raise ValueError(f"{event['id']}: choose op_id or ops")
        return tuple(names(provided, where, task["ops"], required=True))
    except ValueError as exc:
        raise ScheduleError(
            "EVENT_OP_ATTRIBUTION",
            str(exc),
            location=where,
            objects=dict(event=event["id"], task=task["id"]),
            witness=dict(attributed=event[key], task_ops=task["ops"]),
            repair="Bind the event to the operation IDs actually declared on the parent task.",
        ) from exc


class _TaskDetails:
    def __init__(self, model):
        self.model = model
        self.charges = {}
        self.allocated = (
            set(self.model.plan["ops"])
            | set(self.model.plan["tensors"])
            | set(self.model.tasks)
        )

    @staticmethod
    def resource(event, eid, engine, core):
        normalized = ENGINES.get(engine.upper(), engine.upper())
        resource = event.get("resource_id")
        if resource is not None:
            field_text(event, "resource_id", eid)
        channel = event.get("channel", event.get("subchannel", ""))
        if type(channel) not in (str, int):
            raise ValueError(
                f"{eid}: channel must identify an independent physical subchannel"
            )
        resource_key = (
            ("explicit", resource)
            if resource
            else ("engine", core, normalized, str(channel))
        )
        return normalized, resource_key

    def run(self):
        for key, task in self.model.tasks.items():
            if key in self.model.plan["ops"] or key in self.model.plan["tensors"]:
                raise ValueError(f"{key}: task ID collides with a DAG node")
            local_id(task, "task")
            if not isinstance(task.get("fused", False), bool):
                raise ValueError(f"{key}.fused: expected a boolean")
            if task.get("fused") and len(task["ops"]) < 2:
                raise ValueError(
                    f"{key}.fused: a fused task needs at least two operations"
                )
            members = self.model.members(task)
            items = array(task.get("instances", []), f"{key}.instances")
            if not items:
                continue
            if self.model.plan["clock"] != "logical":
                field_text(task, "timing", key)
            by_core = self.check_instances(task, key, items, members)
            self.model.bounds[key] = envelope(
                task, [self.model.bounds[i["id"]] for i in items], key
            )
            absent = [c for c in members if c not in by_core]
            if absent:
                self.model.warnings.append(
                    f"{key}: 未展开成员 {', '.join(absent)}；{task.get('coverage', '状态未知')}"
                )

    def check_instances(self, task, key, items, members):
        by_core = {}
        for instance in items:
            mapping(instance, f"{key}.instance")
            iid = local_id(instance, key, key)
            core = field_text(instance, "core", iid)
            if not CORE.fullmatch(core) or core not in members:
                raise ValueError(f"{iid}: {core} is not a physical member of {key}")
            if iid in self.allocated or core in by_core:
                raise ValueError(f"{iid}: duplicate instance ID or member {core}")
            self.allocated.add(iid)
            by_core[core] = instance
            events = array(instance.get("events"), f"{iid}.events")
            if not events:
                raise ValueError(
                    f"{iid}: no events; describe absent member in task coverage"
                )
            for event in events:
                self.check_event(task, key, iid, core, event)
            self.model.bounds[iid] = envelope(
                instance,
                [
                    (
                        self.model.events[e["id"]]["start"],
                        self.model.events[e["id"]]["end"],
                    )
                    for e in events
                ],
                iid,
            )
        return by_core

    def check_event(self, task, key, iid, core, event):
        mapping(event, f"{iid}.event")
        eid = local_id(event, iid, iid)
        if eid in self.allocated:
            raise ValueError(f"{eid}: duplicate event ID")
        self.allocated.add(eid)
        engine = field_text(event, "engine", eid)
        field_text(event, "operation", eid)
        kind = event.get("kind")
        if kind not in KINDS:
            raise ValueError(f"{eid}: invalid event kind {kind!r}")
        start, end = bounds(event, eid)
        if kind == "instant" and start != end:
            raise ValueError(f"{eid}: instant event must have zero duration")
        if kind == "service" and start == end:
            raise ValueError(f"{eid}: use instant for zero-duration notifications")
        if check_cost(event, self.model.plan, self.model.warnings):
            self.model.checked_durations.add(eid)
        self.check_charge(event, eid, kind)
        if kind == "wait" and not event.get("wait_for"):
            self.model.warnings.append(f"{eid}: 等待原因未建模")
        normalized, resource_key = self.resource(event, eid, engine, core)
        invalid_attribution = False
        try:
            operations = resolve_operations(event, task)
        except ScheduleError as exc:
            if "schedule_contract" in self.model.plan:
                raise
            operations, invalid_attribution = (), True
            self.model.attribution_issues.append(exc.details)
            self.model.warnings.append(str(exc) + "；历史事件的运算归属未计入泳道")
        self.model.events[eid] = dict(
            record=event,
            task=key,
            instance=iid,
            core=core,
            engine=normalized,
            resource=resource_key,
            start=start,
            end=end,
            operations=operations,
            invalid_attribution=invalid_attribution,
        )

    def check_charge(self, event, eid, kind):
        if kind == "service" and "charge_id" in event:
            charge = field_text(event, "charge_id", eid)
            if charge in self.charges:
                raise ScheduleError(
                    "DUPLICATE_SERVICE_CHARGE",
                    f"{eid}: repeated physical charge {charge}",
                    location=f"{eid}.charge_id",
                    witness=dict(first=self.charges[charge], second=eid),
                    repair="Keep one service per physical action. Distinct tiles may share cost_id.",
                )
            self.charges[charge] = eid


def details(model):
    return _TaskDetails(model).run()


def _record_instance(inst, model, rows):
    iid = inst["id"]
    start, end = model.bounds[iid]
    entry, finish_node = ("begin", iid), ("end", iid)
    event_ids = [e["id"] for e in inst["events"]]
    model.records[entry] = dict(start=start, end=start)
    model.records[finish_node] = dict(start=end, end=end)
    for eid in event_ids:
        model.graph.extend([(entry, eid, "hierarchy"), (eid, finish_node, "hierarchy")])
    first = min(
        event_ids,
        key=lambda e: (model.events[e]["start"], model.events[e]["end"]),
    )
    last = max(
        event_ids,
        key=lambda e: (model.events[e]["end"], model.events[e]["start"]),
    )
    rows.append((entry, finish_node, (entry, *event_ids, finish_node), first, last))


def record_graph(model):
    for eid, item in model.events.items():
        model.records[eid] = item
    for key, task in model.tasks.items():
        by_core = {i["core"]: i for i in task.get("instances", [])}
        rows = []
        for core in model.members(task):
            if by_core and core not in by_core:
                continue
            inst = by_core.get(core)
            if inst:
                _record_instance(inst, model, rows)

            else:
                entry = ("coarse", key, core)
                start, end = model.bounds[key]
                model.records[entry] = dict(
                    record=task,
                    task=key,
                    core=core,
                    start=start,
                    end=end,
                    engine="CORE",
                    resource=("core", core),
                )
                rows.append((entry, entry, (entry,), entry, entry))
        model.participants[key] = rows


def coarse_layout(model, task_order, deps):
    reservations = defaultdict(list)
    for item in model.events.values():
        if occupies(item["record"]):
            reservations[item["core"]].append((item["start"], item["end"]))
    for key, task in model.tasks.items():
        if key in model.bounds:
            continue
        if model.plan["clock"] != "logical":
            field_text(task, "timing", key)
            model.bounds[key] = bounds(task, key, positive=True)
        else:
            task.setdefault("timing", "逻辑刻度")
            task.setdefault("duration", 1)
            if "start" in task:
                model.bounds[key] = bounds(task, key, positive=True)
        if key in model.bounds:
            for core in model.members(task):
                reservations[core].append(model.bounds[key])
    for key in task_order:
        if key in model.bounds:
            continue
        task = model.tasks[key]
        duration = number(task["duration"], f"{key}.duration", positive=True)
        left = max((model.bounds[e["src"]][1] for e in deps[key]), default=0)
        members = model.members(task)
        for start, end in sorted(
            {span for core in members for span in reservations[core]}
        ):
            if left + duration <= start:
                break
            left = max(left, end)
        model.bounds[key] = left, left + duration
        task["start"] = left
        for core in members:
            reservations[core].append(model.bounds[key])


def occupies(event):
    return event["kind"] == "service" or bool(event.get("occupies_resource"))


def _check_core_span(core_work, core, a):
    for b in core_work[core]:
        if max(a[0], b[0]) < min(a[1], b[1]):
            raise ScheduleError(
                "WHOLE_CORE_OVERLAP",
                f"{core}: whole-core task {a[2]} overlaps {b[2]}",
                location="tasks",
                objects=dict(first=a[2], second=b[2]),
                witness=dict(core=core, overlap=[max(a[0], b[0]), min(a[1], b[1])]),
                repair="Exclude the concurrent service or expand the coarse task on that core.",
            )


def check_conflicts(model):
    bins = defaultdict(list)
    core_work, whole_core = defaultdict(list), defaultdict(list)
    for eid, item in model.records.items():
        if "core" not in item or item["start"] == item["end"]:
            continue
        if eid in model.events and not occupies(item["record"]):
            continue
        core = item["core"]
        bins[item["resource"]].append((item["start"], item["end"], str(eid)))
        if eid in model.events:
            core_work[core].append((item["start"], item["end"], str(eid)))
        else:
            whole_core[core].append((item["start"], item["end"], item["task"]))
    for resource, intervals in bins.items():
        intervals.sort()
        for a, b in zip(intervals, intervals[1:]):
            if a[1] > b[0]:
                raise ScheduleError(
                    "ENGINE_OVERLAP",
                    f"{'/'.join(resource)}: {a[2]} overlaps {b[2]}",
                    location="tasks",
                    objects=dict(first=a[2], second=b[2]),
                    witness=dict(resource=resource, overlap=[b[0], min(a[1], b[1])]),
                    repair="Separate the service intervals on the exclusive engine or establish separate channels.",
                )
    for core, spans in whole_core.items():
        for a in spans:
            _check_core_span(core_work, core, a)


def _dependency_edges(plan, model, link_type):
    for edge in plan["dependencies"]:
        source = model.participants[edge["src"]]
        target = model.participants[edge["dst"]]
        mode = edge["mode"]
        if mode == "zip" and len(source) != len(target):
            raise ValueError(
                f"{edge['src']} -> {edge['dst']}: zip needs equally sized participating groups"
            )
        for i, (entry, _, _, first, _) in enumerate(target):
            for _, finish_node, _, _, last in (
                source if mode == "all" else source[slice(i, i + 1)]
            ):
                model.graph.append((finish_node, entry, link_type(edge)))
                model.trace_links.append((last, first, edge))


def _event_edges(plan, model, link_type):
    seen = set()
    provided = array(plan.get("event_dependencies", []), "event_dependencies")
    for edge in provided:
        mapping(edge, "event dependency")
        src = field_text(edge, "src", "event dependency")
        dst = field_text(edge, "dst", "event dependency")
        label = f"{src} -> {dst}"
        field_text(edge, "reason", label)
        if src not in model.events or dst not in model.events:
            raise ValueError(f"{label}: unknown event endpoint")
        if (src, dst) in seen or edge.get("type") not in DEP_TYPES:
            raise ValueError(f"{label}: duplicate or invalid event edge")
        seen.add((src, dst))
        end = ("wait_end", src)
        model.graph.append((end if end in model.records else src, dst, link_type(edge)))
        model.trace_links.append((src, dst, edge))
    return seen


def _wait_edges(model, plan, seen):
    for key, item in model.events.items():
        event = item["record"]
        if "wait_for" not in event:
            continue
        waiting = event["wait_for"]
        for source in names(
            [waiting] if isinstance(waiting, str) else waiting,
            f"{key}.wait_for",
            model.events,
            required=True,
        ):
            if event["kind"] != "wait":
                raise ValueError(f"{key}.wait_for: only valid on wait events")
            if source == key:
                raise ValueError(f"{key}.wait_for: cannot wait on itself")
            if model.events[source]["end"] > item["end"]:
                raise ScheduleError(
                    "WAIT_SIGNAL_LATE",
                    f"{source} -> {key}: signal arrives after wait ends",
                    location=f"{key}.wait_for",
                    objects=dict(source_event=source, event=key),
                    witness=dict(
                        core=item["core"],
                        signal_end=model.events[source]["end"],
                        wait_end=item["end"],
                    ),
                    repair="End the wait after its declared signal or correct signal attribution.",
                )
            # A wait may start before the awaited publication. Use its end boundary.
            end = ("wait_end", key)
            source_end = ("wait_end", source)
            kind = (
                "wait_for_data"
                if event.get("visibility") == "data" and "schedule_contract" in plan
                else "wait_for"
            )
            model.graph.append(
                (source_end if source_end in model.records else source, end, kind)
            )
            if (source, key) not in seen:
                model.trace_links.append(
                    (
                        source,
                        key,
                        dict(src=source, dst=key, type="wait_for", reason="wait_for"),
                    )
                )


def add_edges(model):
    plan = model.plan

    def link_type(edge):
        if (
            edge["type"] == "release"
            and edge.get("visibility") == "data"
            and "schedule_contract" in plan
        ):
            return "release_data"
        return edge["type"]

    for key, item in model.events.items():
        if item["record"].get("wait_for"):
            end = ("wait_end", key)
            model.records[end] = dict(start=item["end"], end=item["end"])
            model.graph.append((key, end, "hierarchy"))
            model.graph.append((end, ("end", item["instance"]), "hierarchy"))
    _dependency_edges(plan, model, link_type)

    seen = _event_edges(plan, model, link_type)

    _wait_edges(model, plan, seen)


def validate_graph(model):
    try:
        model.order = topological(
            model.records, ((s, d) for s, d, _ in model.graph), "combined schedule"
        )
    except ValueError as exc:
        raise ScheduleError(
            "DEPENDENCY_CYCLE",
            str(exc),
            location="event_dependencies",
            repair="Break the declared dependency cycle at the actual publication or release.",
        ) from exc
    model.adjacent = defaultdict(set)
    for src, dst, kind in model.graph:
        model.adjacent[src].add(dst)
        if model.records[src]["end"] > model.records[dst]["start"]:
            source_end, target_start = (
                model.records[src]["end"],
                model.records[dst]["start"],
            )
            raise ScheduleError(
                "EVENT_PRECEDENCE",
                f"{src} -> {dst}: producer ends at {source_end}, "
                f"consumer starts at {target_start}",
                location="event_dependencies",
                objects=dict(source_event=src, consumer_event=dst),
                witness=dict(
                    edge_type=kind, source_end=source_end, consumer_start=target_start
                ),
                repair="Move the actual first use after publication or replace an overbroad edge.",
            )
        if kind not in ("order", "wait_for"):
            model.visible_predecessors[dst].append(src)


def _check_sources(sources, dst, version, model, reaches):
    for src in sources:
        if src != dst and not reaches(src, dst):
            raise ScheduleError(
                "VERSION_PUBLICATION_MISSING",
                f"{src} -> {dst}: missing publication for version {version}",
                location=f"{dst}.reads",
                objects=dict(source_event=src, consumer_event=dst, version=version),
                witness=dict(
                    source_end=model.events[src]["end"],
                    consumer_start=model.events[dst]["start"],
                ),
                repair="Declare the data visibility path for the exact buffer version.",
            )


def _check_publications(readers, writers, model, reaches):
    for version, consumers in readers.items():
        for dst in consumers:
            sources = writers[version]
            if (
                not sources
                and model.plan["tensors"].get(version, {}).get("kind") != "input"
            ):
                model.warnings.append(f"{dst}: 版本 {version} 缺少事件级生产者")
            _check_sources(sources, dst, version, model, reaches)


def _check_release(readers, version, old, new, reaches, buffer, new_version, model):
    for reader in readers[version] or [old]:
        if reader != new and not reaches(reader, new):
            raise ScheduleError(
                "BUFFER_MISSING_RELEASE",
                f"{reader} -> {new}: {buffer} missing release before "
                f"overwriting {version} with {new_version}",
                location=f"{new}.writes",
                objects=dict(
                    last_reader=reader,
                    next_writer=new,
                    buffer=buffer,
                    version=version,
                    next_version=new_version,
                ),
                witness=dict(
                    read_end=model.events[reader]["end"],
                    overwrite_start=model.events[new]["start"],
                ),
                repair="Wait for the last reader's release before reusing the region.",
            )


def _check_buffer(writes, buffer, model, intersects, readers, reaches):
    writes.sort(key=lambda x: model.events[x[1]]["start"])
    for i, (version, old, region) in enumerate(writes):
        for new_version, new, new_region in writes[slice(i + 1, None)]:
            if (
                version == new_version
                or old == new
                or not intersects(region, new_region)
            ):
                continue
            _check_release(
                readers, version, old, new, reaches, buffer, new_version, model
            )


def _check_overwrites(by_region, model, intersects, readers, reaches):
    for buffer, writes in by_region.items():
        _check_buffer(writes, buffer, model, intersects, readers, reaches)


def check_event_versions(model):
    """Check declared version accesses and release-before-overwrite on the same region."""
    writers, readers = defaultdict(list), defaultdict(list)
    for eid, item in model.events.items():
        record = item["record"]
        for key, table in (("reads", readers), ("writes", writers)):
            for version in names(record.get(key, []), f"{eid}.{key}"):
                table[version].append(eid)

    def reaches(src, dst):
        pending, seen = list(model.visible_predecessors[dst]), set()
        while pending:
            node = pending.pop()
            if node == src:
                return True
            if node not in seen:
                seen.add(node)
                pending.extend(model.visible_predecessors[node])
        return False

    _check_publications(readers, writers, model, reaches)

    by_region = defaultdict(list)
    for version, producers in writers.items():
        for src in producers:
            r = model.events[src]["record"]
            if "buffer" in r:
                by_region[str(r["buffer"])].append((version, src, r.get("region")))

    def intersects(a, b):
        if a is None or b is None or a == b:
            return True
        if all(
            isinstance(r, list) and len(r) == 2 and all(type(n) is int for n in r)
            for r in (a, b)
        ):
            return max(a[0], b[0]) < min(a[1], b[1])
        return True  # No evidence for disjoint physical addresses.

    _check_overwrites(by_region, model, intersects, readers, reaches)


def prepare_v3(plan):
    for key in ("id", "title", "when", "revision"):
        field_text(plan, key, "design")
    if "/" in plan["id"] or "/" in plan["revision"]:
        raise ValueError(
            f"{plan['id']}/{plan['revision']}: slash is reserved for references"
        )
    clock = plan.get("clock")
    if clock not in ("logical", "estimated_us", "estimated_cycles"):
        raise ValueError("clock: expected logical, estimated_us or estimated_cycles")
    if clock != "logical" or "reference_frequency_mhz" in plan:
        freq(
            plan.get("reference_frequency_mhz"), f"{plan['id']}.reference_frequency_mhz"
        )
    if clock != "logical":
        field_text(plan, "scenario", plan["id"])
    warnings = names(plan.get("unknowns", []), "unknowns").copy()
    producers = check_graph(plan)
    colliding = set(plan["ops"]) & set(plan["tensors"])
    if colliding:
        raise ValueError(f"{sorted(colliding)}: op IDs collide with tensor IDs")
    for key, spec in plan["ops"].items():
        local_id(dict(spec, id=key), "operation")
    if not plan.get("tasks"):
        raise ValueError("tasks: expected at least one task")
    groups, roles = resource_groups(plan, warnings)
    tasks = check_tasks(plan, groups)
    deps, order = check_edges(plan, tasks)
    model = Schedule(plan, groups, roles, warnings, tasks)
    for key, task in tasks.items():
        if "members" in task:
            names(
                task["members"], f"{key}.members", groups[task["group"]], required=True
            )
    details(model)
    coarse_layout(model, order, deps)
    check_presentation(plan)
    record_graph(model)
    add_edges(model)
    if "schedule_contract" in plan:
        from .data_contract import local_edges

        local_edges(model)
    validate_graph(model)
    check_conflicts(model)
    check_protocols(plan, tasks, producers, model, warnings)
    check_event_versions(model)
    check_semantics(model)
    model.tiling_bindings = match_bindings(model)
    return model


def _check_tensors(plan, semantic, model):
    for key, tensor in plan["tensors"].items():
        for attr in ("name", "dtype"):
            if tensor.get(attr) is not None:
                field_text(tensor, attr, key)
            elif semantic:
                model.warnings.append(f"{key}.{attr}: 未知")
        shape = tensor.get("shape")
        if shape is None:
            if semantic:
                model.warnings.append(f"{key}.shape: 未知")
            continue
        for dim in array(shape, f"{key}.shape"):
            if not (
                type(dim) is int and dim >= 0 or isinstance(dim, str) and dim.strip()
            ):
                raise ValueError(
                    f"{key}.shape: expected nonnegative integer or symbolic dimensions"
                )


def _check_transfer_events(
    entry, where, model, status, op, consumers, tensor, producers, route
):
    for event in names(entry.get("event_ids", []), f"{where}.event_ids", model.events):
        event_ops = set(model.tasks[model.events[event]["task"]]["ops"])
        direct_handoff = (
            status == "direct"
            and op in consumers[tensor]
            and bool(producers[tensor] & event_ops)
            and len(route) >= 2
            and entry.get("reason")
        )
        if op not in event_ops and not direct_handoff:
            raise ValueError(
                f"{where}: {event} does not execute {op} or prove its direct handoff"
            )


def _check_transfers(plan, model):
    producers, consumers = defaultdict(set), defaultdict(set)
    for node in plan["dag"]:
        for tensor in node["inputs"]:
            consumers[tensor].add(node["op"])
        for tensor in node["outputs"]:
            producers[tensor].add(node["op"])
    for entry in array(plan.get("transfer_coverage", []), "transfer_coverage"):
        mapping(entry, "transfer_coverage entry")
        tensor = field_text(entry, "tensor_id", "transfer_coverage")
        op = field_text(entry, "op_id", "transfer_coverage")
        where = f"transfer_coverage {tensor}/{op}"
        if tensor not in plan["tensors"] or op not in plan["ops"]:
            raise ValueError(f"{where}: unknown tensor or operation")
        if op not in (producers[tensor] | consumers[tensor]):
            raise ValueError(
                f"{where}: the operation neither produces nor consumes this tensor"
            )
        route = array(entry.get("route"), f"{where}.route")
        if not route or any(
            not isinstance(level, str) or not level.strip() for level in route
        ):
            raise ValueError(f"{where}.route: expected ordered storage levels")
        status = entry.get("status")
        if status not in ("modeled", "resident", "direct", "unknown"):
            raise ValueError(f"{where}: unknown transfer status {status!r}")
        if "reason" in entry:
            field_text(entry, "reason", where)
        _check_transfer_events(
            entry, where, model, status, op, consumers, tensor, producers, route
        )

        if "bytes" in entry:
            number(entry["bytes"], f"{where}.bytes")


def check_semantics(model):
    plan = model.plan
    semantic = any("op_type" in op for op in plan["ops"].values()) or any(
        "name" in tensor for tensor in plan["tensors"].values()
    )
    for key, op in plan["ops"].items():
        for attr in ("op_type", "role"):
            if attr in op:
                field_text(op, attr, key)
        if "op_type" not in op and semantic:
            model.warnings.append(f"{key}.op_type: 未声明，沿用历史标签")
    _check_tensors(plan, semantic, model)

    _check_transfers(plan, model)
