# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Resolve a visible operation segment against the source declarations of this revision."""

from collections import defaultdict
from json import dumps

from .schema import array, field_text, mapping, names


def _check_profiles(plan, profiles):
    allocations = mapping(plan.get("allocations"), "tiling_plan.allocations")
    pools = mapping(plan.get("pools"), "tiling_plan.pools")
    for key, allocation in allocations.items():
        path = f"tiling_plan.allocations.{key}"
        pool = field_text(mapping(allocation, path), "pool", path)
        mapping(pools.get(pool), f"tiling_plan.pools.{pool}")
    for key, profile in profiles.items():
        path = f"tiling_plan.profiles.{key}"
        mapping(profile, path)
        field_text(profile, "role", path)
        names(profile.get("allocations"), path + ".allocations", allocations)
        for level in array(profile.get("levels"), path + ".levels"):
            mapping(level, path + ".levels[]")
    for pipeline in array(plan.get("pipelines", []), "tiling_plan.pipelines"):
        mapping(pipeline, "tiling_plan.pipelines[]")


def _select_events(events, binding, path, cores, op, task, defaults):
    if "events" in binding:
        selected = names(binding["events"], path + ".events", events, required=True)
    else:
        for core in cores:
            if (op, task, core) in defaults:
                raise ValueError(f"{path}: ambiguous binding for {op}/{task}/{core}")
            defaults.add((op, task, core))
        selected = [
            eid
            for eid, e in events.items()
            if e["core"] in cores and op in e["operations"]
        ]
    return selected


def match_bindings(model):
    """Index display references only. A fused event can have one binding per operation."""
    if "tiling_plan" not in model.plan:
        return {}
    plan = mapping(model.plan["tiling_plan"], "tiling_plan")
    profiles = mapping(plan.get("profiles"), "tiling_plan.profiles")
    _check_profiles(plan, profiles)

    by_task = defaultdict(dict)
    for eid, event in model.events.items():
        if event["start"] < event["end"]:
            by_task[event["task"]][eid] = event
    index, defaults = {}, set()
    for i, binding in enumerate(array(plan.get("bindings"), "tiling_plan.bindings")):
        path = f"tiling_plan.bindings[{i}]"
        mapping(binding, path)
        task = field_text(binding, "task", path)
        op = field_text(binding, "op", path)
        profile = field_text(binding, "profile", path)
        if (
            task not in model.tasks
            or op not in model.tasks[task]["ops"]
            or profile not in profiles
        ):
            raise ValueError(f"{path}: unknown task, operation or profile")
        members = model.members(model.tasks[task])
        cores = names(
            binding.get("cores", members), path + ".cores", members, required=True
        )
        events = by_task[task]
        selected = _select_events(events, binding, path, cores, op, task, defaults)

        for eid in selected:
            event = events[eid]
            if event["core"] not in cores or op not in event["operations"]:
                raise ValueError(
                    f"{path}: event {eid} outside operation or core selector"
                )
            if (op, eid) in index:
                raise ValueError(f"{path}: ambiguous binding for {op}/{eid}")
            index[op, eid] = i
    return index


class SegmentTiling:
    def __init__(self, model):
        self.model = model
        self.contract = model.plan.get("tiling_plan")
        self.instances = {
            (task["id"], instance["core"]): instance
            for task in model.tasks.values()
            for instance in task.get("instances", [])
        }

    def resolve(self, op, cores, members, start, end):
        if self.contract is None:
            return {"status": "unrecorded", "groups": []}
        groups = defaultdict(lambda: {"cores": set(), "events": []})
        # members[core] contains only original tasks foregrounded on THAT core.
        # A task shared with a neighbouring tile or another operation can include
        # unrelated services. Intersect its exact operation, core and half-open time.
        for core in cores:
            for task_id in sorted(members[core]):
                self._group_events(groups, task_id, core, op, start, end)

        rows = []
        for (task_id, number), item in groups.items():
            rows.append(
                dict(
                    task=task_id,
                    binding=number,
                    cores=[c for c in cores if c in item["cores"]],
                    events=item["events"],
                )
            )
        recorded = sum(row["binding"] is not None for row in rows)
        status = (
            "unrecorded"
            if not recorded
            else "recorded"
            if recorded == len(rows)
            else "partial"
        )
        return {"status": status, "groups": rows}

    def _group_events(self, groups, task_id, core, op, start, end):
        instance = self.instances.get((task_id, core), {})
        seen = False
        for record in instance.get("events", []):
            event_id = record["id"]
            event = self.model.events[event_id]
            outside = event["start"] >= end or event["end"] <= start
            if (
                op not in event["operations"]
                or event["start"] >= event["end"]
                or outside
            ):
                continue
            seen = True
            number = self.model.tiling_bindings.get((op, event_id))
            item = groups[task_id, number]
            item["cores"].add(core)
            item["events"].append(event_id)
        if not seen:
            # No evidential service: even a default task binding cannot prove
            # that this hold actually executed a particular tile on this core.
            groups[task_id, None]["cores"].add(core)


def _binding_rows(plan, section):
    entries = {}
    for item in plan.get(section, []):
        semantic = {
            k: sorted(v) if k in ("events", "cores") else v for k, v in item.items()
        }
        entries[dumps(semantic, sort_keys=True, default=str)] = item
    return entries


def _affected_tasks(old, new, result):
    impact = set()
    for plan in (old, new):
        for binding in plan.get("bindings", []):
            profile_id = binding["profile"]
            profile = plan.get("profiles", {}).get(profile_id, {})
            pools = {
                plan["allocations"][key]["pool"]
                for key in profile.get("allocations", [])
            }
            if (
                profile_id in result.get("profiles", {})
                or pools.intersection(result.get("pools", {}))
                or set(profile.get("allocations", [])).intersection(
                    result.get("allocations", {})
                )
            ):
                impact.add((binding["op"], binding["task"], profile_id))
    if impact:
        result["affected_tasks"] = [
            dict(op=op, task=task, profile=profile)
            for op, task, profile in sorted(impact)
        ]


def compare_tiling(old, new):
    """Compare stable plan entities and scope bindings, independently of SVG numbering."""
    old, new = old or {}, new or {}
    result = {}
    for key in ("version", "coverage"):
        if old.get(key) != new.get(key):
            result[key] = {"before": old.get(key), "after": new.get(key)}
    for section in ("pools", "allocations", "profiles"):
        before, after = old.get(section, {}), new.get(section, {})
        delta = {
            key: {"before": before.get(key), "after": after.get(key)}
            for key in sorted(set(before) | set(after))
            if before.get(key) != after.get(key)
        }
        if delta:
            result[section] = delta

    for section in ("bindings", "pipelines"):
        before, after = _binding_rows(old, section), _binding_rows(new, section)
        if before.keys() != after.keys():
            result[section] = {
                "removed": [before[k] for k in sorted(before.keys() - after.keys())],
                "added": [after[k] for k in sorted(after.keys() - before.keys())],
            }

    _affected_tasks(old, new, result)

    return result
