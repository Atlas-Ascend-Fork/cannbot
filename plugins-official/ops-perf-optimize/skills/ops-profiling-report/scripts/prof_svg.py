# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Optional SVG export of existing block and interval views. No source files are opened."""

import math
import re
import unicodedata
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

INK, MUTED, LINE = "#142D45", "#53677C", "#DBE5EB"
COLORS = ("#007F83", "#C85318", "#5855A1", "#3574AE", "#99711F", "#AA4267")
WIDTH = 1232
FONT = "Inter, DejaVu Sans, Noto Sans CJK SC, sans-serif"


def _clean(value):
    return re.sub(r"[\x00-\x1f\ud800-\udfff\ufffe\uffff]", " ", str(value))


def _label(parent, x, y, text, space, *, size=13, color=INK, weight=400, end=False):
    """Fit data-dependent labels. Preserve the full value in a tooltip."""
    full = _clean(text)
    width = 0
    label = full
    for i, char in enumerate(full):
        width += size * (1.08 if unicodedata.east_asian_width(char) in "WF" else 0.78)
        if width > space - size:
            label = full[:i] + "…"
            break
    el = ET.SubElement(
        parent,
        "text",
        {
            "x": str(x),
            "y": str(y),
            "font-size": str(size),
            "font-weight": str(weight),
            "fill": color,
            "text-anchor": "end" if end else "start",
        },
    )
    el.text = label
    if label != full:
        ET.SubElement(el, "title").text = full


def _rect(parent, x, y, w, h, fill, hint="", **attrs):
    el = ET.SubElement(
        parent,
        "rect",
        {
            "x": str(x),
            "y": str(y),
            "width": str(w),
            "height": str(h),
            "fill": fill,
            **{
                "data-" + key.replace("_", "-"): _clean(val)
                for key, val in attrs.items()
            },
        },
    )
    if hint:
        ET.SubElement(el, "title").text = _clean(hint)
    return el


def _number(value):
    return type(value) in (float, int) and math.isfinite(value)


def _group(row):
    return ", ".join(f"{k} = {v}" for k, v in row.get("group", {}).items())


def _series(result):
    """One axis per sub-block and metric. Different units never share a scale."""
    rows = result.get("rows", [])
    columns = result.get("selected_columns") or list(
        dict.fromkeys(k for r in rows for k in r["values"])
    )
    if not result.get("columns_requested"):
        times = [
            k
            for k in columns
            if k in ("aic_time(us)", "aiv_time(us)", "aic_time", "aiv_time")
        ]
        columns = (
            times
            or [k for k in columns if any(_number(r["values"].get(k)) for r in rows)][
                :1
            ]
        )
    parts = defaultdict(list)
    for row in rows:
        sub = row.get("sub_block_id")
        parts[str(sub) if sub is not None else ""].append(row)
    for name in columns:
        unit = result.get("units", {}).get(name) or ""
        for sub, items in parts.items():
            if any(_number(r["values"].get(name)) for r in items):
                yield (name, unit, sub), items


def _block_grid(g, x, y, width, count, scale):
    # Normalize before subtracting the endpoints to keep even ±1e308 finite.
    lo, hi = scale
    base = max(abs(lo), abs(hi)) or 1
    if lo == hi:
        hi = 1

    def screen(v):
        return y + 21 + 98 * ((hi / base - v / base) / (hi / base - lo / base))

    left = x + 87
    step = (width - 102) / count
    zero = screen(0)
    for tick in [hi, 0, lo] if lo < 0 < hi else [hi, hi / 2 + lo / 2, lo]:
        if tick != 0 and abs(screen(tick) - zero) < 16:
            continue
        _label(
            g,
            x + 78,
            screen(tick) + 4,
            f"{tick:.4g}",
            78,
            size=11,
            color=MUTED,
            end=True,
        )
        _rect(g, left, screen(tick), step * count, 1, LINE if tick else MUTED)
    _label(g, x + 78, y + 140, "块编号", 78, size=11, color=MUTED, end=True)
    return left, step, screen


def _block_bar(g, px, step, key, row, val, screen, colors):
    name, unit, sub = key
    block = row["block_id"]
    zero = screen(0)
    key_text = _group(row)
    ident = f"Block {block} · {sub} · {name}"
    if _number(val):
        py = screen(val)
        fill = colors.get(key_text, MUTED)
        h = abs(py - zero)
        data_val = val
    else:
        py = zero
        fill = "#B8C4CF"
        h = 0
        data_val = "NA"
    w = min(step * 0.82, 36)
    hint = f"{ident} = {data_val} {unit}   {key_text}   {row.get('sources', {})}"
    _rect(
        g,
        px - w / 2,
        min(zero, py) if h else zero - 1,
        w,
        h or 2,
        fill,
        hint,
        block=block,
        sub_block=sub,
        metric=name,
        unit=unit,
        value=data_val,
        group=key_text,
    )


def _block_plot(g, x, y, width, key, rows, scale, colors):
    name, unit, sub = key
    values = [r["values"].get(name) for r in rows]
    valid = [v for v in values if _number(v)]
    heading = name if not unit or f"({unit})" in name else f"{name} ({unit})"
    _label(
        g,
        x,
        y,
        f"{sub}   /   {heading}" if sub else heading,
        width - 165,
        size=14,
        weight=700,
    )
    _label(
        g, x + width, y, f"{len(valid)}/{len(rows)} 有值", 150, end=True, color=MUTED
    )
    left, step, screen = _block_grid(g, x, y, width, len(rows), scale)
    next_label = left
    for idx, (row, val) in enumerate(zip(rows, values)):
        block = row["block_id"]
        px = left + step * (idx + 0.5)
        _block_bar(g, px, step, key, row, val, screen, colors)
        if px >= next_label:
            _label(
                g,
                px - 4,
                y + 140,
                block,
                42,
                size=11,
                color=MUTED,
                end=(px > left + step * len(rows) - 14 and len(str(block)) > 2),
            )
            next_label = px + 46
    return y + 177


def _time_axis(g, x, y, width, clock, lanes, result):
    first = min(a for r in lanes for a, b in r["intervals"])
    last = max(b for r in lanes for a, b in r["intervals"])
    span = last - first
    if not 0 < span < math.inf:
        raise ValueError("invalid timing range")
    unit = result.get("time_unit", "?")
    left = x + 155
    wide = width - 166
    # Avoid collapsing tick labels when the time origin dwarfs the span.
    relative = abs(first) > span * 100
    caption = str(clock)
    if (origin := result.get("time_origin")) is not None:
        caption += f"   ·   原点 {origin}"
    if relative:
        caption += f"   ·   轴偏移 {first}"
    _label(g, x, y, caption, width - 170, size=14, weight=700)
    _label(g, x + width, y, f"独立时轴 · {unit}", 160, end=True, color=MUTED)
    divisions = (
        2 if wide < 500 and (span < 0.001 or max(abs(first), abs(last)) > 1e4) else 4
    )
    for i in range(divisions + 1):
        px = left + wide * i / divisions
        t = (0 if relative else first) + span * (i / divisions)
        _label(
            g,
            px - 3,
            y + 24,
            f"{t:.4g}",
            80,
            size=11,
            color=MUTED,
            end=i == divisions,
        )
        _rect(g, px, y + 32, 1, 27 * len(lanes), LINE)
    return first, span, left, wide, unit


def _timelines(g, x, y, width, result):
    groups = defaultdict(list)
    for lane in result.get("pipelines", []):
        if lane.get("intervals"):
            groups[lane["clock"]].append(lane)
    for clock, lanes in groups.items():
        first, span, left, wide, unit = _time_axis(g, x, y, width, clock, lanes, result)
        for j, lane in enumerate(lanes):
            py = y + 36 + 27 * j
            pipe = lane["pipeline"]
            channel = lane["channel"]
            label = (
                pipe
                if channel == clock
                else f"{lane.get('subcore') or channel} / {pipe}"
            )
            _label(g, x, py + 13, label, 150, color=INK, size=12)
            color = {
                "MTE2": COLORS[3],
                "MTE3": COLORS[0],
                "VECTOR": COLORS[1],
                "CUBE": COLORS[2],
            }.get(pipe, MUTED)
            for a, b in lane["intervals"]:
                _rect(
                    g,
                    left + (a - first) / span * wide,
                    py,
                    (b - a) / span * wide,
                    17,
                    color,
                    f"{channel} · {pipe}   [{a}, {b}) {unit}",
                    clock=clock,
                    channel=channel,
                    pipeline=pipe,
                    start=a,
                    end=b,
                )
        y += 70 + 27 * len(lanes)
    return y


def _source(g, x, y, width, result):
    path = str(result.get("path", ""))
    member = result.get("member")
    if member and member != ".":
        path += f" / {member}"
    g.set("data-source", _clean(path))
    _label(g, x, y, " / ".join(path.split("/")[-2:]), width, size=12, color=MUTED)
    if path:
        ET.SubElement(g, "desc").text = _clean(path)


def _draw_blocks(group, top, width, block, series, scales, colors):
    chart_left = 48
    count = len(block.get("rows", []))
    _label(
        group,
        WIDTH - 48,
        top + 39,
        f"{count} / {block.get('matched', count)} 行",
        256,
        color=MUTED,
        end=True,
    )
    g = ET.SubElement(group, "g")
    _source(g, chart_left, top + 69, width, block)
    y = top + 102
    if not series:
        _label(g, chart_left, y, "所选指标无可绘制数值", width, color=MUTED)
        y += 30
    for key, rows in series:
        for start in range(0, len(rows), 100):
            stop = start + 100
            y = _block_plot(
                g, chart_left, y, width, key, rows[start:stop], scales[key], colors
            )
    return y


def _panel_notes(group, end, block, intervals):
    notes = []
    for data in (block, intervals):
        if data.get("truncated") or any(
            r.get("truncated") for r in data.get("pipelines", [])
        ):
            notes.append("已截断，仅绘制返回的数据")
        if data.get("status") not in (None, "available", "ok"):
            notes.append(data["status"])
        if data.get("reason"):
            notes.append(str(data["reason"]))
        notes.extend(str(s) for s in data.get("issues", []))
        notes.extend(str(s) for s in data.get("limitations", []))
    if notes:
        _label(
            group,
            48,
            end,
            " · ".join(dict.fromkeys(notes)),
            WIDTH - 96,
            color="#8A4A12",
            size=12,
        )
        end += 22
    return end


def _draw(parent, top, panel, number, series, scales, colors):
    group = ET.SubElement(parent, "g", {"data-panel": str(number)})
    bg = _rect(group, 24, top, WIDTH - 48, 1, "#FFFFFF")
    bg.set("rx", "12")
    block = panel.get("blocks") or {}
    intervals = panel.get("intervals") or {}
    split = bool(block and intervals)
    width = (WIDTH - 144) // 2 if split else WIDTH - 96
    chart_right = WIDTH - 48 - width
    _rect(group, 48, top + 21, 5, 22, COLORS[0])
    _label(
        group,
        65,
        top + 40,
        panel.get("label") or f"Case {number}",
        WIDTH - 368,
        size=21,
        weight=700,
    )
    end = top + 60
    if block:
        end = _draw_blocks(group, top, width, block, series, scales, colors)
    if intervals:
        g = ET.SubElement(group, "g")
        _source(g, chart_right, top + 69, width, intervals)
        y = _timelines(g, chart_right, top + 102, width, intervals)
        if y == top + 102:
            _label(g, chart_right, y, "未检出可绘制的闭合区间", width, color=MUTED)
            y += 30
        end = max(end, y)
    end = _panel_notes(group, end, block, intervals)
    bg.set("height", str(end - top))
    return end + 18


def _update_scales_and_colors(parts, scales, colors):
    for key, rows in parts:
        for row in rows:
            cat = _group(row)
            if cat not in colors:
                colors[cat] = (
                    COLORS[len(colors)] if len(colors) < len(COLORS) else MUTED
                )
            value = row["values"].get(key[0])
            if _number(value):
                low, high = scales[key]
                scales[key] = min(low, value), max(high, value)


def _legend(svg, colors):
    top = 105
    labels = [s for s in colors if s]
    if len(labels) > len(COLORS):
        # More distinct labels than distinguishable swatches: keep keys on the bars.
        labels = labels[: len(COLORS)]
        extra = "其余分组（悬停可查）"
        colors[extra] = MUTED
        labels.append(extra)
    for i, key in enumerate(labels):
        x = 40 + (i % 3) * 392
        y = top + (i // 3) * 24
        _rect(svg, x, y - 10, 11, 11, colors.get(key, MUTED))
        _label(svg, x + 19, y, key, 362, size=12)
    if labels:
        top += ((len(labels) + 2) // 3) * 24
    return top


def write(output, panels, *, title=None):
    """Save one new standalone document. No report or source data is modified."""
    if not panels:
        raise ValueError("no panels")
    title = title or "Ascend · 性能数据对照"
    svg = ET.Element(
        "svg",
        {"xmlns": "http://www.w3.org/2000/svg", "font-family": FONT, "role": "img"},
    )
    ET.SubElement(svg, "title").text = _clean(title)
    bg = _rect(svg, 0, 0, WIDTH, 1, "#F0F4F8")
    _label(svg, 38, 48, title, WIDTH - 76, size=26, weight=700)
    _label(
        svg,
        38,
        76,
        "同名指标按单位与子块共用刻度。灰色短线表示缺值。流水仅在各自时钟域内对齐。",
        WIDTH - 76,
        color=MUTED,
    )
    scales = defaultdict(lambda: (0, 0))
    colors = {}
    cases = []
    for panel in panels:
        parts = list(_series(panel.get("blocks") or {}))
        cases.append(parts)
        _update_scales_and_colors(parts, scales, colors)
    if not scales and not any(
        lane["intervals"]
        for p in panels
        for lane in (p.get("intervals") or {}).get("pipelines", [])
    ):
        raise ValueError("no numeric block values or intervals to render")
    top = _legend(svg, colors)
    for i, (panel, parts) in enumerate(zip(panels, cases), 1):
        top = _draw(svg, top, panel, i, parts, scales, colors)
    svg.set("viewBox", f"0 0 {WIDTH} {top + 6}")
    svg.set("width", str(WIDTH))
    svg.set("height", str(top + 6))
    bg.set("height", str(top + 6))
    path = Path(output).expanduser()
    path.parent.mkdir(exist_ok=True, parents=True)
    with path.open("xb") as stream:
        ET.ElementTree(svg).write(stream, encoding="utf-8", xml_declaration=True)
    return str(path.absolute())
