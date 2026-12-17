# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Render a validated schedule as a standalone, fixed-palette, accessible SVG."""

from math import ceil, floor, log10
from xml.etree import ElementTree as ET


def add(parent, tag, attrs=None, content=None):
    elem = ET.SubElement(parent, tag, {k: str(v) for k, v in (attrs or {}).items()})
    if content is not None:
        elem.text = str(content)
    return elem


def core_key(core):
    return core[:3], int(core[3:])


def ink(hex_color):
    rgb = [int(hex_color[slice(i, i + 2)], 16) / 255 for i in (1, 3, 5)]
    r, g, b = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return "#111827" if 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.20 else "#fff"


class _Timeline:
    def __init__(self, plan):
        self.plan = plan
        self.groups, self.kinds = self.plan["groups"], self.plan["classes"]
        self.tasks = {task["id"]: task for task in self.plan["tasks"]}
        self.cores = sorted(
            {core for t in self.tasks.values() for core in self.groups[t["group"]]},
            key=core_key,
        )
        self.indices = {core: i for i, core in enumerate(self.cores)}
        self.width, self.left, self.right, self.row = 1680, 94, 30, 34
        self.legend_rows = ceil(len(self.kinds) / 4)
        self.top = 120 + 31 * self.legend_rows
        self.lane_bottom = self.top + len(self.cores) * self.row
        self.height = self.lane_bottom + 82
        self.t_end = max(t["start"] + t["duration"] for t in self.tasks.values())
        self.scale = (self.width - self.left - self.right) / self.t_end
        self.root = ET.Element(
            "svg",
            {
                "xmlns": "http://www.w3.org/2000/svg",
                "viewBox": f"0 0 {self.width} {self.height}",
                "width": str(self.width),
                "height": str(self.height),
                "role": "img",
                "aria-labelledby": "heading desc",
            },
        )
        self.num_instances = 0
        self.defs = None

    def run(self):
        self.heading()
        self.legend()
        self.ticks()
        self.draw_tasks()
        add(
            self.root,
            "text",
            {"x": 16, "y": self.height - 9, "class": "detail muted"},
            f"{len(self.cores)} 条核轨　·　{self.num_instances} 个任务实例",
        )
        return ET.tostring(self.root, encoding="unicode")

    def heading(self):
        add(self.root, "title", {"id": "heading"}, self.plan["title"])
        add(
            self.root,
            "desc",
            {"id": "desc"},
            "预期调度，每行对应一枚物理核。悬停或聚焦可查看任务详情。",
        )
        add(
            self.root,
            "style",
            content=(
                "text{font:14px 'Segoe UI','Microsoft YaHei',sans-serif;fill:#18283c}"
                ".title{font-size:23px;font-weight:650}.muted{fill:#4a5b70}"
                ".detail{font-size:12px}.task{cursor:crosshair}.task:focus{outline:none}"
                ".task:focus rect,.task:hover rect{stroke:#0d1827;stroke-width:2}"
            ),
        )
        self.defs = add(self.root, "defs")
        add(
            self.root,
            "rect",
            {"width": self.width, "height": self.height, "fill": "#fff"},
        )
        add(self.root, "text", {"x": 16, "y": 34, "class": "title"}, self.plan["title"])
        unit = (
            "逻辑刻度 · 条宽表示一种可行次序，不能读作延迟"
            if self.plan["clock"] == "logical"
            else "估算微秒 · 任务依据见详情，实际延迟待验证"
        )
        add(self.root, "text", {"x": 16, "y": 60, "class": "muted"}, unit)

    def legend(self):
        for i, kind in enumerate(self.kinds.values()):
            x, y = 18 + (i % 4) * 412, 84 + (i // 4) * 31
            add(
                self.root,
                "rect",
                {
                    "x": x,
                    "y": y - 11,
                    "width": 14,
                    "height": 14,
                    "rx": 3,
                    "fill": kind["color"],
                },
            )
            add(self.root, "text", {"x": x + 21, "y": y + 1}, kind["label"])
        for i, core in enumerate(self.cores):
            y = self.top + self.row * i
            add(
                self.root,
                "rect",
                {
                    "x": 0,
                    "y": y,
                    "width": self.width,
                    "height": self.row,
                    "fill": "#f4f6f7",
                },
            )
            add(self.root, "text", {"x": 16, "y": y + 22}, core)

    def ticks(self):
        magnitude = 10 ** floor(log10(self.t_end / 8))
        step = next(
            m * magnitude for m in (1, 2, 5, 10) if m * magnitude >= self.t_end / 8
        )
        ticks = [i * step for i in range(floor(self.t_end / step) + 1)]
        if self.t_end - ticks[-1] > step * 0.3:
            ticks.append(self.t_end)
        for tick in ticks:
            x = self.left + self.scale * tick
            add(
                self.root,
                "line",
                {
                    "x1": x,
                    "x2": x,
                    "y1": self.top - 6,
                    "y2": self.lane_bottom,
                    "stroke": "#ccd6de",
                    "stroke-dasharray": "2 5",
                },
            )
            add(
                self.root,
                "text",
                {
                    "x": x,
                    "y": self.top - 12,
                    "text-anchor": "middle",
                    "class": "detail",
                },
                f"{tick:g}",
            )

    def draw_tasks(self):
        for t in self.tasks.values():
            style = self.kinds[t["kind"]]
            for core in self.groups[t["group"]]:
                self.draw_instance(t, core, style)

    def draw_instance(self, t, core, style):
        i = self.num_instances
        self.num_instances += 1
        x, y = (
            self.left + t["start"] * self.scale,
            self.top + self.row * self.indices[core] + 5,
        )
        w = t["duration"] * self.scale
        group = add(self.root, "g", {"class": "task", "id": f"t{i}", "tabindex": "0"})
        fields = [f"{key} = {value}" for key, value in t.items()]
        add(
            group,
            "title",
            content=core + " · " + style["label"] + "\n" + "\n".join(fields),
        )
        add(
            group,
            "rect",
            {
                "x": x,
                "y": y,
                "width": w,
                "height": 24,
                "rx": min(3, w / 3),
                "fill": style["color"],
            },
        )
        if w > 25:
            clip = add(self.defs, "clipPath", {"id": f"c{i}"})
            add(clip, "rect", {"x": x + 3, "y": y, "width": w - 6, "height": 24})
            name = style["label"] + (f" · {t['tile']}" if "tile" in t else "")
            add(
                group,
                "text",
                {
                    "x": x + 5,
                    "y": y + 17,
                    "style": "fill:" + ink(style["color"]),
                    "class": "detail",
                    "clip-path": f"url(#c{i})",
                },
                name,
            )


def render_svg(plan):
    return _Timeline(plan).run()
