# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Logical branch layout for a tensor/operation DAG.

The diagram groups tensors around their owner operation. Only the display order
uses branch hints. Every drawn arrow comes directly from the mathematical DAG.
"""

from collections import defaultdict
from graphlib import TopologicalSorter, CycleError
from unicodedata import east_asian_width

PITCH = 132
HALF_OP = 56
HALF_TENSOR = 52


def fitted_text(txt, x, y, label, size, available, attrs):
    """Keep short labels natural; reserve a font-independent width for long ones."""
    if len(label) * size >= available * 0.88:
        # BBox varies across Chinese/browser/standalone SVG font fallbacks. Use
        # proportional glyph advances as a target, then enforce the card's inset.
        advance = 0
        for ch in label:
            if east_asian_width(ch) in ("W", "F") or ch in "WMwm@%":
                advance += 1
            elif ch in " .,:;|!'ilI":
                advance += 0.32
            elif ch.isupper():
                advance += 0.73
            else:
                advance += 0.60
        length = min(available, size * advance)
        attrs += f' textLength="{length:g}" lengthAdjust="spacingAndGlyphs"'
    return txt(x, y, label, size, attrs)


def op_grid(plan, rows, owner, users):
    ops = list(plan["ops"])
    parents = {k: {owner[t] for t in rows[k]["inputs"] if t in owner} for k in ops}
    hints = plan.get("presentation", {}).get("paths", [])
    fixed = {}
    for lane, chain in enumerate(hints):
        if not isinstance(chain, list) or not chain:
            raise ValueError("presentation.paths expects nonempty ordered op ID lists")
        for index, k in enumerate(chain):
            if k not in parents or k in fixed:
                raise ValueError(
                    f"presentation.paths: unknown or repeated operation {k}"
                )
            fixed[k] = lane
            if index:
                parents[k].add(chain[index - 1])
    try:
        order = list(TopologicalSorter(parents).static_order())
    except CycleError as exc:
        raise ValueError(
            "presentation.paths contradicts the calculation order"
        ) from exc
    rank = {}
    for k in order:
        rank[k] = max((rank.get(p) + 1 for p in parents[k]), default=0)
    # Move a lone preparation to the first stage that actually consumes it.
    for k in ops:
        if not parents[k]:
            children = [n for n in ops if k in parents[n]]
            if children:
                rank[k] = min(rank.get(n) - 1 for n in children)
    lane_of = {}
    layers = defaultdict(list)
    for k in ops:
        layers[rank[k]].append(k)
    for col in sorted(layers):
        items = layers[col]
        used = {fixed[k] for k in items if k in fixed}
        lane_of.update({k: fixed[k] for k in items if k in fixed})
        for k in (k for k in items if k not in fixed):
            nearest = sorted(parents[k], key=lambda p: (-rank.get(p), lane_of.get(p)))
            preference = [lane_of.get(p) for p in nearest]
            preference.extend(range(len(ops)))
            lane_of[k] = next(r for r in preference if r not in used)
            used.add(lane_of[k])
    return rank, lane_of


def clean_points(points):
    out = []
    for p in points:
        if out and p == out[-1]:
            continue
        if len(out) >= 2:
            a, b = out[-2:]
            vertical = a[0] == b[0] == p[0] and (b[1] - a[1]) * (p[1] - b[1]) >= 0
            horizontal = a[1] == b[1] == p[1] and (b[0] - a[0]) * (p[0] - b[0]) >= 0
            if vertical or horizontal:
                out.pop()
        out.append(p)
    return out


def crosses(a, b, box):
    x, y, w, h = box
    if a[0] == b[0]:
        return x - w < a[0] < x + w and max(min(a[1], b[1]), y - h) < min(
            max(a[1], b[1]), y + h
        )
    return y - h < a[1] < y + h and max(min(a[0], b[0]), x - w) < min(
        max(a[0], b[0]), x + w
    )


def choose_wire(src, dst, boxes, gutters, previous, half_card=HALF_OP):
    ax, ay, aw, ah = boxes[src]
    bx, by, bw, bh = boxes[dst]
    others = [v for k, v in boxes.items() if k not in (src, dst)]
    candidates = []
    # A tensor above or below its operation usually takes the short vertical link.
    if ax == bx:
        sign = 1 if by > ay else -1
        candidates.append([(ax, ay + sign * ah), (bx, by - sign * (bh + 1))])
        for side in (1, -1):
            corridor = ax + side * (half_card + 5)
            candidates.append(
                [
                    (ax + side * aw, ay),
                    (corridor, ay),
                    (corridor, by),
                    (bx + side * (bw + 1), by),
                ]
            )
    else:
        side = 1 if bx > ax else -1
        start = (ax + side * aw, ay)
        end = (bx - side * (bw + 1), by)
        left, right = ax + side * (half_card + 5), bx - side * (half_card + 5)
        for height in [ay, by, *gutters]:
            candidates.append(
                [start, (left, ay), (left, height), (right, height), (right, by), end]
            )

    def cost(points):
        segments = list(zip(points, points[1:]))
        hit = sum(crosses(a, b, box) for a, b in segments for box in others)
        length = sum(abs(a[0] - b[0]) + abs(a[1] - b[1]) for a, b in segments)
        overlaps = 0
        for a, b in segments:
            # Penalize overlaid parallel segments without forcing long detours.
            v = a[0] == b[0]
            dim = 1 if v else 0
            line = previous.get((v, a[1 - dim]), ())
            lo, hi = sorted((a[dim], b[dim]))
            overlaps += sum(max(0, min(hi, j) - max(lo, i)) for i, j in line)
        return hit, length + len(segments) * 6 + 0.32 * overlaps

    best = min((clean_points(p) for p in candidates), key=cost)
    for a, b in zip(best, best[1:]):
        v = a[0] == b[0]
        dim = 1 if v else 0
        previous[(v, a[1 - dim])].append(sorted((a[dim], b[dim])))
    return best


class _DagRenderer:
    def __init__(self, plan, svg_root, txt, h, ink, shorten):
        self.plan = plan
        self.svg_root = svg_root
        self.txt = txt
        self.h = h
        self.ink = ink
        self.shorten = shorten
        from .diagram import operation_name, tensor_signature, units

        self.modern = self.plan["version"] == 3
        self.half_op, self.half_tensor = HALF_OP, HALF_TENSOR
        self.pitch, self.stack, self.tensor_height = PITCH, 25, 10
        if self.modern:
            tensor_lines = [
                text
                for spec in self.plan["tensors"].values()
                for text in (spec.get("name") or spec["label"], tensor_signature(spec))
            ]
            self.half_tensor = max(75, (max(map(units, tensor_lines)) * 8 + 18) // 2)
            widest = max(
                units(operation_name(spec)) for spec in self.plan["ops"].values()
            )
            self.half_op = max(62, (widest * 8 + 18) // 2)

            self.pitch, self.stack, self.tensor_height = (
                2 * max(self.half_op, self.half_tensor) + 28,
                40,
                17,
            )
        self.orphan_pitch = 2 * self.half_tensor + 10
        self.separation = 41 if not self.modern else 49
        self.tensor_margin = (
            self.separation + self.tensor_height - 19 if self.modern else 30
        )
        self.rows = {row["op"]: row for row in self.plan["dag"]}
        self.above = defaultdict(list)
        self.orphans = []
        self.top = 12
        self.lane_y = {}
        self.gutters = [4]
        self.boxes = {}
        self.rank = {}
        self.lanes = {}
        self.width = 0
        self.body = []

    def run(self):
        self.assign_lanes()
        self.place_lanes()
        self.place_boxes()
        self.body = [
            self.svg_root(self.width, self.top + 4, "计算 DAG"),
            '<defs><marker id="dag-arrow" viewBox="0 0 8 8" refX="7" refY="4" '
            'markerWidth="5" markerHeight="5" orient="auto"><path d="M0 0 8 4 0 8Z" '
            'fill="#566e75"/></marker></defs>',
        ]
        self.draw_edges()
        for (kind, key), box in self.boxes.items():
            self.draw_node(kind, key, box)
        return "".join(self.body) + "</svg>"

    def assign_lanes(self):
        owner = {t: k for k, row in self.rows.items() for t in row["outputs"]}
        users = defaultdict(list)
        for k, row in self.rows.items():
            for t in row["inputs"]:
                users[t].append(k)
        self.rank, self.lanes = op_grid(self.plan, self.rows, owner, users)
        order = {k: i for i, k in enumerate(self.plan["ops"])}

        for t in self.plan["tensors"]:
            if t in owner:
                continue
            if users[t]:
                first = min(
                    users[t], key=lambda k: (self.rank[k], self.lanes[k], order[k])
                )
                self.above[first].append(t)
            else:
                self.orphans.append(t)

    def place_lanes(self):
        for r in sorted(set(self.lanes.values())):
            ops = [k for k in self.rows if self.lanes[k] == r]
            n_in = max(len(self.above[k]) for k in ops)
            n_out = max(len(self.rows[k]["outputs"]) for k in ops)
            center = (
                self.top
                + 19
                + (self.tensor_margin if n_in else 0)
                + self.stack * max(0, n_in - 1)
            )
            self.lane_y[r] = center
            self.top = (
                center
                + 18
                + (self.tensor_margin if n_out else 0)
                + self.stack * max(0, n_out - 1)
                + 16
            )
            self.gutters.extend((self.top - 4, self.top + 1))

    def place_boxes(self):
        columns = max(self.rank.values()) + 1
        self.width = max(
            760, columns * self.pitch + 8, len(self.orphans) * self.orphan_pitch + 22
        )
        x0 = (self.width - (columns - 1) * self.pitch) / 2

        for k, row in self.rows.items():
            x = x0 + self.rank[k] * self.pitch
            y = self.lane_y.get(self.lanes[k])
            self.boxes["o", k] = (x, y, self.half_op, 19)
            for i, t in enumerate(self.above[k]):
                self.boxes["t", t] = (
                    x,
                    y - self.separation - self.stack * i,
                    self.half_tensor,
                    self.tensor_height,
                )
            for i, t in enumerate(row["outputs"]):
                self.boxes["t", t] = (
                    x,
                    y + self.separation + self.stack * i,
                    self.half_tensor,
                    self.tensor_height,
                )
        if self.orphans:
            for i, t in enumerate(self.orphans):
                self.boxes["t", t] = (
                    self.half_tensor + 12 + self.orphan_pitch * i,
                    self.top + self.tensor_height + 4,
                    self.half_tensor,
                    self.tensor_height,
                )
            self.top += 2 * self.tensor_height + 14

    def draw_edges(self):
        prev = defaultdict(list)
        edges = []
        for k, row in self.rows.items():
            edges.extend((("t", t), ("o", k), k, t) for t in row["inputs"])
            edges.extend((("o", k), ("t", t), k, t) for t in row["outputs"])
        for src, dst, k, t in edges:
            pts = choose_wire(
                src,
                dst,
                self.boxes,
                self.gutters,
                prev,
                max(self.half_op, self.half_tensor),
            )
            path = "M" + " L".join(f"{x:g} {y:g}" for x, y in pts)
            self.body.append(
                f'<path data-edge-op="{self.h(k)}" data-edge-tensor="{self.h(t)}" '
                f'data-from="{self.h(src[1])}" data-to="{self.h(dst[1])}" d="{path}" fill="none" '
                'stroke="#6c8791" stroke-linejoin="round" stroke-width="1.25" '
                'marker-end="url(#dag-arrow)"/>'
            )

    def node_text(self, op, key):
        from .diagram import operation_name, tensor_signature

        spec = (self.plan["ops"] if op else self.plan["tensors"])[key]
        label = (
            (operation_name(spec) if op else spec.get("name") or spec["label"])
            if self.modern
            else spec["label"]
        )
        detail = (
            ("" if op else tensor_signature(spec))
            if self.modern
            else str(spec.get("detail") or "")
        )
        return spec, label, detail

    def draw_node(self, kind, key, box):
        x, y, w, hh = box
        op = kind == "o"
        spec, label, detail = self.node_text(op, key)

        color = (
            spec["color"]
            if op
            else "#eaf4ee"
            if spec["kind"] == "output"
            else "#f8faf9"
        )
        stroke = color if op else "#a6bec5"
        attr = "op" if op else "tensor"
        title = label + (" · " + detail if detail else "") + " · " + key
        identity = f' data-operation-id="{self.h(key)}"' if op else ""
        self.body.append(
            f'<g data-{attr}="{self.h(key)}"{identity} tabindex="0" role="button" '
            f'aria-label="{self.h(title)}"><title>{self.h(title)}</title><rect x="{x - w:g}" '
            f'y="{y - hh:g}" width="{2 * w:g}" height="{2 * hh:g}" '
            f'rx="{4 if op else 10}" fill="{color}" stroke="{stroke}"/>'
        )
        self.draw_label((x, y, w), color, op, label, detail)
        self.body.append("</g>")

    def draw_label(self, position, color, op, label, detail):
        x, y, w = position
        tc = self.ink(color) if op else "#27434e"
        ext = f'text-anchor="middle" fill="{tc}"'
        available = 2 * w - 10
        self.draw_text((x, y), available, op, label, detail, ext)

    def draw_text(self, position, available, op, label, detail, ext):
        x, y = position
        if self.modern:
            self.body.append(
                fitted_text(
                    self.txt,
                    x,
                    y + (-2 if detail else 5),
                    label,
                    13,
                    available,
                    ext + ' font-weight="650"',
                )
            )
            if detail:
                self.body.append(
                    fitted_text(self.txt, x, y + 12, detail, 10.5, available, ext)
                )
        elif op:
            self.body.append(
                fitted_text(
                    self.txt,
                    x,
                    y + (0 if detail else 5),
                    self.shorten(label, 18),
                    13,
                    available,
                    ext + ' font-weight="650"',
                )
            )
            if detail:
                self.body.append(
                    fitted_text(
                        self.txt,
                        x,
                        y + 13,
                        self.shorten(detail, 19),
                        10.8,
                        available,
                        ext,
                    )
                )
        else:
            self.body.append(
                fitted_text(
                    self.txt, x, y + 3.6, self.shorten(label, 19), 10.8, available, ext
                )
            )


def render_dag(plan, svg_root, txt, h, ink, shorten):
    return _DagRenderer(plan, svg_root, txt, h, ink, shorten).run()
