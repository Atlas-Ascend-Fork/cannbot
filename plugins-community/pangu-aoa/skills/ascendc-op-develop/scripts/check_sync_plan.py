# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Check an explicit one-group mode-4 dependency plan on the CPU."""

import argparse
from collections import defaultdict
from graphlib import CycleError, TopologicalSorter
import json
import logging
from pathlib import Path
import sys


CORES = {"AIC", "AIV0", "AIV1"}
LOGGER = logging.getLogger(__name__)


def event_key(core, op):
    peer, flag = op["peer"], op["flag"]
    if peer not in CORES or core == peer or "AIC" not in (core, peer):
        raise ValueError(f"{op['id']}: use an AIC–AIV peer pair")
    if type(flag) is not int:
        raise ValueError(f"{op['id']}: flag must be an integer")
    base = flag - 16 if core == "AIC" and peer == "AIV1" else flag
    if not 0 <= base < 16:
        raise ValueError(
            f"{op['id']}: wrong mode-4 flag encoding for {core} and {peer}"
        )
    for field in ("round", "slot"):
        if type(op[field]) is not int or op[field] < 0:
            raise ValueError(f"{op['id']}: {field} must be a nonnegative integer")
    src, dst = (core, peer) if op["op"] == "set" else (peer, core)
    return src, dst, base


def _lane_header(lane_name, lane):
    core, pipe = lane["core"], lane["pipe"]
    if core not in CORES or not isinstance(pipe, str) or not pipe:
        raise ValueError(f"{lane_name}: invalid core or pipe")
    if not isinstance(lane["ops"], list):
        raise ValueError(f"{lane_name}: ops must be a list")
    return core, pipe


def _known_after(op, node):
    after = op.get("after", [])
    if not isinstance(after, list) or any(not isinstance(item, str) for item in after):
        raise ValueError(f"{node}: after must be a list of operation IDs")
    return after


def _register_op(op, lane_info, previous, records, streams):
    core, pipe, lane_name = lane_info
    node, kind = op["id"], op["op"]
    if not isinstance(node, str) or not node or node in records:
        raise ValueError(f"Invalid or duplicate operation ID: {node!r}")
    if kind not in {"mark", "set", "wait"}:
        raise ValueError(f"{node}: unknown operation {kind!r}")
    after = _known_after(op, node)
    records[node] = {**op, "core": core, "pipe": pipe, "lane": lane_name}
    if kind != "mark":
        streams[event_key(core, op)][kind].append(records[node])
    return set(after) | ({previous} if previous is not None else set())


def _lane_ops(lane_name, lane, records, streams):
    """Register every operation of one lane and return its local edges."""
    lane_info = (*_lane_header(lane_name, lane), lane_name)
    dependencies = {}
    previous = None
    for op in lane["ops"]:
        dependencies[op["id"]] = _register_op(op, lane_info, previous, records, streams)
        previous = op["id"]
    return dependencies


def _validate_lanes(plan):
    dependencies, records = {}, {}
    streams = defaultdict(lambda: {"set": [], "wait": []})
    lanes = plan["lanes"]
    if not isinstance(lanes, dict) or not lanes:
        raise ValueError("lanes must be a nonempty object")
    for lane_name, lane in lanes.items():
        dependencies.update(_lane_ops(lane_name, lane, records, streams))
    return dependencies, records, streams


def _validate_dependencies(dependencies, records):
    for node, after in dependencies.items():
        missing = after - records.keys()
        if missing:
            raise ValueError(f"{node}: unknown dependency {min(missing)!r}")


def _analyze_streams(streams, dependencies):
    issues = []
    for key, events in streams.items():
        sends, waits = events["set"], events["wait"]
        channel = dict(producer=key[0], consumer=key[1], base_flag=key[2])
        for kind, ordered in events.items():
            if len({op["lane"] for op in ordered}) > 1:
                raise ValueError(
                    f"{channel}: put all {kind} operations for this flag in one ordered lane"
                )
        for send, wait in zip(sends, waits):
            dependencies[wait["id"]].add(send["id"])
            if (send["round"], send["slot"]) != (wait["round"], wait["slot"]):
                issues.append(
                    dict(
                        kind="generation_mismatch", channel=channel, set=send, wait=wait
                    )
                )
        send_count, wait_count = len(sends), len(waits)
        for wait in waits[send_count:]:
            issues.append(dict(kind="wait_without_set", channel=channel, wait=wait))
        for send in sends[wait_count:]:
            issues.append(dict(kind="undrained_set", channel=channel, set=send))
    return issues


def _schedule(dependencies, records, streams, issues):
    sorter = TopologicalSorter(dependencies)
    try:
        sorter.prepare()
    except CycleError as error:
        cycle = error.args[1]
        issues.append(
            dict(kind="dependency_cycle", operations=[records[node] for node in cycle])
        )
    completed = []
    while ready := sorter.get_ready():
        ready = tuple(sorted(ready))
        completed.extend(ready)
        sorter.done(*ready)
    return dict(
        passed=not issues,
        operations=len(records),
        paired_channels=len(streams),
        scheduled=completed if not issues else [],
        issues=issues,
    )


def check(plan):
    dependencies, records, streams = _validate_lanes(plan)
    _validate_dependencies(dependencies, records)
    issues = _analyze_streams(streams, dependencies)
    return _schedule(dependencies, records, streams, issues)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    args = parser.parse_args()
    try:
        result = check(json.loads(args.plan.read_text(encoding="utf-8")))
    except (KeyError, TypeError, ValueError) as error:
        result = dict(
            passed=False, issues=[dict(kind="invalid_plan", detail=str(error))]
        )
    LOGGER.info(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(message)s")
    raise SystemExit(main())
