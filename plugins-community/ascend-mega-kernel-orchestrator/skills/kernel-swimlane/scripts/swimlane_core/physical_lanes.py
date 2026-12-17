# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Resource-time diagrams. The vertical core coordinates stay fixed within each section."""

from bisect import bisect_right
from collections import defaultdict
from itertools import groupby
from math import isclose

from .diagram import (
    compact_tasks,
    h,
    ink,
    operation_name,
    shorten,
    svg_root,
    task_name,
    txt,
    units,
)

LEFT, RIGHT, WIDTH = 149, 1249, 1270
BLUE = "#203c4c"


def intervals(values):
    for _, run in groupby(
        enumerate(sorted(set(values))), lambda pair: pair[1] - pair[0]
    ):
        indexes = [v for _, v in run]
        yield indexes[0], indexes[-1] + 1


def ends(t):
    return t["start"] + t["duration"]


def caps(plan):
    result = dict(plan.get("presentation", {}).get("capacity", {}))
    for group in plan["groups"].values():
        for core in group:
            k, i = core[:3], int(core[3:])
            result[k] = max(result.get(k, 0), i + 1)
    return result


def axis(tasks, logical):
    """Collapse only globally empty logical intervals. Estimated microseconds stay proportional."""
    changes = defaultdict(int)
    for t in tasks:
        active = int(t.get("syncScope") != "global")
        changes[t["start"]] += active
        changes[ends(t)] -= active
    times = sorted(changes)
    covered, total, offsets = 0, 0, [0]
    for a, b in zip(times, times[1:]):
        covered += changes[a]
        total += (b - a) * (1 if covered or not logical else 0)
        offsets.append(total)
    if not total:
        offsets = [t - times[0] for t in times]
        total = offsets[-1]

    def project(t):
        pos = min(len(times) - 2, max(0, bisect_right(times, t) - 1))
        value = offsets[pos] + (offsets[pos + 1] - offsets[pos]) * (t - times[pos]) / (
            times[pos + 1] - times[pos]
        )
        return LEFT + (RIGHT - LEFT) * value / total

    return project


def symbol_bands(roles, ids, tasks):
    """Honor author-provided symbolic partitions; allocate other roles by concurrent activity."""
    fixed = {r: tuple(roles[r]["band"]) for r in ids if "band" in roles[r]}
    times = defaultdict(list)
    for t in tasks:
        times[t["group"]].append((t["start"], ends(t)))

    def simultaneous(a, b):
        return any(x < y2 and x2 < y for x, y in times[a] for x2, y2 in times[b])

    # Find free contiguous intervals on a common proportional role axis.
    for role in sorted(
        ids, key=lambda r: (-sum(simultaneous(r, s) for s in ids if s != r), r)
    ):
        if role in fixed:
            continue
        neighbors = [s for s in ids if s != role and simultaneous(role, s)]
        if not neighbors:
            fixed[role] = (0, 1)
            continue
        used = sorted(fixed[s] for s in neighbors if s in fixed)
        free = []
        last = 0
        for a, b in used:
            if a > last:
                free.append((last, a))
            last = max(last, b)
        if last < 1:
            free.append((last, 1))
        if not free:
            # Conflicting authored bands: use explicit role rows and avoid superposition.
            return {k: (i / len(ids), (i + 1) / len(ids)) for i, k in enumerate(ids)}
        a, b = max(free, key=lambda pair: pair[1] - pair[0])
        pending = sum(1 for s in neighbors if s not in fixed)
        fixed[role] = (a, a + (b - a) / (pending + 1))
    return fixed


def _conflicting_roles(window, bands):
    conflict = set()
    for i, t in enumerate(window):
        lo, hi = bands[t["group"]]
        for other in window[slice(i + 1, None)]:
            if other["start"] >= ends(t):
                break
            a, b = bands[other["group"]]
            if lo < b and a < hi:
                conflict.update((t["id"], other["id"]))
    return conflict


def _place_roles(active, bands, parallel, cells):
    for t in sorted(
        active,
        key=lambda t: (
            bands[t["group"]][1] - bands[t["group"]][0],
            t["start"],
            t["id"],
        ),
    ):
        lo, hi = bands[t["group"]]
        options = [
            (sum(parallel(t, s) for s in placed), a - b, a, b)
            for (a, b), placed in cells.items()
            if lo <= a and b <= hi
        ]
        _, _, a, b = min(options)
        cells[a, b].append(t)


def _assign_role_rows(placed, a, b, by_task):
    rows = []
    for t in sorted(placed, key=lambda t: (t["start"], t["id"])):
        row = next((r for r in rows if ends(r[-1]) <= t["start"]), None)
        if row is None:
            row = []
            rows.append(row)
        row.append(t)
    for i, row in enumerate(rows):
        for t in row:
            by_task[t["id"]] = (
                a + (b - a) * i / len(rows),
                a + (b - a) * (i + 1) / len(rows),
            )


def role_task_bands(tasks, bands):
    """Split simultaneous overlapping display bands locally, within their original intervals."""
    by_task = {t["id"]: bands[t["group"]] for t in tasks}
    adjusted = set()
    windows = []
    edge = float("-inf")
    for t in sorted(tasks, key=lambda t: (t["start"], t["id"])):
        if t["start"] >= edge:
            windows.append([])
        windows[-1].append(t)
        edge = max(edge, ends(t))

    def parallel(a, b):
        return a["start"] < ends(b) and b["start"] < ends(a)

    for window in windows:
        conflict = _conflicting_roles(window, bands)

        if not conflict:
            continue
        active = [t for t in window if t["id"] in conflict]
        cuts = sorted({v for t in active for v in bands[t["group"]]})
        cells = {(a, b): [] for a, b in zip(cuts, cuts[1:])}
        # Place narrower declared bands first. Each task stays inside its own band.
        _place_roles(active, bands, parallel, cells)

        for (a, b), placed in cells.items():
            _assign_role_rows(placed, a, b, by_task)

        adjusted.update(conflict)
    return by_task, adjusted


def work_summary(t):
    if t.get("caption"):
        return t["caption"]
    work = t.get("work")
    if isinstance(work, str):
        return work
    if isinstance(work, dict):
        for k in ("detail", "reduction", "compute", "state"):
            if isinstance(work.get(k), str):
                return work[k]
    return ""


def sections(plan):
    tasks = plan["tasks"]
    specified = plan.get("presentation", {}).get("sections", [])
    if specified:
        return [(s, [t for t in tasks if t["phase"] in s["phases"]]) for s in specified]
    return [
        (
            {
                "title": "执行排布",
                "phases": list(dict.fromkeys(t["phase"] for t in tasks)),
            },
            tasks,
        )
    ]


def focus_windows(plan, tasks, cap):
    """Find small stable, contiguous physical ranges whose bars would otherwise lack labels."""
    assignments = defaultdict(set)
    phase_cores = defaultdict(lambda: defaultdict(set))
    role_units = set()
    for task in tasks:
        if task.get("syncScope") == "global":
            return {}
        group = task["group"]
        if group in plan.get("roles", {}):
            role_units.add(plan["roles"][group]["unit"])
            continue
        by_unit = defaultdict(set)
        for name in plan["groups"][group]:
            by_unit[name[:3]].add(int(name[3:]))
        for unit, ids in by_unit.items():
            assignments[unit].add(frozenset(ids))
            phase_cores[unit][task.get("phase", "")].update(ids)
    windows = {}
    for unit, sets in assignments.items():
        if any(len(ids) == cap[unit] for ids in sets):
            return {}
        if any(a != b and a & b for a in sets for b in sets):
            return {}
        if len({frozenset(group) for group in phase_cores[unit].values()}) > 1:
            return {}
        used = set().union(*sets)
        lo, hi = min(used), max(used) + 1
        if (
            unit not in role_units
            and len(used) <= min(8, cap[unit] / 8)
            and hi - lo == len(used)
        ):
            windows[unit] = (lo, hi)
    return windows


def label_range(lo, hi):
    return str(lo) if hi == lo + 1 else f"{lo}–{hi - 1}"


def _collect_role_intervals(tasks, roles, unit, logical, plan, capacity, physical):
    for task in tasks:
        if task.get("syncScope") == "global":
            continue
        group = task["group"]
        interval = (task["start"], ends(task))
        if group in roles:
            if roles[group]["unit"] == unit:
                logical.append(interval)
            continue
        members = [c for c in plan["groups"][group] if c.startswith(unit)]
        if members:
            if len(members) != capacity:
                return False
            physical.append(interval)
    return True


def shared_role_axis(plan, tasks, unit):
    """A complete physical allocation can use the same outline as separate logical-role phases."""
    capacity = plan.get("presentation", {}).get("capacity", {}).get(unit)
    if not capacity:
        return False
    physical, logical = [], []
    roles = plan.get("roles", {})
    if not _collect_role_intervals(
        tasks, roles, unit, logical, plan, capacity, physical
    ):
        return False

    if not physical or not logical:
        return False
    logical.sort()
    k = 0
    for start, end in sorted(physical):
        while k < len(logical) and logical[k][1] <= start:
            k += 1
        if k < len(logical) and logical[k][0] < end:
            return False
    return True


def _header_entry(labels, phase, cuts, ts, summary, lo, ax, hi, entries):
    name = labels.get(phase, phase)
    if len(cuts) > 2 and (len(set(t["phase"] for t in ts)) == 1):
        within = []
        for t in summary:
            if t["phase"] != phase or not t["ops"]:
                continue
            if lo - 0.01 <= ax(t["start"]) and ax(ends(t)) <= hi + 0.01:
                within.append(t)

        options = list(dict.fromkeys(t.get("displayLabel", t["label"]) for t in within))
        if len(options) == 1:
            name = options[0]
    entries.append((lo, hi, phase, name))


def section_headers(ts, summary, ax, labels):
    entries = []
    for phase in sorted(
        {t["phase"] for t in ts},
        key=lambda p: min(t["start"] for t in ts if t["phase"] == p),
    ):
        work = [t for t in ts if t["phase"] == phase and t.get("syncScope") != "global"]
        if not work:
            continue
        marks = sorted(
            ax(t["start"])
            for t in ts
            if t["phase"] == phase and t.get("syncScope") == "global"
        )
        a, b = min(ax(t["start"]) for t in work), max(ax(ends(t)) for t in work)
        cuts = [a] + [c for c in marks if a + 0.1 < c < b - 0.1] + [b]
        for lo, hi in zip(cuts, cuts[1:]):
            _header_entry(labels, phase, cuts, ts, summary, lo, ax, hi, entries)

    rows = []
    output = []
    for a, b, p, label in sorted(entries):
        i = next((n for n, x in enumerate(rows) if x <= a + 0.01), len(rows))
        if i == len(rows):
            rows.append(b)
        else:
            rows[i] = b
        output.append((i, a, b, p, label))
    return output, len(rows)


class _SectionRenderer:
    def __init__(self, plan, s, tasks, cap, idx, top, detailed):
        self.plan = plan
        self.s = s
        self.tasks = tasks
        self.cap = cap
        self.idx = idx
        self.top = top
        self.detailed = detailed
        self.roles = self.plan.get("roles", {})
        self.prefs = self.plan.get("presentation", {})
        sub = dict(self.plan, tasks=self.tasks, roles=self.roles)
        self.batches = compact_tasks(sub)
        if self.detailed:
            self.table = self.tasks
            self.active_groups = self.plan["groups"]
        else:
            self.table = self.batches["tasks"]
            self.active_groups = self.batches["groups"]
        self.ax = axis(
            self.tasks, self.plan["clock"] == "logical" and not self.detailed
        )
        self.marks = []
        self.untimed = {}
        self.narrow_labels = {}
        self.geometries = defaultdict(list)
        self.complete_task_labels = defaultdict(list)
        self.physical = {unit: [] for unit in ("AIC", "AIV")}
        self.symbolic = defaultdict(list)
        self.focus = (
            {} if self.detailed else focus_windows(self.plan, self.tasks, self.cap)
        )
        self.ds = []
        self.y = self.first_y = self.top
        # Per-unit geometry is recalculated for each resource band.
        self.phys, self.rolework, self.rids = [], [], []
        self.corecount = 0
        self.cnts = set()
        self.fractions, self.task_bands = {}, {}
        self.role_conflicts = set()
        self.low = self.high = 0
        self.magnified = self.shared = False
        self.height = self.roleheight = self.gap = 0
        self.role_top = self.bottom = self.top

    @staticmethod
    def member_ids(t):
        return t.get("member_ids", [t["id"]])

    def run(self):
        self.aggregate()
        self.header()
        self.index_tasks()
        for unit in ("AIC", "AIV", "sync"):
            self.draw_unit(unit)

        for j, t in enumerate(self.table):
            self.draw_task(j, t)
        self.legend()
        self.ds.append("</g>")
        return "".join(self.ds), int(self.y + 16)

    def counts(self, t):
        return self.active_groups.get(t["group"], [])

    def name(self, t):
        return t.get("displayLabel") or task_name(self.plan, t)

    def aggregate(self):
        if not self.detailed and self.plan["clock"] == "logical":
            aggregate = []
            tails = {}
            barriers = [
                t["start"] for t in self.tasks if t.get("syncScope") == "global"
            ]
            for t in sorted(self.table, key=lambda t: t["start"]):
                key = (
                    t["phase"],
                    t["group"],
                    tuple(t["ops"]),
                    self.name(t),
                    t.get("caption"),
                )
                prev = tails.get(key)
                adjacent = (
                    prev
                    and t["ops"]
                    and isclose(self.ax(ends(prev)), self.ax(t["start"]), abs_tol=0.001)
                )
                if adjacent and not any(
                    ends(prev) <= v <= t["start"] for v in barriers
                ):
                    prev["member_ids"].extend(t["member_ids"])
                    prev["duration"] = ends(t) - prev["start"]
                else:
                    tails[key] = t
                    aggregate.append(t)
            self.table = aggregate

    def header(self):
        self.ds = [
            f'<g data-section="{self.idx}" data-section-title="{h(self.s["title"])}">'
        ]
        self.ds.append(txt(17, self.top + 20, self.s["title"], 18, 'font-weight="700"'))
        if self.s.get("note"):
            self.ds.append(
                txt(
                    RIGHT,
                    self.top + 20,
                    shorten(self.s["note"], 108),
                    11,
                    'text-anchor="end"',
                )
            )
        head, num = section_headers(
            self.tasks, self.table, self.ax, self.prefs.get("phaseLabels", {})
        )
        for row, x1, x2, p, label in head:
            if x2 - x1 > 15:
                attrs = f'text-anchor="middle" data-phase="{h(p)}" font-weight="650"'
                self.ds.append(
                    txt(
                        (x1 + x2) / 2,
                        self.top + 49 + 21 * row,
                        shorten(label, max(2, int((x2 - x1 - 4) / 7))),
                        13,
                        attrs,
                    )
                )
        self.y = self.top + 36 + 21 * num
        self.first_y = self.y

    def index_tasks(self):
        for t in self.table:
            if t.get("syncScope") == "global":
                continue
            if t["group"] in self.roles:
                self.symbolic[self.roles[t["group"]]["unit"]].append(t)
            else:
                for unit in set(c[:3] for c in self.counts(t)):
                    self.physical[unit].append(t)

    def draw_unit(self, unit):
        self.phys = self.physical.get(unit, [])
        self.rolework = self.symbolic.get(unit, [])
        if not self.phys and not self.rolework:
            return
        self.corecount = self.cap.get(unit, 0)
        self.cnts = {0, self.corecount}
        for t in self.phys:
            nums = [int(c[3:]) for c in self.counts(t) if c.startswith(unit)]
            for lo, hi in intervals(nums):
                self.cnts.update((lo, hi))
        self.rids = list(dict.fromkeys(t["group"] for t in self.rolework))
        self.fractions = symbol_bands(self.roles, self.rids, self.rolework)
        self.task_bands, self.role_conflicts = role_task_bands(
            self.rolework, self.fractions
        )
        self.position(unit)
        self.draw_axis(unit)
        self.draw_physical(unit)
        self.draw_roles(unit)
        self.draw_notes(unit)
        self.ds.append("</g>")
        self.y = self.bottom + 9

    def position(self, unit):
        self.height = (
            (
                max(66, min(146, 32 * (len(self.cnts) - 1)))
                if not self.detailed
                else max(55, self.corecount * 25)
            )
            if self.phys
            else 0
        )
        self.low, self.high = 0, self.corecount
        if unit in self.focus:
            a, b = self.focus[unit]
            cuts = sorted(point for point in self.cnts if a <= point <= b)
            if any(
                (end - start) * self.height / self.corecount < 12
                for start, end in zip(cuts, cuts[1:])
            ):
                self.low, self.high = a, b
                self.height = max(self.height, 32 * (self.high - self.low))
        self.magnified = (self.low, self.high) != (0, self.corecount)
        self.roleheight = (
            max(68, min(180, 47 / min(b - a for a, b in self.task_bands.values())))
            if self.rids
            else 0
        )
        self.shared = bool(
            self.phys
            and self.rids
            and not self.detailed
            and shared_role_axis(self.plan, self.tasks, unit)
        )
        if self.shared:
            self.height = self.roleheight = max(self.height, self.roleheight)
        self.gap = 8 if self.phys and self.rids and not self.shared else 0
        self.role_top = self.y if self.shared else self.y + self.height + self.gap
        self.bottom = self.role_top + self.roleheight

    def draw_axis(self, unit):
        scale_meta = (
            f' data-scale="local" data-visible-first="{self.low}" data-visible-end="{self.high}"'
            if self.magnified
            else ""
        )
        layout = (
            "roles-and-all-cores"
            if self.shared
            else (
                "mixed"
                if self.phys and self.rids
                else "physical"
                if self.phys
                else "roles"
            )
        )
        self.ds.append(
            f'<g data-unit="{unit}" data-capacity="{self.corecount}" data-layout="{layout}"{scale_meta}>'
        )
        self.ds.append(
            txt(
                16,
                self.y + 25,
                unit if unit != "sync" else "同步",
                18,
                'font-weight="700"',
            )
        )
        platform = unit in self.prefs.get("capacity", {}) and not self.detailed
        if self.corecount:
            cap_label = f"{self.corecount} 核"
            if self.magnified:
                cap_label = f"{self.high - self.low} / {self.corecount} 核"
            elif platform and self.rids and not self.phys:
                cap_label = f"平台 {self.corecount} 核"
            self.ds.append(txt(16, self.y + 44, cap_label, 12))
        for yy, hh in (
            [(self.y, self.height)]
            if self.shared
            else [(self.y, self.height), (self.role_top, self.roleheight)]
        ):
            if hh:
                self.ds.append(
                    f'<rect x="{LEFT}" y="{yy:g}" width="{RIGHT - LEFT}" height="{hh:g}" '
                    'rx="3" fill="#f4f6f7" stroke="#d7e0e0"/>'
                )

    def draw_physical(self, unit):
        if self.phys:
            cuts = sorted(
                c
                for c in (self.cnts if not self.detailed else range(self.corecount + 1))
                if self.low <= c <= self.high
            )
            for a, b in zip(cuts, cuts[1:]):
                yy = self.y + self.height * (a - self.low) / (self.high - self.low)
                hh = self.height * (b - a) / (self.high - self.low)
                if hh >= 10 and not self.shared:
                    self.ds.append(
                        txt(
                            LEFT - 7,
                            yy + hh / 2 + 3,
                            str(a) if a + 1 == b else f"{a}–{b - 1}",
                            10,
                            'text-anchor="end"',
                        )
                    )
            for t in self.phys:
                if self.shared:
                    self.complete_task_labels[t["id"]].append(
                        f"{self.corecount} {unit}"
                    )
                core_ids = [int(c[3:]) for c in self.counts(t) if c.startswith(unit)]
                for a, b in intervals(core_ids):
                    yy = self.y + self.height * (a - self.low) / (self.high - self.low)
                    hh = self.height * (b - a) / (self.high - self.low)
                    self.geometries[t["id"]].append(
                        (yy, hh, unit, f'data-core-first="{a}" data-core-end="{b}"')
                    )

    def draw_roles(self, unit):
        if self.rids:
            yy = self.role_top
            captions = defaultdict(list)
            for key, (a, b) in self.fractions.items():
                if len(self.rids) == 1 or b - a < 0.999:
                    captions[(a, b)].append(
                        self.roles[key].get("bandLabel") or self.roles[key]["label"]
                    )
            for (a, b), names in captions.items():
                # Use an author's short logical-role label; keep the full description in the task.
                hh = self.roleheight * (b - a)
                if hh >= 12 and not self.role_conflicts:
                    desc = shorten(" / ".join(names), 16)
                    self.ds.append(
                        txt(
                            LEFT - 7,
                            yy + (a + b) * self.roleheight / 2 + 4,
                            desc,
                            10,
                            'text-anchor="end"',
                        )
                    )
            for t in self.rolework:
                a, b = self.task_bands[t["id"]]
                extra = ""
                if t["id"] in self.role_conflicts:
                    lo, hi = self.fractions[t["group"]]
                    extra = (
                        f' data-role-layout="display-only" data-source-band-first="{lo:g}" '
                        f'data-source-band-end="{hi:g}"'
                    )
                self.geometries[t["id"]].append(
                    (
                        yy + self.roleheight * a,
                        self.roleheight * (b - a),
                        unit,
                        f'data-role="{h(t["group"])}" data-band-first="{a:g}" data-band-end="{b:g}"{extra}',
                    )
                )

    def draw_notes(self, unit):
        if self.role_conflicts:
            self.ds.append(
                txt(
                    LEFT,
                    self.bottom + 14,
                    "并列为逻辑角色，物理并发与用核数未确认",
                    11,
                    'fill="#4e6672" data-axis-note="parallel-roles"',
                )
            )
            self.bottom += 20
        if self.magnified:
            omitted = "、".join(
                label_range(a, b)
                for a, b in ((0, self.low), (self.high, self.corecount))
                if a < b
            )
            desc = f"局部放大 {unit} {label_range(self.low, self.high)} · 核 {omitted} 未在本段展开"
            self.ds.append(
                txt(
                    LEFT,
                    self.bottom + 14,
                    desc,
                    11,
                    'fill="#4e6672" data-scale-note="local"',
                )
            )
            self.bottom += 20
        if self.shared:
            desc = f"子带表示逻辑角色，物理核号未指定 · 全部 {self.corecount} {unit} 共用同一资源带"
            self.ds.append(
                txt(
                    LEFT,
                    self.bottom + 14,
                    desc,
                    11,
                    'fill="#4e6672" data-axis-note="roles-and-all-cores"',
                )
            )
            self.bottom += 20

    def draw_task(self, j, t):
        ids = self.member_ids(t)
        key = f"s{self.idx}-b{j}"
        attrs = (
            f'data-task="{h(t["id"])}"'
            if self.detailed
            else f'data-cluster="{key}" data-members="{h(ids)}" data-work-note="{h(t.get("work_note", ""))}"'
        )
        x = self.ax(t["start"])
        end = self.ax(ends(t))
        w = max(0, end - x)
        tip = self.name(t)
        caption = work_summary(t)
        if len(t["ops"]) > 1:
            # A v2 interval belongs to the group; it supplies no times for its component operations.
            for op in t["ops"]:
                self.untimed[op] = operation_name(self.plan["ops"][op])
            if t.get("syncScope") != "global":
                return
        if len(t["ops"]) == 1:
            op = t["ops"][0]
            tip = operation_name(self.plan["ops"][op])
            attrs += f' data-operation-id="{h(op)}"'
        full = " / ".join(self.complete_task_labels[t["id"]])
        if full and full not in caption:
            caption = full + (" · " + caption if caption else "")
        if t.get("syncScope") == "global":
            self.draw_sync(x, end, attrs, tip, caption)
            return
        geoms = self.geometries[t["id"]]
        if not geoms:
            return
        cy = geoms[0][0] + geoms[0][1] / 2
        self.ds.append(
            f'<g {attrs} data-x="{x:g}" data-end="{end:g}" data-y="{cy:g}" '
            f'data-start-time="{t["start"]:g}" data-end-time="{ends(t):g}" '
            f'tabindex="0" role="button" aria-label="{h(tip)}"><title>{h(tip)} · '
            f"{h(caption)} · [{t['start']:g}, {ends(t):g})</title>"
        )
        color = self.plan["ops"][t["ops"][0]]["color"] if t["ops"] else "#54636e"
        for yy, hh, unit, attr in geoms:
            self.draw_strip(t, (yy, hh, unit, attr), (x, w), color, tip, caption)
        self.ds.append("</g>")

    def draw_sync(self, x, end, attrs, tip, caption):
        self.y = max(self.y, self.first_y + 24)
        cy = self.first_y + (self.y - self.first_y) / 2
        self.ds.append(
            f'<g {attrs} data-x="{x:g}" data-end="{end:g}" data-y="{cy:g}" '
            f'tabindex="0" role="button"><title>{h(tip)} · {h(caption)}</title>'
            f'<path data-sync="global" d="M{x:g} {self.first_y - 2:g} V{self.y - 6:g}" '
            'stroke="#b14b35" stroke-width="1.6" stroke-dasharray="5 4"/>'
            f'<path d="M{x:g} {self.first_y - 2:g} V{self.y - 6:g}" stroke="transparent" stroke-width="6"/></g>'
        )
        self.marks.append((x, tip, caption))

    def draw_strip(self, t, geometry, span, color, tip, caption):
        yy, hh, unit, attr = geometry
        x, w = span
        # Keep even strips without enough room for text faithful to their participants.
        inset = min(0.8, hh / 8)
        self.ds.append(
            f'<rect data-unit="{unit}" {attr} x="{x + 0.5:g}" y="{yy + inset:g}" '
            f'width="{max(0, w - 1):g}" height="{max(0, hh - 2 * inset):g}" rx="2" '
            f'fill="{color}"/>'
        )
        available = max(1, w - 9)
        needed = units(tip) * 5.5
        horizontal = hh >= 12 and available >= needed
        vertical = not horizontal and w >= 13 and hh >= needed + 8
        if vertical:
            cx, cy = x + w / 2, yy + hh / 2
            self.ds.append(
                txt(
                    cx,
                    cy + 4,
                    tip,
                    10,
                    f'transform="rotate(-90 {cx:g} {cy:g})" '
                    f'text-anchor="middle" pointer-events="none" fill="{ink(color)}"',
                )
            )
        elif not horizontal:
            short = t["ops"][0] if t["ops"] else t["id"]
            if hh >= 9 and w >= units(short) * 5 + 2:
                self.ds.append(
                    txt(
                        x + w / 2,
                        yy + hh / 2 + 3,
                        short,
                        9,
                        f'text-anchor="middle" pointer-events="none" fill="{ink(color)}"',
                    )
                )
            self.narrow_labels[short] = tip
        if horizontal:
            self.draw_text((x, yy, w, hh), available, tip, caption, color)

    def draw_text(self, rect, available, tip, caption, color):
        x, yy, w, hh = rect
        fontsize = 14 if hh > 24 and w > 80 else 11
        two = bool(caption) and hh >= 32 and w > 52
        text = tip
        inline = not two and caption and hh < 32
        if inline and units(tip + " · " + caption) * 6.2 < w - 6:
            text = tip + " · " + caption
        size = max(9, min(fontsize, 2 * available / max(1, units(text))))
        width = min(available, units(text) * size * 0.54)
        at = yy + hh / 2 + (0 if two else 4)
        self.ds.append(
            txt(
                x + w / 2,
                at,
                text,
                size,
                f'text-anchor="middle" fill="{ink(color)}" font-weight="650" '
                f'textLength="{width:g}" lengthAdjust="spacingAndGlyphs"',
            )
        )
        if two:
            sub = shorten(caption, max(2, int(available / 5.7)))
            subwidth = min(available, units(sub) * 5.7)
            self.ds.append(
                txt(
                    x + w / 2,
                    at + 14,
                    sub,
                    11,
                    f'text-anchor="middle" fill="{ink(color)}" textLength="{subwidth:g}" '
                    'lengthAdjust="spacingAndGlyphs"',
                )
            )

    def legend(self):
        if self.marks:
            distinct = sorted({x for x, _, _ in self.marks})
            last = LEFT - 8
            for x, label, caption in sorted(self.marks):
                i = distinct.index(x)
                lo = LEFT if i == 0 else (distinct[i - 1] + x) / 2
                hi = RIGHT if i + 1 == len(distinct) else (x + distinct[i + 1]) / 2
                label = label + (
                    " · " + caption if caption and caption != label else ""
                )
                text = shorten(label, max(2, int((hi - lo - 5) / 6.1)))
                # Place the callout next to its own barrier; contain its text in the diagram.
                tw = units(text) * 6
                tx = max(lo + tw / 2, min(hi - tw / 2, x))
                if hi - lo > 18 and tx - tw / 2 >= last - 1:
                    self.ds.append(
                        txt(
                            tx,
                            self.y + 11,
                            text,
                            10.5,
                            'text-anchor="middle" fill="#ad482e" font-weight="650"',
                        )
                    )
                    last = tx + tw / 2
            self.y += 23
        self.draw_key()

    def draw_key(self):
        for label, entries in (
            ("窄片段", self.narrow_labels),
            ("未单独定时", self.untimed),
        ):
            if not entries:
                continue
            self.y += 17
            self.ds.append(txt(LEFT, self.y, label, 11))
            x = LEFT + 90
            for key, title in entries.items():
                text = f"{key} · {title}"
                width = min(RIGHT - LEFT - 95, units(text) * 6.6 + 20)
                if x + width > RIGHT:
                    self.y += 17
                    x = LEFT + 90
                if key in self.plan["ops"]:
                    attr = (
                        "data-untimed-op"
                        if entries is self.untimed
                        else "data-operation-ref"
                    )
                    self.ds.append(
                        f'<g {attr}="{h(key)}" tabindex="0" role="button">'
                        + txt(x, self.y, text, 11)
                        + "</g>"
                    )
                else:
                    self.ds.append(txt(x, self.y, text, 11))
                x += width
            self.y += 5


def draw_section(plan, s, tasks, cap, idx, top, detailed):
    return _SectionRenderer(plan, s, tasks, cap, idx, top, detailed).run()


def resource_svg(plan):
    cap = caps(plan)

    def render(detailed):
        y = 7
        fragments = []
        for i, (section, ts) in enumerate(sections(plan)):
            if not ts:
                continue
            frag, y = draw_section(plan, section, ts, cap, i, y, detailed)
            fragments.append(frag)
        return "".join(fragments), y

    overview, sh = render(False)
    detail, dh = render(True)
    return (
        svg_root(WIDTH, sh, "执行泳道")
        + f'<g id="overview-rows" data-height="{sh}">'
        + overview
        + f'</g><g id="expanded-rows" data-height="{dh}" style="display:none">'
        + detail
        + "</g></svg>"
    )
