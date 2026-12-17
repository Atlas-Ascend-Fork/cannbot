# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Bounded, read-only queries on validated v3 plans, in the plan's own clock."""

from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .plan import dumped, expand, read_plan
from .facts import compare, duration, union
from .validate import check_input
from .timebase import number


VIEWS = (
    "summary",
    "events",
    "event",
    "gaps",
    "dependencies",
    "resource",
    "tensor",
    "buffer",
    "diff",
)


def add_arguments(parser):
    parser.add_argument("plan", type=Path)
    parser.add_argument("view", choices=VIEWS, nargs="?", default="summary")
    parser.add_argument("selector", nargs="?", help="object ID or second plan for diff")
    parser.add_argument("--template", help="template ID in a bundle")
    parser.add_argument("--core", help="events, gaps or resource")
    parser.add_argument("--engine", help="normalized engine for events or resource")
    parser.add_argument("--kind", help="event kind for events")
    parser.add_argument("--op", help="operation ID for events")
    parser.add_argument("--start", help="inclusive left boundary in the plan clock")
    parser.add_argument("--end", help="exclusive right boundary in the plan clock")
    parser.add_argument("--window", metavar="LEFT:RIGHT", help="events or gaps")
    parser.add_argument("--sort", choices=["duration"], help="longest gaps first")
    parser.add_argument("--depth", type=int, help="dependency hops, default 1")
    parser.add_argument(
        "--direction",
        choices=["in", "out", "both"],
        help="dependency direction, default both",
    )
    parser.add_argument("--limit", type=int, default=8)
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--max-bytes", type=int, default=4096, help="UTF-8 page budget")


def _window_options(args):
    start, end = args.start, args.end
    if args.window is not None:
        if start is not None or end is not None:
            raise ValueError("choose --window or --start/--end")
        start, _, end = args.window.partition(":")
        if not start or not end or ":" in end:
            raise ValueError("expected --window LEFT:RIGHT")
    try:
        left = number(Decimal(start), "start") if start is not None else 0
        right = number(Decimal(end), "end") if end is not None else None
    except InvalidOperation:
        raise ValueError("expected decimal --start and --end") from None
    if right is not None and left >= right:
        raise ValueError("expected --start < --end")
    return left, right


def _options(args):
    if args.view in ("event", "dependencies", "tensor", "buffer", "diff"):
        if args.selector is None:
            raise ValueError(f"{args.view} requires an ID or a second plan for diff")
    elif args.view != "resource" and args.selector is not None:
        raise ValueError(f"{args.view} does not take an ID")
    if not 1 <= args.limit <= 100 or args.offset < 0:
        raise ValueError("expected --limit 1..100 and --offset >= 0")
    if not 512 <= args.max_bytes <= 65536:
        raise ValueError("expected --max-bytes 512..65536")
    allowed = {
        "core": ("events", "gaps", "resource"),
        "engine": ("events", "resource"),
        "kind": ("events",),
        "op": ("events",),
        "window": ("events", "gaps"),
        "sort": ("gaps",),
        "depth": ("dependencies",),
        "direction": ("dependencies",),
        "start": ("events", "gaps"),
        "end": ("events", "gaps"),
    }
    for key, views in allowed.items():
        if getattr(args, key) is not None and args.view not in views:
            raise ValueError(f"--{key} is only valid for {', '.join(views)}")
    if args.depth is not None and not 1 <= args.depth <= 8:
        raise ValueError("expected --depth 1..8")
    return _window_options(args)


def _load(path, template):
    checked = check_input(read_plan(path), expand)
    for item in checked:
        if item.status == "invalid":
            issue = next(d for d in item.diagnostics if d["severity"] == "error")
            raise ValueError(f"{issue['code']}: {issue['message'][:240]}")
        if item.version != 3:
            raise ValueError("query requires a v3 plan")
    if template is not None:
        checked = [c for c in checked if c.template == template]
        if not checked:
            raise ValueError(f"unknown template: {template}")
    return checked


def _page(args, header, rows):
    # Keep rows atomic. A truncated ID, time, or part list would change its meaning.
    rows = list(rows)
    page = dict(view=args.view, **header, total=len(rows), offset=args.offset)
    shown = rows[slice(args.offset, args.offset + args.limit)]
    while True:
        cursor = args.offset + len(shown)
        page.update(rows=shown, next_offset=cursor if cursor < len(rows) else None)
        if len(dumped(page).encode("utf-8")) <= args.max_bytes:
            return page
        if len(shown) <= 1:
            raise ValueError(
                "query row exceeds --max-bytes; increase the budget or narrow the query"
            )
        shown.pop()


def _header(item):
    analysis = item.analysis
    return dict(
        template=item.template,
        revision=item.revision,
        status=item.status,
        clock=analysis["clock"],
        unit=analysis["unit"],
        reference_frequency_mhz=analysis.get("reference_frequency_mhz"),
        scenario=analysis.get("scenario"),
    )


def _summary(item):
    model, analysis = item.model, item.analysis
    events = [e["record"] for e in model.events.values()]
    costs = [e.get("cost") or {} for e in events if e["kind"] == "service"]
    sources = Counter(c.get("source", "unknown") for c in costs)
    return dict(
        **_header(item),
        window=analysis["window"],
        view_coverage=analysis["view_coverage"],
        event_cores=analysis["coverage"]["counts"],
        capacity=analysis["coverage"]["capacity"],
        coarse_only_cores=len(analysis["coverage"]["coarse_only_cores"]),
        operations=len(model.plan["ops"]),
        tasks=len(model.tasks),
        events=len(events),
        kinds=Counter(e["kind"] for e in events),
        service_evidence=item.timing_evidence["service_evidence"],
        timing_evidence=item.timing_evidence,
        service_sources=dict(list(sources.items())[:8]),
        omitted_sources=max(len(sources) - 8, 0),
        diagnostics=Counter(d["severity"] for d in item.diagnostics),
    )


def _overlaps(start, end, window):
    left, right = window
    return (start >= left if start == end else end > left) and (
        right is None or start < right
    )


def _pick(record, *keys):
    return {k: record[k] for k in keys if k in record}


def _lane(resource):
    if resource[0] == "explicit":
        return "explicit/" + resource[1]
    _, core, engine, channel = resource
    return f"{core}/{engine}" + (f"/{channel}" if channel else "")


def _event(item, detail=False):
    record = item["record"]
    row = dict(
        **_pick(record, "id", "kind", "operation", "wait_kind", "tensor_id", "tile"),
        **_pick(item, "core", "engine", "start", "end"),
        ops=item["operations"],
    )
    if row["kind"] == "service":
        row["evidence"] = (record.get("cost") or {}).get("evidence", "unknown")
    if detail:
        row.update(
            **_pick(item, "task", "instance"),
            **_pick(
                record,
                "wait_for",
                "visibility",
                "route",
                "bytes",
                "version",
                "reads",
                "writes",
                "region",
                "buffer",
                "cost",
                "work_signature",
            ),
            resource=_lane(item["resource"]),
            duration=item["end"] - item["start"],
        )
    return row


def _events(model, args, window):
    for item in sorted(
        model.events.values(), key=lambda e: (e["start"], e["record"]["id"])
    ):
        if args.core and args.core != item["core"]:
            continue
        if args.engine and args.engine != item["engine"]:
            continue
        if args.kind and args.kind != item["record"]["kind"]:
            continue
        if args.op and args.op not in item["operations"]:
            continue
        if _overlaps(item["start"], item["end"], window):
            yield _event(item)


def _gaps(analysis, args, window):
    for core, stats in analysis["cores"].items():
        if args.core and core != args.core:
            continue
        for gap in stats["internal_gaps"]:
            if _overlaps(gap["start"], gap["end"], window):
                yield dict(core=core, **gap)


def _resources(model, args):
    grouped = defaultdict(list)
    for item in model.events.values():
        if item["record"]["kind"] != "service":
            continue
        if args.core and item["core"] != args.core:
            continue
        if args.engine and item["engine"] != args.engine:
            continue
        lane = _lane(item["resource"])
        if args.selector is None or lane == args.selector:
            grouped[lane].append((item["start"], item["end"]))
    name = "logical_span_union" if model.plan["clock"] == "logical" else "service_union"
    for lane, spans in sorted(grouped.items()):
        intervals = union(spans)
        yield dict(
            resource=lane,
            events=len(spans),
            start=intervals[0][0],
            end=intervals[-1][1],
            **{name: duration(intervals)},
        )


def _links(model):
    contract = model.plan.get("schedule_contract", {})
    for edge in model.plan.get("event_dependencies", []):
        yield _pick(edge, "src", "dst", "type", "reason", "visibility")
    for edge in contract.get("local_orders", []):
        yield dict(src=edge["src"], dst=edge["dst"], type="local_order")
    for dst, item in model.events.items():
        record = item["record"]
        signals = record.get("wait_for", [])
        for src in [signals] if isinstance(signals, str) else signals:
            yield dict(src=src, dst=dst, type="wait_for", **_pick(record, "visibility"))


def _visit_node(index, start, node, hop, end, seen, pending):
    for edge in index[start, node]:
        yield dict(edge, hop=hop, direction="in" if start == "dst" else "out")
        other = edge[end]
        if other not in seen:
            seen.add(other)
            pending.append(((start, end), other))


def _walk(edges, key, depth, direction):
    # Follow each direction independently. A producer's other consumers
    # are not predecessors of the requested event.
    axes = (("dst", "src"), ("src", "dst"))
    if direction != "both":
        axes = axes[:1] if direction == "in" else axes[1:]
    index = defaultdict(list)
    for edge in edges:
        for start, _ in axes:
            index[start, edge[start]].append(edge)
    seen = {key}
    frontier = [(axis, key) for axis in axes]
    for hop in range(1, depth + 1):
        pending = []
        for (start, end), node in frontier:
            yield from _visit_node(index, start, node, hop, end, seen, pending)

        frontier = pending
        if not frontier:
            break


def _dependencies(model, key, depth, direction):
    if key in model.tasks:
        edges = (
            _pick(e, "src", "dst", "type", "mode", "reason", "visibility")
            for e in model.plan["dependencies"]
        )
        yield from _walk(edges, key, depth, direction)
        return
    if key not in model.events:
        raise ValueError(f"unknown task or event: {key}")
    for edge in _walk(_links(model), key, depth, direction):
        src, dst = model.events[edge["src"]], model.events[edge["dst"]]
        # A signal is required by wait completion, possibly after its start.
        boundary = "end" if edge["type"] == "wait_for" else "start"
        yield dict(
            **edge,
            src_core=src["core"],
            dst_core=dst["core"],
            src_end=src["end"],
            dst_boundary=boundary,
            dst_time=dst[boundary],
        )


def _tensor(model, key):
    plan = model.plan
    if key not in plan["tensors"]:
        raise ValueError(f"unknown tensor: {key}")
    yield dict(declaration="tensor", id=key, fields=plan["tensors"][key])
    for row in plan["dag"]:
        for side in ("inputs", "outputs"):
            if key in row[side]:
                yield dict(declaration="dag." + side, op=row["op"])
    for name in ("publications", "consumptions", "fused_values"):
        for row in plan.get("schedule_contract", {}).get(name, []):
            if row["tensor"] == key:
                yield dict(
                    declaration=name,
                    **_pick(
                        row,
                        "event",
                        "op",
                        "producer",
                        "consumer",
                        "version",
                        "part",
                        "parts",
                    ),
                )
    for eid, item in model.events.items():
        record = item["record"]
        access = {}
        for side in ("reads", "writes"):
            refs = [
                v for v in record.get(side, []) if v == key or v.startswith(key + "@")
            ]
            if refs:
                access[side] = refs
        if access or record.get("tensor_id") == key:
            yield dict(
                declaration="event", event=eid, **access, **_pick(record, "tensor_id")
            )


def _buffer(model, key):
    tiling = model.plan.get("tiling_plan") or {}
    alloc = tiling.get("allocations", {}).get(key)
    found = alloc is not None
    if alloc is not None:
        yield dict(declaration="allocation", id=key, fields=alloc)
        for pid, profile in tiling["profiles"].items():
            if key in profile["allocations"]:
                yield dict(declaration="profile", id=pid, role=profile["role"])
    for eid, item in model.events.items():
        record = item["record"]
        if "buffer" in record and str(record["buffer"]) == key:
            found = True
            yield dict(
                declaration="event",
                event=eid,
                core=item["core"],
                **_pick(record, "region", "version", "reads", "writes"),
            )
    if not found:
        raise ValueError(f"unknown buffer or allocation: {key}")


def _diff(delta):
    for change in ("added", "removed"):
        for key in delta[change]:
            yield dict(change=change, id=key)
    for key, change in delta["changed"].items():
        before, after = change["before"]["record"], change["after"]["record"]
        fields = sorted(
            k
            for k in before.keys() | after.keys()
            if k not in before or k not in after or before[k] != after[k]
        )
        if change["before"].get("members") != change["after"].get("members"):
            fields.append("members")
        yield dict(
            change="changed",
            id=key,
            fields=fields,
            before=_pick(before, "start", "duration"),
            after=_pick(after, "start", "duration"),
        )
    for kind in ("dependencies_added", "dependencies_removed"):
        for src, dst, edge, mode, reason in delta[kind]:
            yield dict(
                change=kind, src=src, dst=dst, type=edge, mode=mode, reason=reason
            )
    for section, changes in delta.get("tiling_changes", {}).items():
        if section in ("bindings", "pipelines"):
            yield dict(
                change="tiling",
                section=section,
                added=len(changes["added"]),
                removed=len(changes["removed"]),
            )
        elif section in ("coverage", "version"):
            yield dict(change="tiling", section=section, **changes)
        else:
            yield dict(change="tiling", section=section, entries=len(changes))


def run(args):
    window = _options(args)
    checked = _load(args.plan, args.template)
    if args.view == "summary":
        return _page(args, {}, map(_summary, checked))
    if len(checked) != 1:
        raise ValueError("select a template with --template ID")
    item = checked[0]
    model, key, header = item.model, args.selector, _header(item)
    if args.core and args.core not in item.analysis["cores"]:
        raise ValueError(f"unknown core: {args.core}")
    if args.view == "events":
        rows = _events(model, args, window)
    elif args.view == "event":
        if key not in model.events:
            raise ValueError(f"unknown event: {key}")
        rows = [_event(model.events[key], detail=True)]
    elif args.view == "gaps":
        header["scope"] = "internal gaps in per-core service union; cause unknown"
        rows = _gaps(item.analysis, args, window)
        if args.sort == "duration":
            rows = sorted(rows, key=lambda r: -r["duration"])
    elif args.view == "dependencies":
        header["scope"] = (
            "task declarations" if key in model.tasks else "event declarations"
        )
        rows = _dependencies(model, key, args.depth or 1, args.direction or "both")
    elif args.view == "resource":
        rows = _resources(model, args)
    elif args.view == "tensor":
        rows = _tensor(model, key)
    elif args.view == "buffer":
        rows = _buffer(model, key)
    elif args.view == "diff":
        other = _load(Path(key), item.template)[0]
        delta = compare(model, other.model)
        header.update(
            after=other.revision,
            after_status=other.status,
            scope="tasks, instances, events, declared edges and tiling",
        )
        rows = _diff(delta)
    else:
        raise ValueError(f"unknown query: {args.view}")
    return _page(args, header, rows)
