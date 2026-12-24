# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------


"""Small optional text view. Keep all launches, including extremes, in input groups."""

import json


def _text(value):
    if value is None:
        return "?"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    # Escape newlines, tabs and terminal controls from untrusted labels and logs.
    return json.dumps(str(value), ensure_ascii=False)[1:-1]


def _series(row, key):
    return ",".join(map(_text, row.get(key, ()))) or "?"


def _triple(stats, expected):
    if not stats:
        return "?"
    lo, avg, hi = stats[1:]
    suffix = f"[n={stats[0]}]" if stats[0] != expected else ""
    if lo == hi:
        return _text(lo) + suffix
    return f"{_text(lo)}/{avg:.5g}/{_text(hi)}{suffix}"


def _activity(source, item, means):
    """One row per instruction field. Zero describes the field, not the engine."""
    for key, group in item.get("activity", {}).items():
        stats = dict(zip(group.get("columns", []), group.get("positive_stats", [])))
        count = group["positive"]
        indices = ",".join(
            f"{_text(unit)}={blocks}"
            for unit, blocks in group.get("positive_blocks", {}).items()
        )
        prefix = f"{source} {key} {count}/{count + group['zero']}"
        if group.get("invalid"):
            prefix += f" invalid={group['invalid']}"
        engine = key.split("_", 1)[0]
        duration = engine + "_time(us)"
        zero = group.get("zero_time", {}).get(duration)
        if not count:
            if zero:
                prefix += f" zero_us={_triple(zero, group['zero'])}"
            yield prefix
            continue
        yield (
            f"{prefix} {indices} instr={_triple(stats.get(key), count)} sum={_text(group.get('positive_sum'))}"
            f" us={_triple(stats.get(duration), count)} zero_us={_triple(zero, group['zero'])}"
        )
        fields = []
        for field, values in stats.items():
            if field == key or field == duration or not values:
                continue
            name = field.removeprefix(engine + "_")
            if values[0] != count:
                name += f"[n={values[0]}]"
            fields.append(f"{name}={values[2]:.5g}")
        if fields:
            means.append(f"{source} {key} " + " ".join(fields))


def _observations(data):
    if data["view"] == "activity":
        for index, item in enumerate(data.get("runs", [data]), 1):
            yield str(index), item, {}
    else:
        for item in data.get("observations", []):
            yield str(item["manifest_line"]), item.get("pmu", {}), item


def _render_observations(data, lines):
    records = list(_observations(data))
    means = []
    if any(p.get("activity") for _, p, _ in records):
        lines.append(
            "# counter positive/valid rows blocks instr & engine us=min/mean/max (or constant)"
        )
        for source, pmu, _ in records:
            lines.extend(_activity(source, pmu, means))
    for source, pmu, obs in records:
        if data["view"] == "activity":
            name = pmu.get("label")
            prefix = f"{_text(name)} " if name and name != pmu.get("path") else ""
            lines.append(f"{source} {prefix}{_text(pmu.get('path'))}")
        if pmu and pmu["status"] != "available":
            lines.append(f"{source} PMU {pmu['status']} {_text(pmu.get('reason'))}")
            if pmu.get("candidates"):
                lines.append(f"{source} candidates {_series(pmu, 'candidates')}")
        if pmu.get("pipe_stats"):
            fields = " ".join(
                f"{key}={positive}/{valid},{_text(lo)}..{_text(hi)}"
                for key, (valid, positive, lo, hi) in pmu["pipe_stats"].items()
            )
            lines.append(f"{source} PMU positive/valid,range {fields}")
        for trace in obs.get("timelines", []):
            pipes = " ".join(
                f"{_text(k)}={v}" for k, v in trace.get("pipe_channels", {}).items()
            )
            lines.append(
                f"{source} trace {_text(trace['path'])} {trace['status']} channels {pipes}"
            )
        for warning in obs.get("warnings", []):
            lines.append(
                f"{source} {_text(warning['path'])}:{warning['line']} {_text(warning['text'])}"
            )
        for issue in pmu.get("issues", []) + obs.get("issues", []):
            lines.append(f"{source} ! {_text(issue)}")
    if means:
        lines.append("# positive rows: means by counter")
        lines.extend(means)


def render(data):
    """Print evidence in reading order. The original JSON view retains precision and provenance."""
    status = data["status"]
    if data.get("truncated"):
        status += " truncated (raise --limit)"
    lines = [f"{status} | ? unknown | diagnostic view"]
    groups = data.get("groups", [])
    if groups:
        lines.append(
            "#CSV case purpose tool device_us (raw) median [n] device type blocks/mix MHz"
        )
        for g in groups:
            stats = g["stats_us"]
            lines.append(
                f"{_series(g, 'manifest_lines')} {_text(g.get('label'))} {_text(g.get('purpose'))}"
                f" {g['provider']} {_series(g, 'values_us')} {_text(stats['median'])} [{stats['n']}]"
                f" {_text(g.get('device'))} {_text(g.get('op_type'))} {_text(g.get('block_dim'))}"
                f"/{_text(g.get('mix_block_dim'))} {_text(g.get('current_frequency_mhz'))}"
            )
    _render_observations(data, lines)
    if groups:
        lines.append("#CSV PID stream task kernel | declared settings")
        for g in groups:
            declared = " ".join(
                f"{k}={_text(v)}" for k, v in g.get("declared", {}).items()
            )
            lines.append(
                f"{_series(g, 'manifest_lines')} {_series(g, 'pids')} {_series(g, 'streams')}"
                f" {_series(g, 'tasks')} {_text(g.get('name'))} | {declared}"
            )
    for issue in data.get("issues", []) if data["view"] != "activity" else ():
        lines.append(f"! {_text(issue)}")
    lines.append(
        "PMU and trace may cover different replays. JSON without --table gives conditions, precision and coverage."
    )
    return "\n".join(lines)
