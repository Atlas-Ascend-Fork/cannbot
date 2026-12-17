# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Chrome Trace Event output from validated v3 boundaries."""

from collections import defaultdict
from .timebase import flow_point, freq, json_number, perfetto_duration, trace_us


class _EventTrace:
    def __init__(self, model):
        self.model = model
        self.plan = self.model.plan
        self.clock = self.plan["clock"]
        self.reference = (
            freq(self.plan["reference_frequency_mhz"], "reference")
            if self.clock == "estimated_cycles"
            else None
        )
        self.rows = [
            (key, item) for key, item in self.model.records.items() if "core" in item
        ]
        cores = sorted(
            {item["core"] for _, item in self.rows}, key=lambda c: (c[:3], int(c[3:]))
        )
        self.pids = {c: i + 1 for i, c in enumerate(cores)}
        self.meta = [
            dict(
                ph="M",
                name="process_name",
                pid=pid,
                tid=0,
                args=dict(name=self.model.roles.get(core, core)),
            )
            for core, pid in self.pids.items()
        ]
        self.tracks, self.track_ends, self.locations = {}, defaultdict(list), {}
        self.events = []

    @staticmethod
    def metadata(args, e, task):
        fields = (
            "buffer",
            "version",
            "region",
            "tile",
            "wave",
            "route",
            "bytes",
            "shape",
            "dtype",
            "layout",
            "wait_for",
            "derived_from",
            "model_core",
            "model_args",
            "model_engine",
            "model_category",
            "model_reference",
            "model_group",
        )
        args.update({k: e[k] for k in fields if k in e})

        for field in ("tile", "wave"):
            if field in task:
                args.setdefault(field, task[field])

    def run(self):
        for key, item in sorted(
            self.rows, key=lambda pair: (pair[1]["start"], str(pair[0]))
        ):
            self.add_event(key, item)
        self.flows()
        self.events.sort(
            key=lambda e: (e["ts"], {"X": 0, "i": 0, "s": 1, "f": 2}[e["ph"]], e["tid"])
        )
        return dict(
            traceEvents=self.meta + self.events,
            otherData=dict(
                id=self.plan["id"],
                revision=self.plan["revision"],
                clock=self.clock,
                scenario=self.plan.get("scenario"),
                reference_frequency_mhz=self.plan.get("reference_frequency_mhz"),
                axis="logical ticks displayed as µs"
                if self.clock == "logical"
                else "Chrome Trace Event µs",
            ),
        )

    def add_event(self, key, item):
        e = item["record"]
        core, engine = item["core"], item["engine"]
        is_event = key in self.model.events
        kind = e["kind"] if is_event else "coarse"
        partition = (core, engine, item["resource"], kind)
        ends = self.track_ends[partition]
        track = next(
            (i for i, end in enumerate(ends) if end <= item["start"]), len(ends)
        )
        if track == len(ends):
            ends.append(item["end"])
        else:
            ends[track] = item["end"]
        track_key = (*partition, track)
        pid = self.pids[core]
        if track_key not in self.tracks:
            self.add_track(track_key, pid, item, is_event, kind)
        tid = self.tracks[track_key]
        start, end = (
            trace_us(item[attr], self.clock, self.reference)
            for attr in ("start", "end")
        )
        self.locations[key] = (pid, tid, start, end)
        task = self.model.tasks[item["task"]]
        cost = e.get("cost") or {}
        args = self.event_args(key, item, is_event, kind, cost, task)
        name = e["operation"] if is_event else task["label"]
        duration = perfetto_duration(start, end)
        if duration != end - start:
            args.update(
                original_duration_us=json_number(end - start),
                perfetto_boundary_adjusted=True,
            )
        event = dict(
            ph="X",
            name=name,
            cat=f"design.{kind}",
            pid=pid,
            tid=tid,
            ts=json_number(start),
            dur=json_number(duration),
            args=args,
        )
        if start == end:
            event["ph"], event["s"] = "i", "t"
            event.pop("dur")
        self.events.append(event)

    def add_track(self, track_key, pid, item, is_event, kind):
        engine, track = item["engine"], track_key[-1]
        self.tracks[track_key] = len(self.tracks) + 1
        channel = (
            item["resource"][-1]
            if item["resource"][0] == "engine"
            else (item["resource"][1] if item["resource"][0] == "explicit" else "")
        )
        labels = (
            engine,
            channel,
            kind if kind != "service" else "",
            str(track + 1) if track else "",
        )
        title = " · ".join(filter(None, labels)) if is_event else "整核 · 引擎未展开"

        self.meta.append(
            dict(
                ph="M",
                name="thread_name",
                pid=pid,
                tid=self.tracks[track_key],
                args=dict(name=title),
            )
        )

    def event_args(self, key, item, is_event, kind, cost, task):
        e = item["record"]
        core, engine = item["core"], item["engine"]
        args = dict(
            core=core,
            clock=self.clock,
            template_id=self.plan["id"],
            revision=self.plan["revision"],
            task_id=task["id"],
            ops=task["ops"],
            engine=engine,
            kind=kind,
            original_engine=e.get("engine"),
            design_start=e["start"],
            design_duration=e["duration"],
            design_end=json_number(item["end"]),
            cost=cost,
            evidence=cost.get("evidence", "unknown"),
        )
        if is_event:
            self.event_details(args, key, item)
        if self.clock == "estimated_cycles":
            args.update(
                start_cycles=e["start"],
                duration_cycles=e["duration"],
                reference_frequency_mhz=self.plan["reference_frequency_mhz"],
            )
        self.metadata(args, e, task)
        return args

    def event_details(self, args, key, item):
        cost = args["cost"]
        event_ops = item["operations"]
        args.update(
            event_id=key,
            instance_id=item["instance"],
            cost_id=cost.get("cost_id"),
            reference=f"{self.plan['id']}/{self.plan['revision']}/{key}",
            event_ops=list(event_ops),
        )
        if len(event_ops) == 1:
            (operation_id,) = event_ops
            args.update(
                operation_id=operation_id,
                operation_ref=f"{self.plan['id']}/{self.plan['revision']}/{operation_id}",
            )
            number = self.model.tiling_bindings.get((operation_id, key))
            if number is not None:
                binding = self.plan["tiling_plan"]["bindings"][number]
                profile = self.plan["tiling_plan"]["profiles"][binding["profile"]]
                args.update(
                    tiling_profile=binding["profile"],
                    allocation_ids=profile["allocations"],
                )
                if "valid_shape" in binding:
                    args["valid_shape"] = binding["valid_shape"]

    def flows(self):
        for fid, (src, dst, edge) in enumerate(self.model.trace_links, 1):
            pid, tid, start, end = self.locations[src]
            pid2, tid2, start2, end2 = self.locations[dst]
            send = flow_point(start, end, departure=True)
            receive = flow_point(start2, end2, departure=False)
            if edge["type"] == "wait_for":
                receive = max(send, flow_point(start2, end2, departure=True))
            args = dict(
                src=edge["src"],
                dst=edge["dst"],
                type=edge["type"],
                mode=edge.get("mode"),
                source_event=src if isinstance(src, str) else None,
                destination_event=dst if isinstance(dst, str) else None,
            )
            common = dict(
                cat="design.dependency", name=edge["reason"], id=fid, args=args
            )
            self.events.append(
                dict(common, ph="s", pid=pid, tid=tid, ts=json_number(send))
            )
            self.events.append(
                dict(
                    common, ph="f", pid=pid2, tid=tid2, ts=json_number(receive), bp="e"
                )
            )


def make_event_trace(model):
    return _EventTrace(model).run()
