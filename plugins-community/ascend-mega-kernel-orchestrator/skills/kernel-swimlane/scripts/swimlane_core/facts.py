# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Analyze the declared schedule without proposing or changing its execution order."""

from collections import defaultdict
from fractions import Fraction

from .trace import CORE
from .timebase import number


CATEGORIES = {
    "MAD": "Compute",
    "VF": "Compute",
    "SCALAR": "Compute",
    "MTE1": "Transfer",
    "MTE2": "Transfer",
    "MTE3": "Transfer",
    "FIXP": "Transfer",
}
WAIT_CATEGORIES = {
    "data": "Data Wait",
    "barrier": "Barrier Wait",
    "buffer": "Buffer Wait",
    "resource": "Resource Wait",
}


def union(spans):
    result = []
    for start, end in sorted(spans):
        if start >= end:
            continue
        if result and start <= result[-1][1]:
            result[-1][1] = max(end, result[-1][1])
        else:
            result.append([start, end])
    return result


def duration(spans):
    return sum((end - start for start, end in spans), Fraction())


def overlap(a, b):
    i = j = 0
    total = 0
    while i < len(a) and j < len(b):
        left, right = a[i], b[j]
        total += max(0, min(left[1], right[1]) - max(left[0], right[0]))
        if left[1] <= right[1]:
            i += 1
        else:
            j += 1
    return total


def uncovered(window, spans):
    cursor, stop = window
    result = []
    for left, right in union(spans):
        if cursor < left:
            result.append([cursor, left])
        cursor = max(cursor, right)
    if cursor < stop:
        result.append([cursor, stop])
    return result


def statistics(rows, window, exact, gaps=False):
    active = union((entry["start"], entry["end"]) for entry in rows)
    busy = duration(active)
    length = window[1] - window[0]
    internal = []
    starts, ends = defaultdict(list), defaultdict(list)
    if gaps and len(active) > 1:
        for row in rows:
            starts[row["start"]].append(row["id"])
            ends[row["end"]].append(row["id"])
    for (_, left), (right, _) in zip(active, active[1:] if gaps else ()):
        previous = ends[left]
        following = starts[right]
        internal.append(
            dict(
                start=left,
                end=right,
                duration=right - left,
                previous=previous,
                following=following,
            )
        )
    result = dict(
        service_intervals=active,
        denominator=length,
        internal_gaps=internal if gaps else [],
        longest_internal_gap=max((g["duration"] for g in internal), default=0),
        first_service=active[0][0] if active else None,
        last_service=active[-1][1] if active else None,
    )
    if exact:
        result.update(
            busy=busy,
            busy_ratio=busy / length if length else None,
            outside_service=length - busy,
            leading_gap=active[0][0] - window[0] if active else None,
            trailing_gap=window[1] - active[-1][1] if active else None,
        )
    else:
        result["logical_span_union"] = busy
    return result


def event_rows(model):
    for eid, item in model.events.items():
        event = item["record"]
        engine, kind = item["engine"], event["kind"]
        category = CATEGORIES.get(engine, "Unknown") if kind == "service" else kind
        if kind == "wait":
            category = WAIT_CATEGORIES.get(
                event.get("wait_kind", event.get("wait_type")), "Unknown"
            )
        signals = event.get("wait_for", [])
        yield dict(
            id=eid,
            core=item["core"],
            task=item["task"],
            instance=item["instance"],
            engine=engine,
            resource=item["resource"],
            start=item["start"],
            end=item["end"],
            kind=kind,
            category=category,
            evidence=(event.get("cost") or {}).get("evidence", "unknown"),
            wait_for=[signals] if isinstance(signals, str) else signals,
        )
    for key, item in model.records.items():
        if not (isinstance(key, tuple) and key[0] == "coarse"):
            continue
        yield dict(
            id=item["task"],
            core=item["core"],
            task=item["task"],
            engine="CORE",
            resource=item["resource"],
            start=item["start"],
            end=item["end"],
            kind="coarse",
            category="Unknown",
            evidence="unknown",
            wait_for=[],
        )


def longest_declared_path(model):
    """Sum durations along declared edges only. Never infer physical stalls."""
    scores, predecessor = {}, {}
    children = model.adjacent
    for key in model.order:
        item = model.records[key]
        weight = item["end"] - item["start"]
        scores[key] = scores.get(key, 0) + weight
        for child in sorted(children[key], key=str):
            if child not in scores or scores[key] > scores[child]:
                scores[child], predecessor[child] = scores[key], key
    if not scores:
        return dict(duration=0, ids=[], tasks=[])
    cursor = max(scores, key=scores.get)
    score, ids, tasks = scores[cursor], [], []
    while cursor is not None:
        item = model.records[cursor]
        if "record" in item:
            ids.append(item["record"]["id"])
            tasks.append(item["task"])
        cursor = predecessor.get(cursor)
    return dict(
        duration=score,
        ids=list(reversed(ids)),
        tasks=list(dict.fromkeys(reversed(tasks))),
        scope="declared dependency graph; excludes inferred resource edges",
    )


def gap_links(model):
    """Index declared links. Elapsed time alone never establishes an edge."""
    incoming = defaultdict(list)
    links = list(model.plan.get("event_dependencies", []))
    links.extend((model.plan.get("schedule_contract") or {}).get("local_orders", []))
    for edge in links:
        incoming[edge["dst"]].append(edge["src"])
    return incoming


def _predecessors_at_end(gap, incoming, model):
    at_end = {}
    for following in gap["following"]:
        for key in incoming.get(following, ()):
            if model.events[key]["end"] == gap["end"]:
                at_end[key] = None
    return at_end


def _cross_core_sources(at_end, model, core):
    publishers = {}
    for key in at_end:
        waiting = model.events[key]["record"].get("wait_for") or [key]
        for other in [waiting] if isinstance(waiting, str) else waiting:
            if model.events[other]["core"] != core:
                publishers[other] = None
    return publishers


def attach_gap_facts(gaps, incoming, model, core):
    for gap in gaps:
        at_end = _predecessors_at_end(gap, incoming, model)

        publishers = _cross_core_sources(at_end, model, core)

        gap["predecessors_at_end"] = list(at_end)
        gap["cross_core_sources"] = list(publishers)


def _unit_intervals(cores, measured, unit):
    intervals = []
    for core in measured:
        if core.startswith(unit):
            intervals.extend(cores[core]["service_intervals"])
    return union(intervals)


class _Analysis:
    def __init__(self, model):
        self.model = model
        self.plan = self.model.plan
        self.window = [0, max((b[1] for b in self.model.bounds.values()), default=0)]
        self.exact = self.plan["clock"] != "logical"
        self.rows = list(event_rows(self.model))
        self.incoming = gap_links(self.model)
        self.by_core = defaultdict(list)
        for row in self.rows:
            self.by_core[row["core"]].append(row)
        self.cores = {}
        self.all_cores = {
            c for members in self.plan["groups"].values() for c in members
        }
        self.capacities = self.plan.get("presentation", {}).get("capacity", {})
        self.idle = (
            self.plan.get("coverage", {}).get("known_idle", {})
            if isinstance(self.plan.get("coverage"), dict)
            else {}
        )
        if not isinstance(self.idle, dict):
            raise ValueError(
                "coverage.known_idle: expected a map from cores to intervals"
            )
        for core in self.idle:
            if not CORE.fullmatch(core) or (
                core[:3] in self.capacities
                and int(core[3:]) >= self.capacities[core[:3]]
            ):
                raise ValueError(
                    f"coverage.known_idle.{core}: invalid core for declared capacity"
                )
        self.all_cores.update(self.idle)
        self.measured = []
        self.stats = {}
        self.coverage = {}

    def run(self):
        for core in sorted(self.all_cores, key=lambda c: (c[:3], int(c[3:]))):
            self.analyze_core(core)
        self.summarize()
        self.coverage = dict(
            declared=self.plan.get("coverage"),
            event_cores=self.measured,
            counts={
                unit: sum(c.startswith(unit) for c in self.measured)
                for unit in ("AIC", "AIV")
            },
            capacity=self.capacities,
            unused_units=self.plan.get("presentation", {}).get("unused_units", []),
            uncovered_platform_cores={
                unit: count - sum(c.startswith(unit) for c in self.measured)
                for unit, count in self.capacities.items()
            },
            coarse_only_cores=[
                c
                for c, self.stats in self.cores.items()
                if self.stats["coverage"] == "coarse"
            ],
        )
        return dict(
            version=3,
            id=self.plan["id"],
            revision=self.plan["revision"],
            clock=self.plan["clock"],
            reference_frequency_mhz=self.plan.get("reference_frequency_mhz"),
            scenario=self.plan.get("scenario"),
            scope=self.plan.get("scope", "declared participants only"),
            coverage=self.coverage,
            window=self.window,
            unit={"estimated_cycles": "cycle", "estimated_us": "µs", "logical": "tick"}[
                self.plan["clock"]
            ],
            cores=self.cores,
            events=self.rows,
            summary=self.stats,
            transfer_coverage=self.plan.get("transfer_coverage", []),
            limits=[
                *self.model.warnings,
                "Published edges and waits explain modeled readiness only.",
                "Busy is a service-interval union; no effective MFU or MBU is inferred.",
                "Platform cores without events have unknown coverage.",
            ],
        )

    def analyze_core(self, core):
        items = self.by_core[core]
        service = [row for row in items if row["kind"] == "service"]
        waits = [row for row in items if row["kind"] == "wait"]
        summary = statistics(service, self.window, self.exact, gaps=True)
        attach_gap_facts(summary["internal_gaps"], self.incoming, self.model, core)
        grouped = defaultdict(list)
        for item in service:
            grouped[item["engine"]].append(item)
        engines = {}
        for engine, work in grouped.items():
            info = statistics(work, self.window, self.exact, gaps=True)
            info.update(
                event_ids=[row["id"] for row in work],
                evidence=sorted({row["evidence"] for row in work}),
            )
            engines[engine] = info
        coarse = []
        for t in self.model.tasks.values():
            instances = t.get("instances", [])
            if core in self.model.members(t) and not any(
                i["core"] == core for i in instances
            ):
                coarse.append(self.model.bounds[t["id"]])
        unexpanded = union(coarse)

        summary.update(
            engines=engines,
            waits=waits,
            coverage="events"
            if any(r["kind"] != "coarse" for r in items)
            else ("coarse" if items else "uncovered"),
            unexpanded_task_intervals=unexpanded,
            non_service_interpretation="unknown unless declared or evidenced by a dependency",
            coarse_intervals=union(
                (r["start"], r["end"]) for r in items if r["kind"] == "coarse"
            ),
        )
        self.idle_coverage(core, summary, items, service)
        self.cores[core] = summary

    def idle_coverage(self, core, summary, items, service):
        declared_idle = []
        for span in self.idle.get(core, []):
            if not isinstance(span, list) or len(span) != 2:
                raise ValueError(f"coverage.known_idle.{core}: expected [start, end]")
            left, right = [number(v, f"coverage.known_idle.{core}") for v in span]
            declared = [(left, right)]
            scheduled = union((r["start"], r["end"]) for r in items)
            if not 0 <= left < right <= self.window[1] or overlap(declared, scheduled):
                raise ValueError(
                    f"coverage.known_idle.{core}: invalid range or overlaps scheduled work"
                )
            declared_idle.append((left, right))
        summary["known_idle_intervals"] = union(declared_idle)
        known_state = [(r["start"], r["end"]) for r in items if r["kind"] != "coarse"]
        summary["unknown_intervals"] = uncovered(
            self.window, [*known_state, *declared_idle]
        )
        if declared_idle and not items:
            summary["coverage"] = "declared_idle"
        if not service:
            for key in ("busy", "busy_ratio", "outside_service", "logical_span_union"):
                summary.pop(key, None)

    def summarize(self):
        self.measured = [
            c
            for c in self.cores
            if any(row["kind"] != "coarse" for row in self.by_core[c])
        ]
        c_union = _unit_intervals(self.cores, self.measured, "AIC")
        v_union = _unit_intervals(self.cores, self.measured, "AIV")

        chain = longest_declared_path(self.model)
        tails = {
            core: self.cores[core]["last_service"]
            for core in self.measured
            if self.cores[core]["last_service"] is not None
        }
        starts = [self.cores[core]["first_service"] for core in tails]
        self.stats = dict(
            critical_chain=chain,  # Existing export key for the declared path.
            actual_span=self.window[1] - self.window[0],
            cube_vector_overlap=overlap(c_union, v_union),
            first_service=min(starts, default=None),
            last_service=max(tails.values(), default=None),
            last_service_by_core=tails,
            last_service_by_unit={
                unit: max(
                    (value for core, value in tails.items() if core.startswith(unit)),
                    default=None,
                )
                for unit in ("AIC", "AIV")
            },
        )


def analyze(model):
    return _Analysis(model).run()


def analyze_legacy(plan, warnings):
    end = max(
        (
            number(t["start"], t["id"]) + number(t["duration"], t["id"])
            for t in plan["tasks"]
        ),
        default=0,
    )
    by_core = defaultdict(list)
    for t in plan["tasks"]:
        start = number(t["start"], t["id"])
        for c in plan["groups"].get(t["group"], []):
            by_core[c].append((start, start + number(t["duration"], t["id"])))
    return dict(
        version=2,
        id=plan["id"],
        revision=plan.get("revision"),
        clock=plan["clock"],
        reference_frequency_mhz=None,
        scope="legacy coarse reservations",
        coverage=dict(
            capacity=plan.get("presentation", {}).get("capacity", {}), event_cores=[]
        ),
        window=[0, end],
        cores={
            k: {"coverage": "coarse", "coarse_intervals": union(v), "engines": {}}
            for k, v in by_core.items()
        },
        limits=[
            *warnings,
            "No per-engine events; reservations cannot establish hardware busy.",
        ],
    )


def flatten(model):
    out = {}
    for t in model.tasks.values():
        out[t["id"]] = dict(
            level="task",
            record={k: v for k, v in t.items() if k != "instances"},
            members=model.members(t),
        )
        for i in t.get("instances", []):
            out[i["id"]] = dict(
                level="instance",
                record={k: v for k, v in i.items() if k != "events"},
            )
            for e in i["events"]:
                out[e["id"]] = dict(level="event", record=e, core=i["core"])
    return out


def edges(p):
    return {
        (e["src"], e["dst"], e["type"], e.get("mode", ""), e["reason"])
        for e in p["dependencies"] + p.get("event_dependencies", [])
    }


def _changes(b, a):
    added, removed = sorted(b.keys() - a.keys()), sorted(a.keys() - b.keys())
    changed = {}
    for key in sorted(a.keys() & b.keys()):
        if a[key] == b[key]:
            continue
        moved = (
            a[key]["level"] == "instance"
            and a[key]["record"]["core"] != b[key]["record"]["core"]
            if b[key]["level"] == "instance"
            else False
        )
        if (
            a[key]["level"] != b[key]["level"]
            or a[key].get("core") != b[key].get("core")
            or moved
        ):
            raise ValueError(
                f"{key}: changed identity or physical core; use a new ID and derived_from"
            )
        changed[key] = dict(before=a[key], after=b[key])
    lineage = {
        key: b[key]["record"]["derived_from"]
        for key in added
        if "derived_from" in b[key]["record"]
    }
    return added, removed, changed, lineage


def compare(before, after):
    left, right = before.plan, after.plan
    if (
        left["id"] != right["id"]
        or left["clock"] != right["clock"]
        or left["revision"] == right["revision"]
    ):
        raise ValueError(
            "compare: expected the same template/clock with distinct revisions"
        )
    if any(
        left.get(k) != right.get(k) for k in ("reference_frequency_mhz", "scenario")
    ):
        raise ValueError("compare: expected the same reference frequency and scenario")

    a, b = flatten(before), flatten(after)
    added, removed, changed, lineage = _changes(b, a)

    a_edges, b_edges = edges(left), edges(right)
    result = dict(
        id=left["id"],
        before=left["revision"],
        after=right["revision"],
        clock=left["clock"],
        reference_frequency_mhz=left.get("reference_frequency_mhz"),
        added=added,
        removed=removed,
        changed=changed,
        lineage=lineage,
        dependencies_added=sorted(b_edges - a_edges),
        dependencies_removed=sorted(a_edges - b_edges),
    )
    if left.get("tiling_plan") != right.get("tiling_plan"):
        from .segment_tiling import compare_tiling

        changes = compare_tiling(left.get("tiling_plan"), right.get("tiling_plan"))
        if changes:
            result["tiling_changes"] = changes
    return result
