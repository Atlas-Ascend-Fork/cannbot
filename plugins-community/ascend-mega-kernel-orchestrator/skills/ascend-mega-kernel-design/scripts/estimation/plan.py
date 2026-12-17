# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Associate cost evidence with a fixed v3 plan and track changes between revisions."""

import copy
import re
from collections import Counter, defaultdict

from .records import EVIDENCE, ENGINES, cycles, digest, number, signature
from .plan_semantics import charge_diagnostics, require_semantics
from .service_tiling import attached_diagnostics, local_signature, target_signature


def templates(plan):
    if plan.get("version") != 3:
        raise ValueError("cost binding requires a v3 plan")
    values = plan.get("templates", [plan])
    if not values or len({item.get("id") for item in values}) != len(values):
        raise ValueError("missing templates or duplicate template id")
    return values


def _index_instance(inst, seen, index, template, task):
    for event in inst["events"]:
        if event["id"] in seen:
            raise ValueError(f"duplicate ID {event['id']}")
        seen.add(event["id"])
        index[(template["id"], template["revision"], event["id"])] = (
            template,
            task,
            inst,
            event,
        )


def _index_tasks(template, index):
    members = template["groups"]
    seen = set()
    for task in template["tasks"]:
        if task["id"] in seen:
            raise ValueError(f"duplicate ID {task['id']}")
        seen.add(task["id"])
        for inst in task.get("instances", []):
            if inst["id"] in seen or inst["core"] not in members[task["group"]]:
                raise ValueError(
                    f"duplicate or wrong group member {inst['id']} ({inst['core']})"
                )
            seen.add(inst["id"])
            _index_instance(inst, seen, index, template, task)


def index_events(plan):
    index = {}
    for template in templates(plan):
        if (
            template.get("version") != 3
            or not template.get("id")
            or not template.get("revision")
        ):
            raise ValueError("missing template version, id or revision")
        _index_tasks(template, index)

    return index


def priced_request(request, entry):
    template, task, inst, event = entry
    ref = request["ref"]
    mismatch = task["id"] != ref["task"] or inst["core"] != ref["core"]
    if request["scope"] != "service" or mismatch or event.get("kind") != "service":
        raise ValueError(f"{event['id']}: wrong fixed service, task or core")
    if event.get("work_signature") != digest(request["work"]):
        raise ValueError(f"{event['id']}: fixed work_signature mismatch")
    expected = local_signature(template, task, inst, event)
    if request.get("tiling_signature", expected) != expected:
        raise ValueError(f"{event['id']}: stale local tiling signature in the request")
    work = request["work"]
    if work.get("kind") == "move" and any(
        k in event and k in work and event[k] != work[k] for k in ("bytes", "route")
    ):
        raise ValueError(
            f"{event['id']}: move workload disagrees with physical event bytes or route"
        )
    return {**request, "tiling_signature": expected}


def freeze_service_requests(plan, requests):
    require_semantics(plan, check_costs=False)
    index = index_events(plan)
    result = []
    for request in requests:
        if request.get("scope") == "service" and "ref" in request:
            ref = request["ref"]
            key = (ref["template"], ref["revision"], ref["event"])
            if key not in index:
                raise ValueError(f"{'/'.join(key)}: missing service for frozen pricing")
            if "tiling_plan" in index[key][0]:
                request = priced_request(request, index[key])
        result.append(request)
    return result


def _request_results(results, requests):
    rows = {}
    for result in results:
        rid = result.get("request_id")
        if rid in rows:
            raise ValueError(f"duplicate result request_id {rid}")
        rows[rid] = result
    expected = {row["request_id"] for row in requests}
    if len(expected) != len(requests) or expected != set(rows):
        raise ValueError("requests and results must have the same unique request IDs")
    return rows


def _bind_window(request, plan, row, index, fixed_windows):
    if request["work"]["plan_sha256"] != digest(plan):
        raise ValueError(f"{request['request_id']}: fixed window plan digest mismatch")
    if row["status"] == "ok":
        check_window(index, request, row)
        fields = (
            "cost_id",
            "plan_sha256",
            "coverage",
            "attributed_events",
            "raw",
            "source_value",
            "source_unit",
            "source_frequency_mhz",
            "tool",
        )
        fixed_windows[request["request_id"]] = {key: row[key] for key in fields}

    else:
        fixed_windows[row["request_id"]] = {
            "status": row["status"],
            "reason": row["reason"],
        }


def _binding_target(request, index, bound, row):
    ref = request["ref"]
    key = (ref["template"], ref["revision"], ref["event"])
    if key not in index or key in bound:
        raise ValueError(f"{'/'.join(key)}: missing or repeated binding")
    template, task, inst, event = index[key]
    if (task["id"], inst["core"], event.get("kind")) != (
        ref["task"],
        ref["core"],
        "service",
    ):
        raise ValueError(
            f"{'/'.join(key)}: task, physical core or service kind mismatch"
        )
    if event.get("work_signature") != digest(request["work"]):
        raise ValueError(f"{'/'.join(key)}: fixed work_signature mismatch")
    hardware = request["hardware"]
    if isinstance(template.get("hardware"), dict) and template["hardware"] != hardware:
        raise ValueError(f"{'/'.join(key)}: hardware snapshot mismatch")
    if template.get("reference_frequency_mhz") is not None and (
        number(template["reference_frequency_mhz"], "plan frequency", True)
        != number(hardware["reference_frequency_mhz"], "reference frequency", True)
    ):
        raise ValueError(f"{'/'.join(key)}: reference frequency mismatch")
    bound.add(key)
    if (
        row.get("ref") != ref
        or row.get("scope") != request["scope"]
        or row.get("hardware") != hardware
    ):
        raise ValueError(f"{'/'.join(key)}: result identity mismatch")
    return key, template, event, hardware


def _check_service_result(request, index, key, template, row, event):
    if "tiling_plan" in template:
        request = priced_request(request, index[key])
        if row.get("tiling_signature") != request["tiling_signature"]:
            raise ValueError(
                f"{'/'.join(key)}: missing or stale service tiling signature; price with batch --plan"
            )
    if row["scope"] != "service" or row["evidence"] not in EVIDENCE - {"unknown"}:
        raise ValueError(
            f"{'/'.join(key)}: only a known service can bind to a service event"
        )
    if ENGINES.get(event["engine"].upper()) != row.get("engine"):
        raise ValueError(f"{'/'.join(key)}: engine mismatch")
    if row.get("work_signature") != digest(
        {k: v for k, v in request["work"].items() if k != "charge_id"}
    ):
        raise ValueError(f"{'/'.join(key)}: result work signature mismatch")
    # Keep the transaction on the event across batches. A cached price can
    # legitimately be reused for distinct tiles, cores and iterations.
    charge = request["work"].get("charge_id")
    if row.get("charge_id", charge) != charge:
        raise ValueError(f"{'/'.join(key)}: result charge_id mismatch")
    if charge is not None:
        if event.setdefault("charge_id", charge) != charge:
            raise ValueError(f"{'/'.join(key)}: event charge_id mismatch")
    if template["clock"] != "logical" and (
        (template.get("scenario") == "synthetic") != (row["evidence"] == "synthetic")
        or event.get("cost", {}).get("evidence") not in {row["evidence"]}
    ):
        raise ValueError(
            f"{'/'.join(key)}: mixed timing evidence; use a logical plan for local services"
        )
    cost_id = row["cost_id"]
    if not re.fullmatch("[0-9a-f]{64}", cost_id) or cost_id != signature(
        request, row["tool"]
    ):
        raise ValueError(f"{'/'.join(key)}: invalid cost_id")
    return request, cost_id


def _set_event_cost(row, template, request, hardware, key, event):
    fields_to_copy = (
        "cost_id",
        "source",
        "evidence",
        "version",
        "scope",
        "source_unit",
        "source_value",
        "source_frequency_mhz",
        "service_cycles",
        "includes",
        "excludes",
        "coverage",
        "assumptions",
    )
    record = {name: row[name] for name in fields_to_copy if name in row}
    if "tiling_plan" in template:
        record["tiling_signature"] = request["tiling_signature"]
    record["hardware"] = row["tool"]["hardware"]
    expected_cycles = cycles(
        row["source_value"],
        row["source_unit"],
        row.get("source_frequency_mhz"),
        hardware["reference_frequency_mhz"],
    )
    if number(row["service_cycles"], "service cycles") != expected_cycles:
        raise ValueError(f"{'/'.join(key)}: inconsistent cost clock")
    event["cost"] = {
        **record,
        **{
            field: json_number(record[field])
            for field in ("source_value", "service_cycles")
        },
    }
    event["cost"]["event_work_signature"] = event["work_signature"]
    if "tiling_plan" not in template:
        event["cost"]["target_signature"] = target_signature(template)
    return record


def _record_cost(costs, cost_id, record, row, key):
    previous = costs.setdefault(
        cost_id,
        {
            **record,
            "tool": row["tool"],
            "raw": row["raw"],
            "work_signature": row["work_signature"],
            "events": [],
        },
    )
    if any(previous.get(field) != value for field, value in record.items()):
        raise ValueError(f"{'/'.join(key)}: conflicting cost ID")
    previous["events"].append("/".join(key))


def _bind_service(request, index, bound, row, costs):
    if "ref" not in request:
        return
    key, template, event, hardware = _binding_target(request, index, bound, row)

    if row["status"] != "ok":
        template.setdefault("unknowns", []).append(f"{'/'.join(key)}: {row['reason']}")
        return
    request, cost_id = _check_service_result(request, index, key, template, row, event)

    record = _set_event_cost(row, template, request, hardware, key, event)

    _record_cost(costs, cost_id, record, row, key)


def _check_bindings(index, output):
    for key, (template, _, _, event) in index.items():
        if event["kind"] == "service" and event.get("cost", {}).get("evidence") in (
            None,
            "unknown",
        ):
            gap = f"{'/'.join(key)}: service duration uncovered"
            if gap not in template.setdefault("unknowns", []):
                template["unknowns"].append(gap)
    for template in templates(output):
        conflict = next(charge_diagnostics(template), None)
        if conflict:
            raise ValueError(f"{conflict['path']}: {conflict['message']}")
        stale = attached_diagnostics(template)
        if stale:
            raise ValueError(f"{stale[0]['path']}: {stale[0]['message']}")


def attach(plan, requests, results, use_window=None):
    require_semantics(plan, check_costs=False)
    output = copy.deepcopy(plan)
    index = index_events(output)
    rows = _request_results(results, requests)

    bound, costs, fixed_windows = set(), {}, {}
    for request in requests:
        row = rows.get(request["request_id"])
        if request["scope"] in {"window", "plan"}:
            _bind_window(request, plan, row, index, fixed_windows)

            continue
        _bind_service(request, index, bound, row, costs)

    if use_window is not None:
        window = rows.get(use_window)
        if use_window not in fixed_windows or not window or window["status"] != "ok":
            raise ValueError("requested fixed window has no successful bound result")
        selected = next(
            request for request in requests if request["request_id"] == use_window
        )
        if selected["scope"] != "plan":
            raise ValueError("full timing needs a plan-scope request")
        apply_full_timing(index, selected, window)
    _check_bindings(index, output)

    return output, {
        "version": 3,
        "input_plan_sha256": digest(plan),
        "plan_sha256": digest(output),
        "costs": costs,
        "fixed_windows": fixed_windows,
    }


def json_number(value):
    decimal = number(value, "plan cost")
    return int(decimal) if decimal == decimal.to_integral_value() else float(decimal)


def _complete_window(row, index):
    coverage = row["coverage"]
    observed = row["attributed_events"]
    identities = {tuple(ref.split("/")) for ref in observed}
    if not identities or len({key[:2] for key in identities}) != 1:
        raise ValueError("a full timeline must identify exactly one template")
    template_id = next(iter(identities))[:2]
    template = index[next(iter(identities))][0]
    missing = (
        coverage["scope"] != "all_physical_engines"
        or coverage["unpriced_notifications"]
        or coverage["mapped"] != coverage["trace_events"]
    )
    approximate = (
        row["evidence"] != "analytical" or template.get("scenario") == "synthetic"
    )
    tasks = {index[key][1]["id"] for key in identities}
    unmapped = any(
        not task.get("instances") or task["id"] not in tasks
        for task in template["tasks"]
    )
    incomplete = identities != {key for key in index if key[:2] == template_id}
    if any((missing, approximate, unmapped, incomplete)):
        raise ValueError(
            "incomplete, unpriced or unverified trace cannot replace the logical time axis"
        )
    return identities, template, observed


def _check_task_order(template, tasks):
    for edge in template.get("dependencies", []):
        left, right = tasks[edge["src"]], tasks[edge["dst"]]
        if edge.get("mode") == "zip":
            raise ValueError("full timing currently requires event-level zip mapping")
        if max(item[2] for item in left) > min(item[1] for item in right):
            raise ValueError(
                f"{edge['src']} -> {edge['dst']}: fixed trace violates task dependency"
            )


def apply_full_timing(index, request, row):
    identities, template, observed = _complete_window(row, index)

    # The fixed input still controls task layout and synchronization. Apply
    # absolute boundaries only after validating event/resource order.
    ref_mhz = request["hardware"]["reference_frequency_mhz"]
    source_mhz = row["source_frequency_mhz"]
    span = cycles(row["source_value"], "cycle", source_mhz, ref_mhz)
    intervals = {}
    tasks = defaultdict(list)
    for key in identities:
        _, task, inst, event = index[key]
        original = observed["/".join(key)]
        start = cycles(original["start"], "cycle", source_mhz, ref_mhz)
        duration = cycles(original["duration"], "cycle", source_mhz, ref_mhz)
        end = start + duration
        if end > span:
            raise ValueError(f"{'/'.join(key)}: event exceeds model window")
        tasks[task["id"]].append((inst["core"], start, end))
        intervals[key] = (start, end, duration)
    _check_task_order(template, tasks)

    for key, (start, _, duration) in intervals.items():
        event = index[key][3]
        event["start"], event["duration"] = json_number(start), json_number(duration)
        if event.get("cost", {}).get("evidence") in (None, "unknown"):
            event["cost"] = {
                "cost_id": row["cost_id"],
                "evidence": row["evidence"],
                "source": row["source"],
                "version": row["version"],
                "scope": "fixed plan trace",
            }
    for task in template["tasks"]:
        for container in [task, *task["instances"]]:
            # Explicit boxes are derived from current subevents by the renderer.
            container.pop("start", None)
            container.pop("duration", None)
    template["clock"] = "estimated_cycles"
    template["scenario"] = template.get("scenario") or "nominal"


def matching_engine(engine, event):
    return ENGINES.get(engine) is not None and ENGINES.get(engine) == ENGINES.get(
        event["engine"].upper()
    )


def _physical_track(index, key, actual, ref):
    template, _, inst, event = index[key]
    engine = actual["tid"].replace("MTE2_AIV", "MTE2").replace("MTE2_AIC", "MTE2")
    group, kind, lane = re.fullmatch(r"g(\d+):(AIC|AIV):(\d+)", actual["pid"]).groups()
    core_index = int(group) if kind == "AIC" else 2 * int(group) + int(lane)
    invalid_lane = lane not in ({"0"} if kind == "AIC" else {"0", "1"})
    invalid_service = (
        f"{kind}{core_index}" != inst["core"] or event["kind"] != "service"
    )
    if invalid_lane or invalid_service or not matching_engine(engine, event):
        raise ValueError(f"{ref}: physical core, engine or service kind differs")
    return template, inst, event, engine


def _check_interval_order(order, index, intervals):
    for events in order.values():
        events.sort()
        for prev, curr in zip(events, events[1:]):
            if prev[2] > curr[1]:
                raise ValueError(
                    f"{prev[3]} / {curr[3]}: fixed trace overlaps or changes resource order"
                )
    for key, (template, _, _, _) in index.items():
        if key not in intervals:
            continue
        for edge in template.get("event_dependencies", []):
            if edge["src"] != key[-1]:
                continue
            following = (*key[:2], edge["dst"])
            if following in intervals and intervals[key][1] > intervals[following][0]:
                raise ValueError(
                    f"{key[-1]} -> {edge['dst']}: fixed trace violates dependency"
                )


def check_window(index, request, row):
    work = request["work"]
    mismatch = (
        row.get("scope") != request["scope"]
        or row.get("hardware") != request["hardware"]
    )
    if mismatch:
        raise ValueError("fixed window result identity mismatch")
    if (
        row.get("plan_sha256") != work["plan_sha256"]
        or row["cost_id"] != signature(request, row["tool"])
        or row.get("work_signature")
        != digest({k: v for k, v in work.items() if k != "charge_id"})
    ):
        raise ValueError("fixed window result identity mismatch")
    if set(row["attributed_events"]) != set(work["events"]):
        raise ValueError("fixed window event coverage differs from the declaration")
    intervals = {}
    order = defaultdict(list)
    for ref, actual in row["attributed_events"].items():
        if any(actual[key] != value for key, value in work["events"][ref].items()):
            raise ValueError(f"{ref}: fixed trace selector mismatch")
        key = tuple(ref.split("/"))
        if key not in index:
            raise ValueError(f"{ref}: fixed trace event is absent from plan")
        template, inst, event, engine = _physical_track(index, key, actual, ref)

        source = row["source_frequency_mhz"]
        expected_clock = request["hardware"]["reference_frequency_mhz"]
        if number(
            template.get("reference_frequency_mhz"), "plan frequency", True
        ) != number(expected_clock, "reference frequency", True):
            raise ValueError(f"{ref}: reference frequency mismatch")
        start = cycles(actual["start"], "cycle", source, expected_clock)
        end = start + cycles(actual["duration"], "cycle", source, expected_clock)
        intervals[key] = (start, end)
        resource = event.get(
            "resource_id", (inst["core"], ENGINES[engine], event.get("channel"))
        )
        order[(*key[:2], resource)].append(
            (number(event["start"], "fixed planned start"), start, end, ref)
        )
    _check_interval_order(order, index, intervals)


def select_template(plan, template=None):
    options = templates(plan)
    if template is None and len(options) == 1:
        return options[0]
    for item in options:
        if item["id"] == template:
            return item
    raise ValueError("select an existing template with --template ID")


def _changed_services(previous, current):
    old_mapping, mapping = index_events(previous), index_events(current)

    def selected(events):
        return {
            event_id: (inst, event)
            for (_, _, event_id), (_, _, inst, event) in events.items()
        }

    old, new = selected(old_mapping), selected(mapping)
    costs = []
    changed = []
    for event_id in sorted(old.keys() | new.keys()):
        before, after = old.get(event_id), new.get(event_id)
        if (
            before is None
            or after is None
            or (before[0]["core"], before[1]) != (after[0]["core"], after[1])
        ):
            changed.append(event_id)
        if not before:
            continue
        if (
            not after
            or before[0]["core"] != after[0]["core"]
            or any(
                before[1].get(k) != after[1].get(k)
                for k in ("work_signature", "engine", "cost")
            )
        ):
            cost = before[1].get("cost", {}).get("cost_id")
            if cost:
                costs.append(cost)
    return changed, costs, old_mapping, mapping


def _affected_tasks(changed, current, sample, old_mapping, mapping):
    related = set(changed)
    edges = current.get("event_dependencies", [])
    while True:
        consumers = {edge["dst"] for edge in edges if edge["src"] in related} - related
        if not consumers:
            break
        related.update(consumers)
    sample("changed_events", changed)
    affected = set()
    for events in (old_mapping, mapping):
        for (_, _, eid), (_, task, _, _) in events.items():
            if eid in related:
                affected.add(task["id"])
    sample("affected_tasks", sorted(affected))


def feedback(plan, template=None, previous=None):
    """Return a bounded change summary directly from the frozen plan."""
    current = select_template(plan, template)
    semantics = require_semantics(current)
    output = {"id": current["id"], "revision": current["revision"]}

    def sample(key, rows):
        output[key] = rows[:8]
        if len(rows) > 8:
            output.setdefault("omitted", {})[key] = len(rows) - 8

    sample("unknowns", current.get("unknowns", []))
    if semantics:
        sample("semantic_diagnostics", semantics)
    if previous is not None:
        previous = select_template(previous, current["id"])
        if previous.get("repeat") or current.get("repeat"):
            raise ValueError("use swimlane.py query PLAN diff OTHER for repeated tasks")
        if any(
            previous.get(k) != current.get(k)
            for k in ("clock", "reference_frequency_mhz", "scenario")
        ):
            raise ValueError(
                "revision comparison requires matching clock, frequency and scenario"
            )
        changed_plan = digest(previous) != digest(current)
        if previous["revision"] == current["revision"] and changed_plan:
            raise ValueError("different plans must use different revisions")
        changed, costs, old_mapping, mapping = _changed_services(previous, current)

        _affected_tasks(changed, current, sample, old_mapping, mapping)

        counted = Counter(costs)
        output["affected_cost_references"] = dict(counted.most_common(8))
        if len(counted) > 8:
            output.setdefault("omitted", {})["affected_cost_references"] = (
                len(counted) - 8
            )
        output["recompute_timeline"] = changed_plan
    return output
