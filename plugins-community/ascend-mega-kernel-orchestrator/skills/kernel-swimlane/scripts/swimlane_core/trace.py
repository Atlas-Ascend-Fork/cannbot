# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Expand a design schedule into physical-core Chrome Trace Event tracks."""

import argparse
from collections import defaultdict
from itertools import product
import json
from pathlib import Path
import re

from swimlane_core.timebase import flow_point, json_number, number


CORE = re.compile(r"(AIC|AIV)(0|[1-9][0-9]*)\Z")
COLOR = re.compile(r"#[a-fA-F0-9]{6}\Z")
CLOCKS = {
    "logical": "DESIGN | logical ticks (1 tick displayed as 1 us)",
    "estimated_us": "DESIGN | estimated time (us)",
}


def nonempty(value, expected_type, where):
    if not isinstance(value, expected_type) or not value:
        raise ValueError(f"{where}: expected nonempty {expected_type.__name__}")
    if isinstance(value, str) and not value.strip():
        raise ValueError(f"{where}: blank string")
    return value


def field_text(record, key, where):
    return nonempty(record.get(key), str, f"{where}.{key}")


def to_ns(value, where):
    scaled = number(value, where) * 1000
    if scaled >= 2**63:
        raise ValueError(f"{where}: expected a finite, non-negative trace time")
    return scaled


def to_trace_us(ns):
    return json_number(number(ns, "trace time") / 1000)


def _validate_groups(plan):
    groups = nonempty(plan.get("groups"), dict, "groups")
    roles = plan.get("role_tracks", {})
    if not isinstance(roles, dict):
        raise ValueError("role_tracks: expected a map of aggregate tracks")
    for key, label in roles.items():
        if not re.fullmatch(r"ROL(0|[1-9][0-9]*)", key):
            raise ValueError(f"role_tracks: invalid aggregate track {key}")
        nonempty(label, str, key)
    for group, cores in groups.items():
        nonempty(group, str, "group name")
        nonempty(cores, list, f"groups.{group}")
        for core in cores:
            if not isinstance(core, str) or not (CORE.fullmatch(core) or core in roles):
                raise ValueError(f"groups.{group}: invalid physical core {core!r}")
        if len(set(cores)) != len(cores):
            raise ValueError(f"groups.{group}: duplicate physical core")
    return groups


def _validate_classes(plan):
    classes = nonempty(plan.get("classes"), dict, "classes")
    labels = set()
    for kind, style in classes.items():
        nonempty(kind, str, "class name")
        nonempty(style, dict, f"classes.{kind}")
        label = field_text(style, "label", f"classes.{kind}")
        if label in labels:
            raise ValueError(f"classes.{kind}: duplicate label {label!r}")
        labels.add(label)
        if not COLOR.fullmatch(field_text(style, "color", f"classes.{kind}")):
            raise ValueError(f"classes.{kind}.color: expected #RRGGBB")
    return classes


def _validate_dependencies(plan, tasks, bounds, groups):
    if not isinstance(plan.get("dependencies"), list):
        raise ValueError("dependencies: expected a list (use [] for independent tasks)")
    seen = set()
    for dep in plan["dependencies"]:
        nonempty(dep, dict, "dependency")
        src = field_text(dep, "src", "dependency")
        dst = field_text(dep, "dst", "dependency")
        mode = field_text(dep, "mode", "dependency")
        field_text(dep, "reason", "dependency")
        if src not in tasks or dst not in tasks:
            raise ValueError(f"{src} -> {dst}: unknown dependency endpoint")
        if (src, dst) in seen:
            raise ValueError(
                f"duplicate dependency {src} -> {dst}; combine its reasons"
            )
        seen.add((src, dst))
        if bounds.get(src)[1] > bounds.get(dst)[0]:
            raise ValueError(
                f"{src} -> {dst}: consumer starts before producer finishes"
            )
        if mode not in ("all", "zip"):
            raise ValueError(f"{src} -> {dst}: expected all or zip")
        if mode == "zip" and len(groups[tasks[src]["group"]]) != len(
            groups[tasks[dst]["group"]]
        ):
            raise ValueError(f"{src} -> {dst}: zip needs equally sized core lists")


def validate(plan):
    nonempty(plan, dict, "plan")
    field_text(plan, "title", "plan")
    if field_text(plan, "clock", "plan") not in CLOCKS:
        raise ValueError("clock must be logical or estimated_us")
    groups = _validate_groups(plan)

    classes = _validate_classes(plan)

    tasks = {}
    bounds = {}
    reservations = defaultdict(list)
    for task in nonempty(plan.get("tasks"), list, "tasks"):
        nonempty(task, dict, "task")
        name = field_text(task, "id", "task")
        if name in tasks:
            raise ValueError(f"duplicate task id: {name}")
        kind = field_text(task, "kind", name)
        group = field_text(task, "group", name)
        field_text(task, "timing", name)
        if kind not in classes or group not in groups:
            raise ValueError(f"{name}: unknown class {kind!r} or group {group!r}")
        start = to_ns(task.get("start"), f"{name}.start")
        duration = to_ns(task.get("duration"), f"{name}.duration")
        if duration == 0 or start + duration >= 2**63:
            raise ValueError(f"{name}: invalid duration or end timestamp")
        bounds[name] = (start, start + duration)
        tasks[name] = task
        for core in groups[group]:
            reservations[core].append((start, start + duration, name))
    for core, intervals in reservations.items():
        intervals.sort()
        for earlier, later in zip(intervals, intervals[1:]):
            if earlier[1] > later[0]:
                raise ValueError(f"{core}: {earlier[2]} overlaps {later[2]}")

    _validate_dependencies(plan, tasks, bounds, groups)

    return tasks, bounds


def meta(name, tid, args):
    return {"ph": "M", "name": name, "pid": 1, "tid": tid, "args": args}


def _trace_flows(plan, groups, tasks, bounds, roles, events, tids):
    waits = defaultdict(list)
    flow_id = 0
    for dep in plan["dependencies"]:
        src, dst = dep["src"], dep["dst"]
        waits[dst].append(f"{src} ({dep['mode']}): {dep['reason']}")
        from_cores = groups[tasks[src]["group"]]
        to_cores = groups[tasks[dst]["group"]]
        pairs = (
            product(from_cores, to_cores)
            if dep["mode"] == "all"
            else zip(from_cores, to_cores)
        )
        # Bind just inside each X slice. At the boundary another task can own
        # the same core; an exactly coincident arrow can bind to that task.
        departure = json_number(
            flow_point(*(bound / 1000 for bound in bounds[src]), departure=True)
        )
        arrival = json_number(
            flow_point(*(bound / 1000 for bound in bounds[dst]), departure=False)
        )
        for from_core, to_core in pairs:
            flow_id += 1
            common = {
                "cat": "design.dependency",
                "name": dep["reason"],
                "id": flow_id,
                "pid": 1,
                "args": {
                    "src": src,
                    "dst": dst,
                    "mode": dep["mode"],
                    "from_core": roles.get(from_core, from_core),
                    "to_core": roles.get(to_core, to_core),
                },
            }
            events.append(dict(common, ph="s", tid=tids[from_core], ts=departure))
            events.append(dict(common, ph="f", tid=tids[to_core], ts=arrival, bp="e"))
    return waits


def _trace_tasks(tasks, plan, bounds, groups, clock, roles, waits, events, tids):
    for name, task in tasks.items():
        style = plan["classes"][task["kind"]]
        start, end = bounds[name]
        group_cores = groups[task["group"]]
        for index, core in enumerate(group_cores):
            args = {
                key: value
                for key, value in task.items()
                if key not in ("id", "start", "duration")
            }
            args.update(
                task_id=name,
                core=core,
                clock=clock,
                color=style["color"],
                group_index=index,
                group_size=len(group_cores),
                design_start=task["start"],
                design_duration=task["duration"],
            )
            if core in roles:
                args.pop("core")
                args["role"] = roles[core]
                args["resource_scope"] = "aggregate role; individual cores unspecified"
            if waits[name]:
                args["waits_for"] = "\n".join(waits[name])
            events.append(
                {
                    "ph": "X",
                    "name": style["label"],
                    "cat": task["kind"],
                    "pid": 1,
                    "tid": tids[core],
                    "ts": to_trace_us(start),
                    "dur": to_trace_us(end - start),
                    "args": args,
                }
            )


def make_trace(plan):
    tasks, bounds = validate(plan)
    clock = plan["clock"]
    groups = plan["groups"]
    core_names = {core for task in tasks.values() for core in groups[task["group"]]}
    cores = sorted(core_names, key=lambda s: (s[:3], int(s[3:])))
    tids = {core: i + 2 for i, core in enumerate(cores)}
    roles = plan.get("role_tracks", {})
    metadata = [meta("process_name", 1, {"name": f"{CLOCKS[clock]} | {plan['title']}"})]
    for core, tid in tids.items():
        metadata.append(meta("thread_name", tid, {"name": roles.get(core, core)}))
        metadata.append(meta("thread_sort_index", tid, {"sort_index": tid}))

    events = []
    waits = _trace_flows(plan, groups, tasks, bounds, roles, events, tids)

    _trace_tasks(tasks, plan, bounds, groups, clock, roles, waits, events, tids)

    events.sort(key=lambda e: (e["ts"], e["ph"] != "X", e["tid"]))
    return {
        "traceEvents": metadata + events,
        "otherData": {"title": plan["title"], "clock": clock, "axis": CLOCKS[clock]},
    }


def reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("--trace", type=Path, required=True)
    parser.add_argument("--svg", type=Path)
    opts = parser.parse_args()
    try:
        paths = [
            p.resolve() for p in (opts.plan, opts.trace, opts.svg) if p is not None
        ]
        if len(set(paths)) != len(paths):
            raise ValueError("plan, trace, and svg must be distinct files")
        with opts.plan.open(encoding="utf-8-sig") as source:
            plan = json.load(source, object_pairs_hook=reject_duplicate_keys)
        trace = make_trace(plan)
        outputs = {
            opts.trace: json.dumps(trace, ensure_ascii=False, allow_nan=False, indent=2)
        }
        if opts.svg is not None:
            from swimlane_core.render_svg import render_svg

            outputs[opts.svg] = render_svg(plan)
        for path, body in outputs.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body + "\n", encoding="utf-8")
    except (ValueError, OSError) as exc:
        parser.exit(2, f"{parser.prog}: {exc}\n")


if __name__ == "__main__":
    main()
