# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Render the physical overview shared by HTML and standalone SVG."""

from collections import defaultdict
from json import dumps
from pathlib import Path
from string import Template

from .diagram import dag_svg, h, ink, operation_name, svg_root, txt, units
from .owner_contract import core_windows, owner_of
from .operation_lanes import project_tasks
from .physical_lanes import caps, intervals, label_range
from .trace import CORE
from .timebase import fraction_literal, json_number

LANE_BACKGROUND = "#f5f6f7"


def describe_time(value):
    value = float(value)
    if 0 < value < 0.01:
        return "<0.01"
    return f"{value:.2f}".rstrip("0").rstrip(".") or "0"


def control_segments(model):
    """Zero-work notifications and explicit control tasks have their own identity."""
    for key, task in model.tasks.items():
        if task["ops"]:
            continue
        grouped = defaultdict(list)
        for core, window in core_windows(model, task).items():
            unit = core[:3] if CORE.fullmatch(core) else core
            grouped[unit, window.start, window.end].append(core)
        for (unit, start, end), cores in grouped.items():
            bands = (
                intervals(int(c[3:]) for c in cores)
                if unit in ("AIC", "AIV")
                else [(0, 1)]
            )
            for lo, hi in bands:
                yield dict(
                    control=key,
                    segment_id=f"control/{key}/{unit}/{lo}",
                    owner=owner_of(task),
                    tasks=[key],
                    representative=next(
                        (
                            i["core"]
                            for i in task.get("instances", [])
                            if i["core"] in cores
                        ),
                        "",
                    ),
                    unit=unit,
                    first=lo,
                    end_exclusive=hi,
                    start=json_number(start),
                    end=json_number(end),
                )


class _MacroView:
    def __init__(self, model, analysis, clock):
        self.model = model
        self.analysis = analysis
        self.clock = clock
        self.plan = self.model.plan
        self.horizon = self.analysis["window"][1]
        self.left, self.span = 115, 1030
        self.index = self.analysis.get("operation_tasks")
        self.instances = self.analysis.get("task_instances")
        if self.index is None or self.instances is None:
            self.index, self.instances = project_tasks(self.model)
        self.entries = [(s["op_ids"][0], s) for s in self.instances]
        self.entries.extend((None, seg) for seg in control_segments(self.model))
        self.entries.sort(
            key=lambda entry: (
                entry[1]["start"],
                entry[1]["first"],
                entry[1]["segment_id"],
            )
        )
        self.capacity = caps(self.plan)
        for core in self.analysis["cores"]:
            unit = core[:3]
            self.capacity[unit] = max(self.capacity.get(unit, 0), int(core[3:]) + 1)
        self.pitch = 21 if max(self.capacity.values(), default=0) <= 8 else 4
        self.declared = self.plan.get("presentation", {}).get("capacity", {})
        self.unused_units = self.plan.get("presentation", {}).get("unused_units", [])
        self.blocks = []
        self.caption_rows = defaultdict(list)
        self.boundaries = defaultdict(set)
        self.labels = {}
        self.top = 74
        self.pieces, self.offsets = [], {}
        self.heading = [txt(12, 16, self.clock, 13)]

    def run(self):
        self.place_labels()
        self.draw_axes()
        self.draw_heading()

        for op, seg in self.entries:
            self.draw_block(op, seg)
        for op, entry in self.index.items():
            if not entry["segments"] and not entry.get("fused_segment_ids"):
                label = operation_name(self.plan["ops"][op])
                self.blocks.append(
                    f'<g role="button" tabindex="0" data-untimed-op="{h(op)}">'
                    + txt(self.left, self.top, f"{op} · {label} · 无独立时间区间", 12)
                    + "</g>"
                )
                self.top += 19
        return (
            svg_root(1170, self.top, "AIC/AIV 物理核运算泳道")
            + "".join(self.pieces + self.heading + self.blocks)
            + "</svg>"
        )

    def x(self, time):
        return self.left + (
            float(time / self.horizon) * self.span if self.horizon else 0
        )

    def place_labels(self):
        for _, seg in self.entries:
            for n in range(seg["first"], seg["end_exclusive"]):
                unit = seg["unit"]
                self.boundaries[unit, n, seg["start"], "start"].add(seg["segment_id"])
                self.boundaries[unit, n, seg["end"], "end"].add(seg["segment_id"])

        for op, seg in self.entries:
            self.place_label(op, seg)

    def place_label(self, op, seg):
        spec = self.plan["ops"][op] if op is not None else {}
        label = operation_name(spec) if op is not None else "同步"
        if len(seg.get("op_ids", [])) > 1:
            label = " + ".join(seg["op_ids"])
        unit = seg["unit"]
        band = range(seg["first"], seg["end_exclusive"])
        a, b = seg["start"], seg["end"]
        xx, end = self.x(a), self.x(b)
        inset = min(2, (end - xx) / 5)
        if any(self.boundaries[unit, n, a, "end"] for n in band):
            xx += inset
        if any(self.boundaries[unit, n, b, "start"] for n in band):
            end -= inset
        width = max(0, end - xx)
        center = xx + width / 2
        height = len(band) * self.pitch if unit in self.capacity else 24
        outside = None
        necessary = units(label) * 6.6 + 3
        if height >= 13 and width >= necessary:
            direction = ""
        elif width >= 13 and height >= necessary:
            direction = "vertical"
        else:
            direction = ""
            half = min(self.span / 2, units(label) * 3.7 + 5)
            cx = max(self.left + half, min(self.left + self.span - half, center))
            row = 0
            while row < len(self.caption_rows[unit]) and any(
                cx + half > start and cx - half < stop
                for start, stop in self.caption_rows[unit][row]
            ):
                row += 1
            if row == len(self.caption_rows[unit]):
                self.caption_rows[unit].append([])
            self.caption_rows[unit][row].append((cx - half, cx + half))
            outside = cx, row
        self.labels[seg["segment_id"]] = label, direction, outside, xx, width

    def draw_axes(self):
        for unit in ("AIC", "AIV", *self.model.roles):
            count = self.capacity.get(unit, 0)
            if not count and unit not in self.model.roles:
                continue
            self.top += 19 * len(self.caption_rows[unit])
            self.offsets[unit] = self.top
            if count:
                status = "" if unit in self.declared else " 可见"
                if unit in self.unused_units:
                    status = " 未使用"
                self.pieces.append(
                    txt(12, self.top + 13, f"{unit} · {count}{status}", 13)
                )
            else:
                self.pieces.append(
                    txt(
                        12,
                        self.top + 15,
                        self.model.roles[unit].split(" · ")[0] + " · 角色",
                        11,
                    )
                )
            height = count * self.pitch if count else 24
            self.pieces.append(
                f'<rect x="{self.left}" y="{self.top}" width="{self.span}" height="{height}" '
                f'fill="{LANE_BACKGROUND}" data-unit="{h(unit)}"/>'
            )
            for n in sorted({0, count - 1, *(range(8, count - 1, 8))}) if count else []:
                yy = self.top + n * self.pitch
                self.pieces.append(
                    txt(self.left - 7, yy + 4, str(n), 10, 'text-anchor="end"')
                )
                self.pieces.append(
                    f'<path d="M{self.left},{yy}h{self.span}" stroke="#becdd1" stroke-opacity=".55"/>'
                )
            self.top += height + 28
        for core, state in self.analysis["cores"].items():
            unit, n = core[:3], int(core[3:])
            for a, b in state["known_idle_intervals"]:
                self.pieces.append(
                    f'<rect x="{self.x(a):g}" y="{self.offsets[unit] + n * self.pitch}" '
                    f'width="{self.x(b) - self.x(a):g}" height="{self.pitch}" fill="transparent" '
                    f'data-idle="{h(core)}"><title>{h(core)} 已声明空闲 [{fraction_literal(a)}, '
                    f"{fraction_literal(b)})</title></rect>"
                )

    def draw_heading(self):
        for k in range(9):
            t = self.horizon * k / 8
            pos = self.x(t)
            self.heading.append(
                txt(pos, 37, describe_time(t), 11, 'text-anchor="middle"')
            )
            self.heading.append(
                f'<path d="M{pos:g},42V{self.top - 12}" stroke="#b8cacf" stroke-opacity=".45"/>'
            )
        phases = {}
        for task in self.model.tasks.values():
            begin = self.model.bounds[task["id"]][0]
            phases[task["phase"]] = min(begin, phases.get(task["phase"], begin))
        display = self.plan.get("presentation", {}).get("phaseLabels", {})
        prior = 0
        for phase, begin in sorted(phases.items(), key=lambda pair: pair[1]):
            pos = self.x(begin)
            label = display.get(phase, phase)
            if pos >= prior:
                self.heading.append(txt(pos + 3, 58, label, 11, 'fill="#4f646d"'))
                self.heading.append(
                    f'<path d="M{pos:g},62V{self.top - 12}" stroke="#647c85" '
                    'stroke-dasharray="3 2" stroke-opacity=".55"/>'
                )
                prior = pos + 6 * units(label) + 12

    def draw_block(self, op, seg):
        unit, lo, hi = seg["unit"], seg["first"], seg["end_exclusive"]
        key, rep, keys = seg["tasks"][0], seg["representative"], seg["tasks"]
        sid = seg["segment_id"]
        label, direction, outside, xx, width = self.labels.get(sid)
        height = (hi - lo) * self.pitch if unit in self.capacity else 24
        y = self.offsets[unit] + (lo * self.pitch if unit in self.capacity else 0)
        a, b = seg["start"], seg["end"]
        color = self.plan["ops"][op]["color"] if op is not None else "#526579"
        fused = len(seg.get("op_ids", [])) > 1
        identity = key if fused else op or key
        caption = f"{label} · {identity} · {unit} {label_range(lo, hi)} · [{a}, {b})"
        if not rep:
            caption += " · 核内细节未知"
        if fused:
            ids = dumps(seg["op_ids"], ensure_ascii=False)
            attrs = f'data-operation-ids="{h(ids)}"'
        elif op is not None:
            attrs = f'data-operation-id="{h(op)}"'
        else:
            attrs = f'data-control-task="{h(key)}"'

        self.blocks.append(
            f'<g role="button" tabindex="0" {attrs} data-segment-id="{h(sid)}" data-task="{h(key)}" '
            f'data-tasks="{h(dumps(keys, ensure_ascii=False))}" data-representative="{h(rep)}" '
            f'data-range="{h(f"{unit}:{lo}:{hi}")}" data-phase="{h(self.model.tasks[key]["phase"])}" '
            f'data-owner="{h(seg["owner"])}" data-start="{a}" data-end="{b}" '
            f'aria-label="{h(caption)}"><title>{h(caption)}</title>'
        )
        if width:
            self.blocks.append(
                f'<rect x="{xx:g}" y="{y}" width="{width:g}" height="{height}" '
                f'fill="{color}" stroke="#fff" stroke-width=".45"/>'
            )
        else:
            self.blocks.append(
                f'<path d="M{xx:g},{y}v{height}" stroke="{color}" stroke-width="2"/>'
            )
        center = xx + width / 2
        cy = y + height / 2
        self.draw_label(unit, (y, center, cy, width), label, direction, outside, color)
        self.blocks.append("</g>")

    def draw_label(self, unit, position, label, direction, outside, color):
        y, center, cy, width = position
        if outside:
            cx, row = outside
            ty = self.offsets[unit] - 5 - 19 * row
            self.blocks.append(
                f'<path d="M{center:g},{y} L{cx:g},{ty + 2:g}" stroke="#7d9299" '
                'stroke-width=".7" fill="none" pointer-events="none"/>'
            )
            fit = (
                f' textLength="{self.span - 10}" lengthAdjust="spacingAndGlyphs"'
                if units(label) * 7.4 + 10 > self.span
                else ""
            )
            self.blocks.append(
                txt(
                    cx,
                    ty,
                    label,
                    11,
                    'text-anchor="middle" fill="#203a44" stroke="white" stroke-width="2.4" paint-order="stroke"'
                    + fit,
                )
            )
        else:
            transform = (
                f'transform="rotate(-90 {center:g} {cy:g})" ' if direction else ""
            )
            self.blocks.append(
                txt(
                    center,
                    cy + 4,
                    label,
                    11,
                    transform
                    + 'text-anchor="middle" pointer-events="none" fill="'
                    + ink(color)
                    + '"',
                )
            )


def macro_svg(model, analysis, clock):
    return _MacroView(model, analysis, clock).run()


ASSETS = Path(__file__).resolve().parents[2] / "assets"


def viewer_file(name):
    return (ASSETS / "viewer" / name).read_text(encoding="utf-8")


def event_page(title, body, metadata=""):
    modules = ("app", "diagram", "timeline", "detail", "export", "controls")
    script = (
        "window.mountSwimlane = function(root, data, prefix) {\n'use strict';\n"
        + "\n".join(viewer_file(name + ".js") for name in modules)
        + "\nreturn startViewer();\n};\n"
        + viewer_file("mount.js")
    )
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
        "style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; base-uri 'none'\">"
        f"<title>{h(title)}</title>{metadata}<style>{viewer_file('style.css')}"
        ".template-control{padding:8px 4%;background:#e9eff6;color:#1b344d;font:14px system-ui}"
        ".template-control select{max-width:80%;font:inherit}</style></head>"
        f"<body>{body}<script>{script}</script></body></html>"
    )


def delivery_page(title, rows, fragments, metadata, *, fallback=""):
    options = "".join(
        f'<option value="{h(key)}">{h(key)} · {h(label)} · {h(when)}</option>'
        for key, label, when in rows
    )
    selector = (
        '<div class="template-control"><label>执行模板 '
        f'<select id="template-selector">{options}</select></label></div>'
        if len(rows) > 1
        else ""
    )
    fallback = fallback or "请启用 JavaScript 查看交互图，或打开附件中的 SVG。"
    body = (
        selector + '<div id="active-template"></div>'
        f"<noscript>{fallback}</noscript>" + "".join(fragments)
    )
    return event_page(title + " · 计算图与执行泳道", body, metadata)


def _project_instance(instance, instances):
    events = []
    for event in instance["events"]:
        fields = {k: v for k, v in event.items() if k != "cost"}
        if event.get("cost"):
            fields["cost"] = {
                k: v
                for k, v in event["cost"].items()
                if k in ("cost_id", "evidence", "source", "service_cycles")
            }
        events.append(fields)
    instances.append(dict(instance, events=events))


def viewer_payload(plan, analysis):
    """Project a compact view. Keep the full source and diagnostics in attachments."""
    projected = {k: v for k, v in plan.items() if k != "tasks"}
    tasks = []
    for task in plan["tasks"]:
        instances = []
        for instance in task.get("instances", []):
            _project_instance(instance, instances)

        tasks.append(dict(task, instances=instances))
    projected["tasks"] = tasks
    # Constraints have already been checked. Only publication and consumer
    # records are used to navigate between tensors and execution events.
    if plan.get("schedule_contract"):
        projected["schedule_contract"] = {
            k: v
            for k, v in plan["schedule_contract"].items()
            if k != "consumption_domains"
        }
    projected["event_dependencies"] = [
        {k: edge[k] for k in ("src", "dst", "type")}
        for edge in plan.get("event_dependencies", [])
    ]
    compact = dict(analysis)
    compact["cores"] = {
        core: {
            key: value for key, value in row.items() if key not in ("engines", "waits")
        }
        for core, row in analysis["cores"].items()
    }
    return projected, compact


def attachments(prefix):
    files = [
        ("dag.svg", "计算图"),
        ("schedule.svg", "核组图"),
        ("design.json", "展开计划"),
        ("schedule.analysis.json", "区间统计"),
        ("schedule.trace.json", "Trace"),
    ]
    if prefix:
        files.insert(0, ("plan.json", "源计划"))
    return "".join(
        f'<a href="{h(prefix)}{name}" download>{label}</a>' for name, label in files
    )


def render_event_views(model, analysis, dumped, *, bundle=False, prefix=""):
    plan = model.plan
    dag = dag_svg(plan)
    clock = {
        "logical": "逻辑刻度",
        "estimated_us": "估算 µs",
        "estimated_cycles": "参考 cycle",
    }[plan["clock"]]
    if plan.get("scenario") == "synthetic":
        clock += " · 合成示意"
    if plan.get("scenario") == "opmodel":
        clock += " · OpModel 模型 · 未经设备校准"
    if plan.get("reference_frequency_mhz") and plan["clock"] != "logical":
        clock += f" · {describe_time(plan['reference_frequency_mhz'])} MHz"
    schedule = macro_svg(model, analysis, clock)
    op_names = {key: operation_name(op) for key, op in plan["ops"].items()}
    event_ops = {
        eid: event["operations"]
        for eid, event in model.events.items()
        if "op_id" in event["record"] or "ops" in event["record"]
    }
    plan_view, facts = viewer_payload(plan, analysis)
    raw = dumped(
        dict(
            plan=plan_view,
            analysis=facts,
            op_names=op_names,
            event_ops=event_ops,
            controls=list(control_segments(model)),
        )
    )
    raw = raw.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    body = Template(viewer_file("body.html")).substitute(downloads=attachments(prefix))
    slug = h(plan["id"])
    backlink = '<nav><a href="../index.html">← 模板选择</a></nav>' if bundle else ""
    fragment = (
        f'<template data-template="{slug}">{backlink}{body}'
        f'<script data-plan type="application/json" data-prefix="{h(prefix)}">{raw}</script>'
        "</template>"
    )
    if prefix:
        return dag, schedule, fragment
    return (
        dag,
        schedule,
        delivery_page(plan["title"], [], [fragment], "", fallback=dag + schedule),
    )
