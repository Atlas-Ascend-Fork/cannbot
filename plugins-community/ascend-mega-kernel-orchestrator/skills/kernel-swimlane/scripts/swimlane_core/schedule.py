# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Materialize v3 event times without guessing hardware arbitration or visibility."""

from collections import defaultdict
from copy import deepcopy
from fractions import Fraction

from .data_contract import contract_of, declarations
from .schema import (
    array,
    check_edges,
    check_graph,
    check_tasks,
    field_text,
    mapping,
    names,
    resource_groups,
    topological,
)
from .model import Schedule, check_conflicts, details, occupies
from .timebase import fraction_literal, number, service_duration
from .validation_error import ScheduleError


def fail(code, where, message, **objects):
    raise ScheduleError(
        "SCHEDULE_" + code, f"{where}: {message}", location=where, objects=objects
    )


def _expand_event_cost(event, table, derived):
    if "cost_ref" not in event:
        return
    key = field_text(event, "cost_ref", event.get("id", "event"))
    path = f"{event.get('id', 'event')}.cost_ref"
    if key not in table:
        fail("COST_REF", path, f"unknown cost {key!r}")
    if key in derived and event.get("kind") != "service":
        fail("COST_REF", path, "a derived price applies only to a service")
    if "cost" in event or "duration" in event:
        fail("COST_REF", path, "choose cost_ref or inline cost and duration")
    event.pop("cost_ref")
    event.update(deepcopy(table[key]))


def expand_costs(plan):
    table = mapping(plan.pop("cost_table", {}), "cost_table")
    derived = set()
    for key, row in table.items():
        path = f"cost_table.{key}"
        if set(mapping(row, path)) not in ({"duration", "cost"}, {"cost"}):
            fail("COST", path, "expected cost and optional duration")
        cost = mapping(row["cost"], f"{path}.cost")
        if "duration" not in row:
            duration = service_duration(cost, plan, f"{path}.cost")
            if duration is None:
                fail("COST", path, "supply duration or a quantitative service price")
            # Schedule with the exact decimal that the fixed plan will store.
            # Rounding each parent and child separately can break their envelope.
            row["duration"] = Fraction(fraction_literal(duration))
            derived.add(key)
        number(row["duration"], f"{path}.duration", positive=True)
    for task in plan.get("tasks", []):
        for instance in task.get("instances", []):
            for event in instance.get("events", []):
                _expand_event_cost(event, table, derived)


def instances(model, task):
    """Use the v3 group/member order for zip, independent of instance list order."""
    by_core = {}
    key = task["id"]
    if "members" in task:
        names(
            task["members"],
            key + ".members",
            model.groups[task["group"]],
            required=True,
        )
    for inst in array(task.get("instances", []), key + ".instances"):
        iid = field_text(inst, "id", key)
        core = field_text(inst, "core", iid)
        if core in by_core or core not in model.members(task):
            fail("MEMBER", iid, f"duplicate or undeclared core {core}")
        by_core[core] = inst
    if not by_core:
        fail("INSTANCE", key, "earliest mode needs explicit instances and events")
    return [by_core[c] for c in model.members(task) if c in by_core]


def _instance_rules(inst, events, iid, parents, begin, end):
    for event in inst["events"]:
        eid = field_text(event, "id", iid)
        if eid in events:
            fail("ID", eid, "duplicate event")
        if "start" in event:
            fail("MIXED", eid, "use release_at for an earliest start constraint")
        if event.get("kind") == "instant":
            event.setdefault("duration", 0)
        if event.get("kind") == "wait":
            if not event.get("wait_for"):
                fail("WAIT", eid, "declare completion signal(s) in wait_for")
            event.setdefault("duration", 0)
        if "duration" not in event:
            fail("DURATION", eid, "supply a duration or cost_ref")
        events[eid] = event
        parents[eid].add(begin)
        parents[end].add(eid)


def rule_graph(model):
    # Virtual instance boundaries avoid event cross-products on all/zip joins.
    events, parents, participants = {}, defaultdict(set), {}
    for key, task in model.tasks.items():
        if "start" in task or "duration" in task:
            fail("MIXED", key, "task bounds must follow their children")
        participants[key] = []
        for inst in instances(model, task):
            iid = inst["id"]
            if "start" in inst or "duration" in inst:
                fail("MIXED", iid, "instance bounds must follow their children")
            begin, end = ("begin", iid), ("end", iid)
            participants[key].append((begin, end))
            parents[begin] = set()
            parents["done", key].add(end)
            if not array(inst.get("events"), iid + ".events"):
                fail("INSTANCE", iid, "empty event list")
            _instance_rules(inst, events, iid, parents, begin, end)

    for edge in model.plan["dependencies"]:
        src, dst = edge["src"], edge["dst"]
        before, after = participants[src], participants[dst]
        if edge["mode"] == "zip" and len(before) != len(after):
            fail("ZIP", f"{src} -> {dst}", "participating group sizes differ")
        for index, (begin, _) in enumerate(after):
            parents[begin].add(
                ("done", src) if edge["mode"] == "all" else before[index][1]
            )
    return events, parents


def add_orders(plan, events, parents, orders):
    edges = array(plan.setdefault("event_dependencies", []), "event_dependencies")
    pairs = set()
    for i, row in enumerate(array(orders, "scheduling.resource_orders")):
        path = f"scheduling.resource_orders[{i}]"
        names(row, path, events)
        if len(row) < 2:
            fail("ORDER", path, "expected at least two distinct event IDs")
        for src, dst in zip(row, row[1:]):
            pairs.add((src, dst))

    def connect(edge, where):
        src, dst = edge.get("src"), edge.get("dst")
        if src not in events or dst not in events:
            fail("ENDPOINT", where, f"unknown endpoint in {src} -> {dst}")
        parents[dst].add(src)
        return src, dst

    present = {
        connect(edge, f"event_dependencies[{i}]") for i, edge in enumerate(edges)
    }
    for src, dst in sorted(pairs - present):
        # An engine queue is an order constraint, never a publication proof.
        parents[dst].add(src)
        edges.append(dict(src=src, dst=dst, type="order", reason="resource order"))
    for edge, path in declarations(contract_of(plan) or {}, "local_orders"):
        connect(edge, path)
    return pairs


def solve(events, parents):
    # Signal edges constrain wait COMPLETION, separately from issue dependencies.
    signals = {}
    arcs = [(s, d) for d, sources in parents.items() for s in sources]
    for eid, event in events.items():
        if "wait_for" in event:
            ids = event["wait_for"]
            if event["kind"] != "wait":
                fail("WAIT", eid, "wait_for is only valid on waits")
            signals[eid] = names(
                [ids] if isinstance(ids, str) else ids,
                eid + ".wait_for",
                events,
                required=True,
            )
            arcs.extend((s, eid) for s in signals[eid])
    try:
        order = topological(parents, arcs, "rule graph")
    except ValueError as exc:
        fail("CYCLE", "scheduling", str(exc))

    completed = {}
    for key in order:
        ready = max((completed.get(src) for src in parents[key]), default=0)
        if key not in events:
            completed[key] = ready
            continue
        event = events[key]
        start = max(ready, number(event.pop("release_at", 0), key + ".release_at"))
        end = start + number(event["duration"], key + ".duration")
        if key in signals:
            end = max(end, max(completed.get(s) for s in signals[key]))
        event["start"], event["duration"] = start, end - start
        completed[key] = end


def earliest(plan, orders):
    groups, roles = resource_groups(plan, [])
    check_graph(plan)
    tasks = check_tasks(plan, groups)
    plan.setdefault("dependencies", [])
    check_edges(plan, tasks)
    model = Schedule(plan, groups, roles, [], tasks)
    events, parents = rule_graph(model)
    pairs = add_orders(plan, events, parents, orders)
    solve(events, parents)
    # Reuse v3 envelope, engine alias, channel and resource_id interpretation.
    details(model)
    for src, dst in sorted(pairs):
        if (
            not occupies(events[src])
            or not occupies(events[dst])
            or model.events[src]["resource"] != model.events[dst]["resource"]
        ):
            fail(
                "ORDER",
                "scheduling.resource_orders",
                f"{src} and {dst} must use the same exclusive resource",
            )
    model.records.update(model.events)
    check_conflicts(model)


def _check_fixed_events(inst):
    for event in inst.get("events", []):
        if "release_at" in event:
            fail(
                "MIXED",
                event["id"],
                "release_at requires earliest mode",
            )


def _check_fixed(plan):
    for task in plan.get("tasks", []):
        for inst in task.get("instances", []):
            _check_fixed_events(inst)


def resolve(raw):
    """Return one expanded plan. Call the standard validator for semantic proofs."""
    from .plan import expand

    try:
        plan = expand(mapping(raw, "plan"))
        if "templates" in plan:
            fail("TEMPLATE", "templates", "resolve one template at a time")
        if plan.get("version") != 3:
            if "scheduling" in plan or "cost_table" in plan:
                fail("VERSION", "version", "rule plans require v3")
            return plan
        rules = mapping(plan.pop("scheduling", {"mode": "fixed"}), "scheduling")
        expand_costs(plan)
        if rules == {"mode": "fixed"}:
            _check_fixed(plan)

            return plan
        if rules.get("mode") != "earliest" or set(rules) - {"mode", "resource_orders"}:
            fail(
                "RULES", "scheduling", "expected fixed or earliest with resource_orders"
            )
        earliest(plan, rules.get("resource_orders", []))
        return plan
    except ScheduleError:
        raise
    except (TypeError, ValueError, KeyError, AttributeError) as exc:
        raise ScheduleError(
            "SCHEDULE_INPUT", f"plan: {exc}", location="plan", objects={}
        ) from exc
