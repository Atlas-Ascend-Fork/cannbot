# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Render a validated template as an offline DAG, grouped timeline and linked report."""

from collections import defaultdict
from html import escape
import json
import re
from math import ceil
from pathlib import Path
from string import Template
from unicodedata import east_asian_width


def h(value):
    if isinstance(value, (list, dict)):
        value = json.dumps(value, ensure_ascii=False)
    return escape(str(value), quote=True)


def units(text):
    return sum(2 if east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def shorten(text, budget):
    if units(text) <= budget:
        return text
    used = 0
    out = []
    for ch in text:
        used += units(ch)
        if used + 2 > budget:
            break
        out.append(ch)
    return "".join(out) + "…"


def ink(color):
    rgb = [int(color[slice(i, i + 2)], 16) / 255 for i in (1, 3, 5)]
    lin = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in rgb]
    luminance = sum(v * w for v, w in zip(lin, (0.2126, 0.7152, 0.0722)))
    return "#fff" if luminance < 0.179 else "#101b1f"


def svg_root(width, height, label):
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="group" aria-label="{h(label)}" '
        'font-family="Microsoft YaHei UI,system-ui,sans-serif" fill="#253f48">'
    )


def txt(x, y, label, size=13, extra=""):
    return f'<text x="{x:g}" y="{y:g}" font-size="{size}" {extra}>{h(label)}</text>'


def core_summary(cores):
    by_type = defaultdict(list)
    for core in cores:
        by_type[core[:3]].append(int(core[3:]))
    parts = []
    for kind, values in sorted(by_type.items()):
        ranges = []
        for value in sorted(values):
            if ranges and value == ranges[-1][-1] + 1:
                ranges[-1][1] = value
            else:
                ranges.append([value, value])
        ids = ", ".join(str(a) if a == b else f"{a}–{b}" for a, b in ranges)
        parts.append(f"{kind} {ids}")
    return " · ".join(parts)


def dag_svg(plan):
    from .dag_layout import render_dag

    return render_dag(plan, svg_root, txt, h, ink, shorten)


def task_name(plan, task):
    return (
        task.get("label")
        or " + ".join(plan["ops"][k]["label"] for k in task["ops"])
        or task["id"]
    )


def operation_name(spec):
    if "op_type" in spec:
        role = spec.get("role", "")
        short = isinstance(role, str) and re.fullmatch(r"[A-Z][A-Z0-9]{0,3}", role)
        return spec["op_type"] + (f" · {role}" if short else "")
    return spec["label"]


def tensor_signature(spec):
    shape = spec.get("shape")
    dims = "[" + ", ".join(map(str, shape)) + "]" if shape is not None else "shape 未知"
    return f"{dims} · {spec.get('dtype') or 'dtype 未知'}"


def _task_batches(plan):
    batches = defaultdict(list)
    for t in plan["tasks"]:
        # Roles do not establish physical identity. Fold physical records only.
        g = t["group"]
        unit = (
            tuple(sorted({c[:3] for c in plan["groups"][g]}))
            if g in plan["groups"]
            else ("role", g)
        )
        key = (
            unit,
            t["phase"],
            t["start"],
            t["duration"],
            tuple(t["ops"]),
            task_name(plan, t),
            t.get("displayLabel"),
            t.get("caption"),
            t.get("syncScope"),
        )
        batches[key].append(t)
    return batches


def _work_signatures(ts):
    signatures = set()
    for t in ts:
        work = t.get("work")
        if not isinstance(work, dict):
            signatures.add(())
            continue

        pairs = []
        for k, v in work.items():
            end = work.get(k[:-6] + "_end_exclusive")
            if (
                k.endswith("_first")
                and isinstance(v, (int, float))
                and isinstance(end, (int, float))
            ):
                pairs.append((k, end - v))
        spans = tuple(sorted(pairs))

        signatures.add(spans)
    return signatures


def compact_tasks(plan):
    """Fold identical timed work across disjoint physical groups; retain every member ID."""
    batches = _task_batches(plan)

    groups = {}
    summaries = []
    for i, ts in enumerate(batches.values()):
        first = ts[0]
        if first["group"] in plan["groups"]:
            cores = set(c for t in ts for c in plan["groups"][t["group"]])
            members = sorted(cores, key=lambda c: (c[:3], int(c[3:])))
            group = core_summary(members)
            groups[group] = members
        else:
            group = first["group"]
        signatures = _work_signatures(ts)

        varied_work = (
            len(
                {
                    json.dumps(t.get("work"), ensure_ascii=False, sort_keys=True)
                    for t in ts
                }
            )
            > 1
        )
        summaries.append(
            dict(
                first,
                group=group,
                id=f"batch{i}",
                member_ids=[t["id"] for t in ts],
                work_note="范围长度不等"
                if len(signatures) > 1
                else ("分片明细不同" if varied_work else ""),
            )
        )
    return dict(plan, groups=groups, tasks=summaries)


def schedule_svg(plan):
    from .physical_lanes import resource_svg

    return resource_svg(plan)


def render_views(plan, warnings, *, bundle=False):
    dag = dag_svg(plan)
    schedule = schedule_svg(plan)
    raw = json.dumps(plan, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    # JSON is embedded in HTML raw-text context (not an HTML attribute).
    raw = raw.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    notes = list(dict.fromkeys([*plan.get("unknowns", []), *warnings]))
    notes_html = ""
    if notes:
        notes_html = (
            '<details class="notes"><summary>待核实项（'
            + str(len(notes))
            + "）</summary><ul>"
            + "".join(f"<li>{h(s)}</li>" for s in notes)
            + "</ul></details>"
        )
    clock = (
        "估算时间 · µs"
        if plan["clock"] == "estimated_us"
        else "逻辑时序 · 条宽仅表示计划排布"
    )
    shell = Template(
        (
            Path(__file__).resolve().parents[2] / "assets" / "viewer" / "legacy.html"
        ).read_text(encoding="utf-8")
    )
    view = plan.get("presentation", {})
    intro = "".join(
        f'<p class="meta">{h(view[k])}</p>' for k in ("spec", "summary") if view.get(k)
    )
    backlink = '<nav><a href="../index.html">← 模板选择</a></nav>' if bundle else ""
    caption = f'<p class="meta">{h(view["caption"])}</p>' if view.get("caption") else ""
    html = shell.substitute(
        backlink=backlink,
        intro=intro,
        caption=caption,
        title=h(plan["title"]),
        when=h(plan["when"]),
        clock=clock,
        dag=dag,
        schedule=schedule,
        design=raw,
        notes=notes_html,
        dag_min=str(ceil(int(dag.split('width="', 1)[1].split('"')[0]) * 0.8)),
    )
    return dag, schedule, html
