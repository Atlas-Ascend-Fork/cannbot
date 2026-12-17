# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Validate a logical design, schedule its tasks, and adapt them to Perfetto."""

from collections import defaultdict
from copy import deepcopy
from heapq import heappop, heappush

from .trace import CLOCKS, COLOR, CORE, field_text, to_ns, to_trace_us, validate


DEP_TYPES = {"data", "publish", "join", "release", "barrier", "order"}


def mapping(value, path):
    if not isinstance(value, dict):
        raise ValueError(f"{path}: expected an object")
    return value


def array(value, path):
    if not isinstance(value, list):
        raise ValueError(f"{path}: expected an array")
    return value


def names(value, path, allowed=None, required=False):
    items = array(value, path)
    if required and not items:
        raise ValueError(f"{path}: expected at least one identifier")
    for item in items:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{path}: expected nonempty string identifiers")
        if allowed is not None and item not in allowed:
            raise ValueError(f"{path}: unknown reference {item!r}")
    if len(set(items)) != len(items):
        raise ValueError(f"{path}: duplicate identifier")
    return items


def topological(ids, pairs, label):
    """Stable order among unrelated nodes. Parallel edges impose one constraint."""
    order = {name: index for index, name in enumerate(ids)}
    outgoing = defaultdict(set)
    indegree = {name: 0 for name in order}
    for before, after in pairs:
        if after not in outgoing[before]:
            outgoing[before].add(after)
            indegree[after] += 1
    ready = []
    for name, degree in indegree.items():
        if degree == 0:
            heappush(ready, (order[name], name))
    result = []
    while ready:
        _, name = heappop(ready)
        result.append(name)
        for after in outgoing[name]:
            indegree[after] -= 1
            if indegree[after] == 0:
                heappush(ready, (order[after], after))
    if len(result) != len(order):
        blocked = [k for k, v in indegree.items() if v][:8]
        raise ValueError(f"{label}: cyclic dependency involving {blocked}")
    return result


def _check_styles(ops, plan, tensors):
    for op, style in ops.items():
        mapping(style, op)
        if plan.get("version") == 3 and "op_type" in style:
            style.setdefault("label", field_text(style, "op_type", op))
        field_text(style, "label", op)
        if not COLOR.fullmatch(field_text(style, "color", op)):
            raise ValueError(f"{op}: expected #RRGGBB")
    for name, tensor in tensors.items():
        mapping(tensor, name)
        if plan.get("version") == 3 and "name" in tensor:
            tensor.setdefault("label", field_text(tensor, "name", name))
        field_text(tensor, "label", name)
        if tensor.get("kind") not in ("input", "intermediate", "output"):
            raise ValueError(f"{name}: invalid tensor kind")
    if not any(t["kind"] == "output" for t in tensors.values()):
        raise ValueError(
            "tensors: identify at least one public output or updated state"
        )


def check_graph(plan):
    ops = mapping(plan.get("ops"), "ops")
    tensors = mapping(plan.get("tensors"), "tensors")
    if not ops or not tensors:
        raise ValueError("ops and tensors must be nonempty")
    _check_styles(ops, plan, tensors)

    parents = {}
    uses = []
    covered = set()
    for row in array(plan.get("dag"), "dag"):
        mapping(row, "dag entry")
        op = field_text(row, "op", "dag")
        if op not in ops or op in covered:
            raise ValueError(f"dag: unknown or repeated op {op}")
        covered.add(op)
        for name in names(row.get("inputs"), f"{op}.inputs", tensors):
            uses.append((name, op))
        for name in names(row.get("outputs"), f"{op}.outputs", tensors, required=True):
            if name in parents or tensors[name]["kind"] == "input":
                raise ValueError(f"{op}: tensor {name} needs a distinct output version")
            parents[name] = op
    if covered != set(ops):
        raise ValueError(f"dag: missing op entries {sorted(set(ops) - covered)}")
    for name, tensor in tensors.items():
        if tensor["kind"] != "input" and name not in parents:
            raise ValueError(f"dag: {name} has no producer")
    topological(ops, ((parents.get(t), op) for t, op in uses if t in parents), "dag")
    return parents


def resource_groups(plan, warnings):
    groups = mapping(plan.get("groups"), "groups")
    effective = dict(groups)
    role_tracks = {}
    for group, cores in groups.items():
        names(cores, f"groups.{group}", required=True)
        for core in cores:
            if not CORE.fullmatch(core):
                raise ValueError(f"{group}: unknown core {core!r}")
    for i, (key, role) in enumerate(mapping(plan.get("roles", {}), "roles").items()):
        mapping(role, key)
        if key in groups or role.get("unit") not in ("AIC", "AIV", "sync"):
            raise ValueError(
                f"roles.{key}: expected a distinct role and unit AIC, AIV or sync"
            )
        label = field_text(role, "label", key)
        track = f"ROL{i}"
        role_tracks[track] = f"{role['unit']} · {label}（角色，未展开）"
        effective[key] = [track]
    if role_tracks:
        warnings.append(
            "角色未展开，仅能核验角色级依赖；逐核归属、竞争与参与者覆盖待确认。"
        )
    return effective, role_tracks


def check_tasks(plan, groups):
    tasks = {}
    covered = set()
    for item in array(plan.get("tasks"), "tasks"):
        mapping(item, "task")
        key = field_text(item, "id", "task")
        if key in tasks:
            raise ValueError(f"duplicate task id {key}")
        mapped = names(item.get("ops"), f"{key}.ops", plan["ops"])
        covered.update(mapped)
        field_text(item, "phase", key)
        group = field_text(item, "group", key)
        if group not in groups:
            raise ValueError(f"{key}: unknown group {group}")
        for attr in ("reads", "writes"):
            names(item.get(attr, []), f"{key}.{attr}")
        if "label" not in item:
            item["label"] = " + ".join(plan["ops"][op]["label"] for op in mapped) or key
        field_text(item, "label", key)
        tasks[key] = item
    if covered != set(plan["ops"]):
        raise ValueError(
            f"tasks: missing computation(s) {sorted(set(plan['ops']) - covered)}"
        )
    return tasks


def check_edges(plan, tasks, groups=None):
    parents = defaultdict(list)
    seen = set()
    for dep in array(plan.get("dependencies"), "dependencies"):
        mapping(dep, "dependency")
        src = field_text(dep, "src", "dependency")
        dst = field_text(dep, "dst", "dependency")
        path = f"{src} -> {dst}"
        if src not in tasks or dst not in tasks:
            raise ValueError(f"{path}: unknown task")
        if (src, dst) in seen:
            raise ValueError(f"{path}: duplicate edge; describe its roles in reason")
        seen.add((src, dst))
        if dep.get("type") not in DEP_TYPES:
            raise ValueError(f"{path}: unknown dependency type")
        if dep.get("mode") not in ("all", "zip"):
            raise ValueError(f"{path}: mode must be all or zip")
        if dep["mode"] == "zip" and groups is not None:
            if len(groups[tasks[src]["group"]]) != len(groups[tasks[dst]["group"]]):
                raise ValueError(f"{path}: zip requires equally sized groups")
        field_text(dep, "reason", path)
        parents[dst].append(dep)
    return parents, topological(tasks, seen, "schedule")


def _reserve_slot(earliest, groups, task, reservations, duration):
    start = earliest
    members = groups[task["group"]]
    busy = sorted({entry for core in members for entry in reservations[core]})
    for left, right in busy:
        if start + duration <= left:
            break
        if start < right:
            start = right
    task["start"] = to_trace_us(start)
    for core in members:
        reservations[core].append((start, start + duration))
    return start


def _check_timing_fields(plan, task, key):
    if plan["clock"] == "estimated_us":
        for field in ("start", "duration", "timing"):
            if field not in task:
                raise ValueError(f"{key}: estimated_us needs explicit {field}")


def lay_out(plan, tasks, parents, order, groups):
    """Place logical work around fixed reservations without introducing protocol edges."""
    reservations = defaultdict(list)
    ends = {}
    explicit = set()
    for key, task in tasks.items():
        _check_timing_fields(plan, task, key)

        task.setdefault("timing", "逻辑刻度，表示一种可行排布")
        duration = to_ns(task.setdefault("duration", 1), f"{key}.duration")
        if duration <= 0:
            raise ValueError(f"{key}: duration must be positive")
        if "start" in task:
            explicit.add(key)
            start = to_ns(task["start"], f"{key}.start")
            for core in groups[task["group"]]:
                reservations[core].append((start, start + duration))
    for key in order:
        task = tasks[key]
        earliest = max((ends.get(edge["src"]) for edge in parents[key]), default=0)
        duration = to_ns(task["duration"], f"{key}.duration")
        if key in explicit:
            start = to_ns(task["start"], f"{key}.start")
            if start < earliest:
                raise ValueError(
                    f"{key}: explicit start precedes dependency completion"
                )
        else:
            start = _reserve_slot(earliest, groups, task, reservations, duration)

        ends[key] = start + duration


class Reachability:
    """Query participant paths without materializing the Cartesian edges of a barrier."""

    def __init__(self, groups, tasks, parents, order):
        self.cores = {k: groups[t["group"]] for k, t in tasks.items()}
        self.ranks = {k: i for i, k in enumerate(order)}
        self.parents = parents

    def require(self, src, dst, mode, context):
        left, right = self.cores[src], self.cores[dst]
        if mode == "zip" and len(left) != len(right):
            raise ValueError(
                f"{context}: zip has unequal participants for {src} -> {dst}"
            )
        all_left = (1 << len(left)) - 1
        for index, core in enumerate(right):
            required = (1 << index) if mode == "zip" else all_left
            seen = defaultdict(int)
            pending = [(dst, 1 << index)]
            while pending:
                current, mask = pending.pop()
                mask &= ~seen[current]
                if not mask:
                    continue
                seen[current] |= mask
                if current == src or self.ranks[current] <= self.ranks[src]:
                    continue
                self._visit_parents(src, current, mask, pending)

            arrived = seen[src] if src != dst else 0
            passed = bool(arrived) if mode == "any" else arrived & required == required
            if not passed:
                missing = [
                    c
                    for i, c in enumerate(left)
                    if required & (1 << i) and not arrived & (1 << i)
                ]
                raise ValueError(
                    f"{context}: missing explicit dependency {src} {missing[:8]} -> {dst} {core}"
                )

    def _visit_parents(self, src, current, mask, pending):
        for dep in self.parents[current]:
            before = dep["src"]
            # An order-only edge arranges presentation; it carries no
            # memory publication / release guarantee between workers.
            if dep["type"] == "order" or self.ranks[before] < self.ranks[src]:
                continue
            before_mask = (
                mask if dep["mode"] == "zip" else (1 << len(self.cores[before])) - 1
            )
            pending.append((before, before_mask))


def index_range(value, path):
    invalid = not isinstance(value, list) or len(value) != 2
    if invalid or any(type(x) is not int for x in value) or value[1] < value[0]:
        raise ValueError(
            f"{path}: expected half-open integer interval [lo, hi] with lo <= hi"
        )
    return tuple(value)


def check_output_parts(decl, writers):
    """Prove exact coverage of the declared one-dimensional output domain."""
    tensor = decl["tensor"]
    if "domain" not in decl or "parts" not in decl:
        raise ValueError(f"{tensor}: output coverage requires both domain and parts")
    lo, hi = index_range(decl["domain"], f"{tensor}.domain")
    claimed = set()
    spans = []
    for index, item in enumerate(array(decl["parts"], f"{tensor}.parts")):
        path = f"{tensor}.parts[{index}]"
        mapping(item, path)
        writer = field_text(item, "writer", path)
        if writer not in writers:
            raise ValueError(f"{path}: {writer} is absent from {tensor}.writers")
        begin, end = index_range(item.get("range"), f"{path}.range")
        if begin < lo or end > hi:
            raise ValueError(f"{path}: {writer} [{begin},{end}) outside [{lo},{hi})")
        if begin == end:
            raise ValueError(
                f"{path}: {writer} has an empty write; omit inactive parts and writers"
            )
        spans.append((begin, end, writer))
        claimed.add(writer)
    cursor = lo
    for begin, end, writer in sorted(spans):
        if begin < cursor:
            raise ValueError(
                f"{tensor}: overlapping output at index {begin} in {writer}"
            )
        if begin > cursor:
            raise ValueError(
                f"{tensor}: missing output [{cursor},{begin}) before {writer}"
            )
        cursor = end
    if cursor < hi:
        raise ValueError(f"{tensor}: missing output tail [{cursor},{hi})")
    if set(writers) != claimed:
        raise ValueError(
            f"{tensor}: writers without any output part {sorted(set(writers) - claimed)}"
        )


def _check_protocol_edges(protocols, tasks, reach):
    for field, consumer_key, producer_key in (
        ("joins", "consumer", "producers"),
        ("reuse", "writer", "readers"),
    ):
        for entry in array(protocols.get(field, []), f"protocols.{field}"):
            mapping(entry, field)
            dst = field_text(entry, consumer_key, field)
            if dst not in tasks:
                raise ValueError(f"{field}: unknown {consumer_key} {dst}")
            mode = entry.get("mode", "all")
            if mode not in ("all", "zip"):
                raise ValueError(f"{field}.{dst}: expected mode all or zip")
            for src in names(
                entry.get(producer_key),
                f"{field}.{dst}.{producer_key}",
                tasks,
                required=True,
            ):
                reach.require(src, dst, mode, field)


def _require_writer(writers, data, dst, reach):
    for src in writers[data]:
        # An internal read/write of the same state in one task is atomic
        # at this level of detail. A later generation needs a fresh ID.
        if src != dst:
            reach.require(src, dst, "any", f"read {data}")


def _check_writers(tasks, plan, reach, warnings):
    writers = defaultdict(list)
    for key, task in tasks.items():
        for data in task.get("writes", []):
            writers[data].append(key)
    external = {k for k, t in plan["tensors"].items() if t["kind"] == "input"}
    missing = set()
    for dst, task in tasks.items():
        for data in task.get("reads", []):
            if data not in writers and data not in external:
                missing.add(data)
            _require_writer(writers, data, dst, reach)

    if missing:
        warnings.append(
            "下列读取版本缺少生产者或输入声明：" + ", ".join(sorted(missing))
        )


def check_protocols(plan, tasks, tensor_producers, reach, warnings):
    protocols = mapping(plan.get("protocols", {}), "protocols")
    _check_protocol_edges(protocols, tasks, reach)

    outputs = {k for k, t in plan["tensors"].items() if t["kind"] == "output"}
    described = set()
    for decl in array(protocols.get("outputs", []), "protocols.outputs"):
        mapping(decl, "protocols.outputs entry")
        tensor = field_text(decl, "tensor", "protocols.outputs")
        if tensor not in outputs or tensor in described:
            raise ValueError(
                f"protocols.outputs: unknown or repeated public output {tensor}"
            )
        has_parts = "domain" in decl or "parts" in decl
        declared_writers = names(
            decl.get("writers"), f"{tensor}.writers", tasks, required=not has_parts
        )
        if has_parts:
            check_output_parts(decl, declared_writers)
        for key in declared_writers:
            task = tasks[key]
            if tensor_producers[tensor] not in task["ops"] and tensor not in task.get(
                "writes", []
            ):
                raise ValueError(
                    f"{tensor}: {key} neither executes its producer nor declares a write"
                )
        described.add(tensor)
    if described != outputs:
        warnings.append(
            "公开输出未声明写者，无法核验：" + ", ".join(sorted(outputs - described))
        )
    _check_writers(tasks, plan, reach, warnings)


def legacy_plan(plan, groups, roles):
    classes = {}
    tasks = []
    # Give distinct trace names to different operations sharing a display label.
    identities = {}
    labels = set()
    for task in plan["tasks"]:
        label = task["label"]
        color = plan["ops"][task["ops"][0]]["color"] if task["ops"] else "#526579"
        identity = (tuple(task["ops"]), label)
        if identity not in identities:
            kind = f"work{len(identities)}"
            identities[identity] = kind
            unique = label
            while unique in labels:
                unique += f" [{kind}]"
            labels.add(unique)
            classes[kind] = {"label": unique, "color": color}
        tasks.append(dict(task, kind=identities[identity]))
    dependencies = [
        dict(edge, reason=f"{edge['type']} · {edge['reason']}")
        for edge in plan["dependencies"]
    ]
    return dict(
        title=plan["title"],
        clock=plan["clock"],
        groups=groups,
        classes=classes,
        tasks=tasks,
        dependencies=dependencies,
        role_tracks=roles,
    )


def _check_capacity(plan, unused, capacity):
    for task in plan["tasks"]:
        participants = task.get("members", plan["groups"].get(task["group"], []))
        for core in participants:
            if core[:3] in unused:
                raise ValueError(
                    f"presentation.unused_units: {core} participates in {task['id']}"
                )
    for cores in plan["groups"].values():
        for core in cores:
            unit, idx = core[:3], int(core[3:])
            if unit in capacity and idx >= capacity[unit]:
                raise ValueError(f"{core}: outside declared {unit} capacity")
    for name, role in plan.get("roles", {}).items():
        if "band" in role:
            span = role["band"]
            if not (
                isinstance(span, list)
                and len(span) == 2
                and all(type(n) in (int, float) for n in span)
                and 0 <= span[0] < span[1] <= 1
            ):
                raise ValueError(
                    f"roles.{name}.band: expected normalized pair within [0,1]"
                )


def _check_sections(plan, view):
    phases = {task["phase"] for task in plan["tasks"]}
    for phase, label in mapping(view.get("phaseLabels", {}), "phaseLabels").items():
        if phase not in phases or not isinstance(label, str) or not label.strip():
            raise ValueError(f"phaseLabels: unknown phase or empty label {phase}")
    if "sections" in view:
        covered = []
        for section in array(view["sections"], "presentation.sections"):
            mapping(section, "section")
            field_text(section, "title", "section")
            covered.extend(
                names(section.get("phases"), "section.phases", phases, required=True)
            )
            if "note" in section:
                field_text(section, "note", "section")
        if len(covered) != len(phases) or set(covered) != phases:
            raise ValueError("sections must cover every phase exactly once")


def check_presentation(plan):
    """Validate semantic annotations used by the human-readable overview."""
    view = mapping(plan.get("presentation", {}), "presentation")
    for key in ("spec", "summary", "caption"):
        if key in view:
            field_text(view, key, "presentation")
    capacity = mapping(view.get("capacity", {}), "presentation.capacity")
    for unit, count in capacity.items():
        if unit not in ("AIC", "AIV") or type(count) is not int or count <= 0:
            raise ValueError(
                f"presentation.capacity.{unit}: expected positive AIC/AIV count"
            )
    unused = names(view.get("unused_units", []), "presentation.unused_units", capacity)
    _check_capacity(plan, unused, capacity)

    _check_sections(plan, view)

    for path in array(view.get("paths", []), "presentation.paths"):
        names(path, "presentation.paths[]", plan["ops"], required=True)
    if view.get("paths"):
        from .dag_layout import op_grid

        rows = {row["op"]: row for row in plan["dag"]}
        producers = {
            tensor: op for op, row in rows.items() for tensor in row["outputs"]
        }
        op_grid(plan, rows, producers, {})
    for task in plan["tasks"]:
        for key in ("displayLabel", "caption"):
            if key in task:
                field_text(task, key, task["id"])
        if "syncScope" in task and task["syncScope"] not in ("group", "global"):
            raise ValueError(f"{task['id']}.syncScope: expected group or global")


def prepare(raw):
    """Return a normalized editable design, a v1 trace input and audit warnings."""
    plan = deepcopy(mapping(raw, "design"))
    if plan.get("version") != 2:
        raise ValueError("version: expected 2")
    for name in ("id", "title", "when"):
        field_text(plan, name, "design")
    if plan.get("clock") not in CLOCKS:
        raise ValueError("clock: expected logical or estimated_us")
    warnings = names(plan.get("unknowns", []), "unknowns").copy()
    tensor_producers = check_graph(plan)
    groups, roles = resource_groups(plan, warnings)
    tasks = check_tasks(plan, groups)
    parents, order = check_edges(plan, tasks, groups)
    lay_out(plan, tasks, parents, order, groups)
    check_presentation(plan)
    check_protocols(
        plan,
        tasks,
        tensor_producers,
        Reachability(groups, tasks, parents, order),
        warnings,
    )
    legacy = legacy_plan(plan, groups, roles)
    validate(legacy)
    return plan, legacy, warnings
