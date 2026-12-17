# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Index OpModel physical services by their declared invocation and DAG identity."""

from collections import Counter

from .records import ENGINES, canonical, fields, number


def physical_engine(raw):
    return ENGINES.get(raw.removesuffix("_AIV").removesuffix("_AIC").upper())


def physical_core(group, kind, lane):
    if type(group) is not int or group < 0:
        raise ValueError(f"unsupported group/kind/lane: {group}/{kind}/{lane}")
    if type(lane) is not int or (
        (kind, lane) not in {("AIC", 0), ("AIV", 0), ("AIV", 1)}
    ):
        raise ValueError(f"unsupported group/kind/lane: {group}/{kind}/{lane}")
    return f"{kind}{group if kind == 'AIC' else 2 * group + lane}"


def source_frequency(trace):
    if trace.get("timestamp_unit") not in {"cycles", "cycle"}:
        raise ValueError("OpModel physical trace must declare its cycle unit")
    return number(trace.get("clock_ghz"), "OpModel clock GHz", positive=True) * 1000


def strict_selector(spec):
    keys = {"pid", "tid", "stage", "dag_id", "tile", "coordinates", "ptid"}
    fields(spec, keys, keys)
    if not all(
        isinstance(spec[k], str) and spec[k] for k in ("pid", "tid", "stage", "dag_id")
    ):
        raise ValueError("model selector requires pid, tid, stage and dag_id")
    if any(type(spec[k]) is not int or spec[k] < 0 for k in ("tile", "ptid")):
        raise ValueError("model selector requires a nonnegative tile and ptid")
    seen = set()
    if not isinstance(spec["coordinates"], list):
        raise ValueError("model selector requires loop coordinates")
    for coord in spec["coordinates"]:
        if not isinstance(coord, list) or len(coord) != 2:
            raise ValueError("invalid model loop coordinates")
        if (
            not isinstance(coord[0], str)
            or type(coord[1]) is not int
            or coord[0] in seen
        ):
            raise ValueError("invalid model loop coordinates")
        seen.add(coord[0])
    return canonical(spec)


def observed_selector(event):
    args = event["args"]
    # In the fixed physical report, args.group is the invocation index.
    # Use this identity only with the explicitly verified tile binding.
    return {
        "pid": event["pid"],
        "tid": event["tid"],
        "stage": args["stage"],
        "dag_id": args["dag_id"],
        "tile": args["group"],
        "coordinates": args["loop_coordinates"],
        "ptid": args["ptid"],
    }


def service_catalog(trace, exact=False):
    services, counts = [], Counter()
    for index, event in enumerate(trace["traceEvents"]):
        if event["ph"] != "X":
            continue
        if not exact:
            base = (event["pid"], event["tid"], event["args"].get("dag_id"))
            key = (*base, counts[base])
            counts[base] += 1
            services.append((index, key, event, None))
            continue
        try:
            key = strict_selector(observed_selector(event))
            services.append((index, key, event, None))
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            services.append(
                (index, None, event, f"原始事件缺可验证的固定身份。{error}")
            )
    return services
