# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Identify physical work valid for a single priced service in a fixed plan."""

from .records import canonical, digest


def match_bindings(template, op, task, core, event=None):
    """Match validated binding selectors. An unknown event can only match an unrestricted selector."""
    matches = []
    for b in template.get("tiling_plan", {}).get("bindings", []):
        if b["op"] != op or b["task"] != task:
            continue
        if "cores" in b and core not in b["cores"]:
            continue
        if "events" not in b or event in b["events"]:
            matches.append(b)
    return matches


def target_signature(template):
    return digest(
        {
            "hardware": template.get("hardware"),
            "reference_frequency_mhz": template.get("reference_frequency_mhz"),
        }
    )


def local_signature(template, task, instance, event):
    tiling = template["tiling_plan"]
    ops = event.get("ops", task.get("ops", []))
    if "op_id" in event:
        ops = [event["op_id"]]
    if not ops:
        raise ValueError(
            f"{event['id']}: a priced service needs an operation and a fixed tiling binding"
        )
    contexts = []
    core = instance["core"]
    for op in ops:
        matches = match_bindings(template, op, task["id"], core, event["id"])
        if len(matches) != 1:
            raise ValueError(
                f"{event['id']}: expected one local tiling binding for {op} on {core}"
            )
        binding = matches[0]
        profile = tiling["profiles"][binding["profile"]]
        allocations = []
        for aid in profile["allocations"]:
            allocation = tiling["allocations"][aid]
            pool = tiling["pools"][allocation["pool"]]
            # Display names and release commentary do not describe a physical service.
            placement = {
                key: value
                for key, value in allocation.items()
                if key not in {"label", "release", "pool"}
            }
            placement["pool"] = {"level": pool["level"], "scope": pool["scope"]}
            allocations.append(placement)
        contexts.append(
            {
                "role": profile["role"],
                "levels": profile["levels"],
                "valid_shape": binding.get("valid_shape"),
                "allocations": sorted(allocations, key=canonical),
            }
        )
    fields = ("engine", "route", "bytes", "shape", "dtype", "src_dtype", "dst_dtype")
    facts = {key: event[key] for key in fields if key in event}

    return digest(
        {
            "version": 2,
            "target": target_signature(template),
            "unit": core[:3],
            "service": facts,
            "contexts": sorted(contexts, key=canonical),
        }
    )


def _target_binding(template, cost):
    if "tiling_signature" in cost:
        raise ValueError("The service lost its original tiling declaration.")
    if "target_signature" not in cost:
        # Older unscoped records cannot attest a target clock or device.
        if "hardware" in template or "reference_frequency_mhz" in template:
            raise ValueError("Rebind this service to verify its target and clock.")
        return None
    return target_signature(template)


def _audit_event(event, template, task, inst, issues):
    cost = event.get("cost", {})
    if (
        not isinstance(cost, dict)
        or cost.get("scope") != "service"
        or not cost.get("cost_id")
    ):
        return
    try:
        if "tiling_plan" in template:
            key = "tiling_signature"
            expected = local_signature(template, task, inst, event)
        else:
            expected = _target_binding(template, cost)
            if expected is None:
                return
            key = "target_signature"

    except ValueError as error:
        message = str(error)
    else:
        if (
            cost.get(key) == expected
            and event.get("work_signature")
            and cost.get("event_work_signature") == event["work_signature"]
        ):
            return
        message = "The bound service no longer matches the hardware, reference clock, tiling or workload."
    issues.append(
        {
            "level": "error",
            "code": "TILING_SERVICE_STALE"
            if "tiling_plan" in template
            else "SERVICE_TARGET_STALE",
            "path": f"{template['id']}/{template['revision']}/events.{event['id']}.cost",
            "message": message,
        }
    )


def attached_diagnostics(template):
    """Audit carried-forward local prices while leaving model windows and unpriced services alone."""
    issues = []
    for task in template.get("tasks", []):
        for inst in task.get("instances", []):
            for event in inst.get("events", []):
                _audit_event(event, template, task, inst, issues)

    return issues
