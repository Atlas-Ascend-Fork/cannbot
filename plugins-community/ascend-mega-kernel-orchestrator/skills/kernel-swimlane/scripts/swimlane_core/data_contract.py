# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Check independent consumer scope and publication proofs for a v3 template."""

from collections import defaultdict


from .schema import array, mapping, names
from .trace import field_text
from .validation_error import ScheduleError


def contract_of(plan):
    if "schedule_contract" not in plan:
        return None
    value = plan["schedule_contract"]
    if (
        not isinstance(value, dict)
        or type(value.get("version")) is not int
        or value["version"] != 1
    ):
        raise ScheduleError(
            "CONTRACT_VERSION",
            "schedule_contract.version must be 1",
            location="schedule_contract.version",
            repair="Use schedule_contract.version=1 for strict checking.",
        )
    return value


def declarations(contract, key):
    path = "schedule_contract." + key
    for index, entry in enumerate(array(contract.get(key, []), path)):
        location = f"{path}[{index}]"
        yield mapping(entry, location), location


def owner(model, event):
    task = model.tasks[model.events[event]["task"]]
    return task.get("owner", task["id"])


def _local_pair(model, src, dst, objs, location):
    a, b = model.events[src], model.events[dst]
    if a["core"] != b["core"] or owner(model, src) != owner(model, dst):
        raise ScheduleError(
            "LOCAL_ORDER_SCOPE",
            f"{src} -> {dst}: local order requires one core and owner",
            objects=objs,
            location=location,
            witness=dict(source_core=a["core"], consumer_core=b["core"]),
            repair="Use a publish/release dependency for a cross-owner handoff.",
        )
    return a, b


def local_edges(model):
    contract = contract_of(model.plan)
    if contract is None:
        return
    seen = set()
    from .owner_contract import owner_intervals

    intervals = None
    for row, location in declarations(contract, "local_orders"):
        src, dst = (field_text(row, key, location) for key in ("src", "dst"))
        objs = dict(source_event=src, consumer_event=dst)
        invalid = src not in model.events or dst not in model.events
        if invalid or src == dst or (src, dst) in seen:
            raise ScheduleError(
                "LOCAL_ORDER_ENDPOINT",
                f"{src} -> {dst}: invalid local order",
                objects=objs,
                location=location,
                repair="Name two distinct event IDs once.",
            )
        seen.add((src, dst))
        a, b = _local_pair(model, src, dst, objs, location)

        if intervals is None:
            intervals = owner_intervals(model)
        if not any(
            left <= a["end"] <= b["start"] <= right
            for left, right in intervals.get((owner(model, src), a["core"]), ())
        ):
            raise ScheduleError(
                "LOCAL_ORDER_HOLD",
                f"{src} -> {dst}: local order lacks one continuous hold",
                objects=objs,
                location=location,
                witness=dict(
                    core=a["core"], source_end=a["end"], consumer_start=b["start"]
                ),
                repair="Declare actual hold continuity or an explicit publication across the reacquisition.",
            )
        # A named wait completes after receipt; preserve its end node in the combined cycle check.
        start = ("wait_end", src)
        model.graph.append(
            (start if start in model.records else src, dst, "local_order")
        )


def event_operations(model, event):
    return set(model.events[event]["operations"])


class _PublicationProof:
    def __init__(self, model, emit):
        self.model = model
        self.emit = emit
        self.contract = contract_of(self.model.plan)
        self.publications, self.alternate = defaultdict(list), defaultdict(list)
        self.declared, self.domains = {}, {}
        self.covered = set()
        self.atomic = set()
        self.complete_domains = set()
        self.incoming = defaultdict(list)
        self.visibility = {}
        self.dag = {}
        self.producers = {}
        self.obligations = set()
        self.scope = (
            self.contract.get("coverage") if self.contract is not None else None
        )

    @staticmethod
    def parts_for(row, location):
        return tuple(names(row.get("parts"), location + ".parts", required=True))

    def run(self):
        if self.contract is None:
            return
        self.index_contract()
        self.index_fused()
        self.index_events()
        self.index_domains()
        self.link_consumers()
        check_actual_reads(
            self.model,
            self.obligations,
            self.domains,
            self.declared,
            self.complete_domains,
            self.scope,
            self.emit,
        )

        for idx in dict.fromkeys([*self.domains, *self.declared]):
            self.check_use(idx)

    def index_contract(self):
        self.dag = {item["op"]: item for item in self.model.plan["dag"]}
        self.producers = {
            tensor: op for op, item in self.dag.items() for tensor in item["outputs"]
        }

        for op, item in self.dag.items():
            self.obligations.update(
                (op, t) for t in item["inputs"] if t in self.producers
            )

        if self.scope is not None and self.scope not in ("complete", "partial"):
            raise ScheduleError(
                "CONTRACT_COVERAGE",
                "schedule_contract.coverage must be complete or partial",
                location="schedule_contract.coverage",
            )
        if self.scope == "partial":
            self.emit(
                "PARTIAL_CONTRACT",
                "warning",
                "Candidate declares partial scheduling coverage",
                location="schedule_contract.coverage",
                repair="Supply independent coverage of the remaining schedule.",
            )

    def key_for(self, row, location, producer=False):
        op, tensor, version = (
            field_text(row, key, location) for key in ("op", "tensor", "version")
        )
        field = "outputs" if producer else "inputs"
        if op not in self.dag or tensor not in self.dag[op][field]:
            raise ScheduleError(
                "DAG_TENSOR_REFERENCE",
                f"{op}: {tensor} is not in its DAG {field}",
                objects=dict(op=op, tensor=tensor, version=version),
                location=location,
                repair="Reference the operation and tensor at the declared DAG interface.",
            )
        return op, tensor, version

    def event_for(self, row, location, op):
        event = field_text(row, "event", location)
        if event not in self.model.events or op not in event_operations(
            self.model, event
        ):
            raise ScheduleError(
                "EVENT_OP_ATTRIBUTION",
                f"{event}: cannot establish attribution to {op}",
                objects=dict(op=op, event=event),
                location=location,
                repair="Use the actual endpoint with event.op_id or event.ops in a fused task.",
            )
        return event

    def index_fused(self):
        for row, location in declarations(self.contract, "fused_values"):
            producer = field_text(row, "producer", location)
            consumer = field_text(row, "consumer", location)
            tensor = field_text(row, "tensor", location)
            version, part = (field_text(row, k, location) for k in ("version", "part"))
            event = self.event_for(row, location, consumer)
            bad_pair = (
                self.producers.get(tensor) != producer
                or (consumer, tensor) not in self.obligations
            )
            if (
                bad_pair
                or producer not in event_operations(self.model, event)
                or self.model.events[event]["record"]["kind"] != "service"
            ):
                raise ScheduleError(
                    "FUSED_VALUE_SCOPE",
                    f"{event}: {tensor} is not an explicitly attributed fused service value",
                    objects=dict(
                        event=event, producer=producer, consumer=consumer, tensor=tensor
                    ),
                    location=location,
                    repair="Use two explicit operation IDs in one indivisible service or declare a handoff.",
                )
            self.atomic.add((producer, consumer, tensor, version, part, event))

    def index_events(self):
        for row, location in declarations(self.contract, "publications"):
            op, tensor, version = self.key_for(row, location, producer=True)
            event = self.event_for(row, location, op)
            part = field_text(row, "part", location)
            item = (op, tensor, version, part)
            if any(e == event for e, _ in self.publications[item]):
                raise ScheduleError(
                    "DUPLICATE_PUBLICATION",
                    f"{event}: duplicate publication {tensor}/{version}/{part}",
                    objects=dict(op=op, tensor=tensor, event=event),
                    location=location,
                )
            self.publications[item].append((event, location))
            self.alternate[op, tensor, part].append((version, event))

        for row, location in declarations(self.contract, "consumptions"):
            key = self.key_for(row, location)
            event = self.event_for(row, location, key[0])
            idx = (*key, event)
            if idx in self.declared:
                raise ScheduleError(
                    "DUPLICATE_CONSUMPTION",
                    f"{event}: duplicate consumer row",
                    objects=dict(op=key[0], tensor=key[1], event=event),
                    location=location,
                )
            self.declared[idx] = (self.parts_for(row, location), location)

    def index_domains(self):
        for row, location in declarations(self.contract, "consumption_domains"):
            key = self.key_for(row, location)
            if key in self.covered:
                raise ScheduleError(
                    "DUPLICATE_DOMAIN",
                    f"{key}: duplicate consumer domain",
                    location=location,
                )
            self.covered.add(key)
            coverage = row.get("coverage", "complete")
            if coverage not in ("complete", "partial"):
                raise ScheduleError(
                    "DOMAIN_COVERAGE",
                    f"{location}: expected complete or partial coverage",
                    objects=dict(op=key[0], tensor=key[1], version=key[2]),
                    location=location,
                )
            entries = array(row.get("consumers"), location + ".consumers")
            if (
                row.get("coverage") == "complete"
                or self.scope == "complete"
                and coverage != "partial"
            ):
                self.complete_domains.add(key)
            if not entries or coverage == "partial":
                self.emit(
                    "PARTIAL_CONSUMER_DOMAIN",
                    "warning",
                    "Consumer demand scope is incomplete",
                    objects=dict(op=key[0], tensor=key[1], version=key[2]),
                    location=location,
                    repair="Enumerate every consumer tile and its required parts independently of publications.",
                )
            for index, value in enumerate(entries):
                path = f"{location}.consumers[{index}]"
                entry = mapping(value, path)
                event = self.event_for(entry, path, key[0])
                idx = (*key, event)
                if idx in self.domains:
                    raise ScheduleError(
                        "DUPLICATE_DOMAIN_EVENT",
                        f"{event}: duplicate domain consumer",
                        location=path,
                    )
                self.domains[idx] = (
                    self.parts_for(entry, path),
                    path,
                    entry.get("tile"),
                )

    def link_consumers(self):
        self.model.contract_links = []
        known_pairs = {(op, tensor) for op, tensor, _ in self.covered}
        for op, tensor in sorted(self.obligations - known_pairs):
            self.emit(
                "DAG_INPUT_UNCOVERED",
                "error" if self.scope == "complete" else "warning",
                "Internal DAG input has no independent consumer domain",
                objects=dict(op=op, tensor=tensor, producer=self.producers[tensor]),
                location=f"dag.{op}.inputs",
                repair="Declare the required fragments and first-use events for all consumer tiles.",
            )

        for source, target, kind in self.model.graph:
            if kind in (
                "hierarchy",
                "data",
                "publish",
                "join",
                "release_data",
                "wait_for_data",
                "local_order",
            ):
                self.incoming[target].append(source)

    def visible_before(self, event):
        if event in self.visibility:
            return self.visibility[event]
        seen, pending = set(), list(self.incoming.get(event, ()))
        while pending:
            prior = pending.pop()
            if prior not in seen:
                seen.add(prior)
                pending.extend(self.incoming.get(prior, ()))
        self.visibility[event] = seen
        return seen

    def effective_end(self, event):
        node = ("wait_end", event)
        return self.model.records.get(node, self.model.events[event])["end"]

    def check_use(self, idx):
        op, tensor, version, event = idx
        row = self.model.events[event]
        data = row["record"]
        actual = self.declared.get(idx)
        domain = self.domains.get(idx)
        task = self.model.tasks[row["task"]]
        location = domain[1] if domain else actual[1]
        required = domain[0] if domain else actual[0]
        tile = (
            domain[2]
            if domain and domain[2] is not None
            else data.get("tile", task.get("tile"))
        )
        objects = dict(
            op=op, tensor=tensor, version=version, consumer_event=event, task=task["id"]
        )
        witness = dict(
            core=row["core"], tile=tile, first_use=row["start"], parts=list(required)
        )
        context = (idx, objects, location, witness)
        self.check_domain(context, data, domain, actual, required)
        if not domain and tensor in self.producers:
            self.check_version(context)
        producer = self.producers.get(tensor)
        if producer is None:
            return  # Public inputs exist before the modeled call.
        before = self.visible_before(event)
        for part in required:
            self.check_part(context, part, producer, before)

    def check_domain(self, context, data, domain, actual, required):
        idx, objects, location, witness = context
        op, tensor, version, event = idx
        row = self.model.events[event]
        task = self.model.tasks[row["task"]]
        if domain and domain[2] is not None:
            declared_tile = data.get("tile", task.get("tile"))
            if declared_tile is not None and declared_tile != domain[2]:
                self.emit(
                    "CONSUMER_TILE_MISMATCH",
                    "error",
                    "Consumer domain tile differs from the event tile",
                    objects=objects,
                    location=location,
                    witness=dict(witness, event_tile=declared_tile),
                    repair="Bind each domain entry to its actual tile first-use event.",
                )
        if domain and not actual:
            self.emit(
                "CONSUMPTION_MISSING",
                "error" if idx[:3] in self.complete_domains else "warning",
                "Required consumer tile has no first-use record",
                objects=objects,
                location=location,
                witness=witness,
                repair="Record the first use and all required parts from the independent domain.",
            )
        elif domain and set(required) != set(actual[0]):
            self.emit(
                "CONSUMPTION_PARTS_MISMATCH",
                "error",
                "First-use parts differ from the independent demand",
                objects=objects,
                location=actual[1],
                witness=dict(witness, declared_parts=list(actual[0])),
                repair="Reconcile the independent tile requirements and first-use record.",
            )

    def check_version(self, context):
        idx, objects, location, witness = context
        op, tensor, version, event = idx
        versions = [
            v for op2, t, v, e in self.domains if (op2, t, e) == (op, tensor, event)
        ]
        if versions:
            self.emit(
                "CONSUMER_VERSION_MISMATCH",
                "error",
                "First use names a different version from its domain",
                objects=objects,
                location=location,
                witness=dict(witness, domain_versions=versions),
                repair="Use the consumer's exact version or revise its explicit domain.",
            )
        else:
            self.emit(
                "CONSUMER_EVENT_OUTSIDE_DOMAIN",
                "error" if idx[:3] in self.complete_domains else "warning",
                "First use is missing from its independent demand scope",
                objects=objects,
                location=location,
                witness=witness,
                repair="Declare this required first use in the independent consumer domain.",
            )

    def check_part(self, context, part, producer, before):
        idx, objects, location, witness = context
        op, tensor, version, event = idx
        row = self.model.events[event]
        actual = self.declared.get(idx)
        domain = self.domains.get(idx)
        target = dict(objects, producer=producer, part=part)
        if (producer, op, tensor, version, part, event) in self.atomic:
            return
        candidates = self.publications[producer, tensor, version, part]
        available = [
            (src, loc)
            for src, loc in candidates
            if self.effective_end(src) <= row["start"]
        ]
        valid = [src for src, _ in available if src in before]
        detail = dict(
            witness,
            publication_events=[src for src, _ in candidates],
            publications=[
                {
                    "event": src,
                    "end": self.effective_end(src),
                    "core": self.model.events[src]["core"],
                }
                for src, _ in candidates
            ],
        )
        if valid:
            if actual and domain and part in actual[0]:
                src = max(valid, key=lambda eid: (self.effective_end(eid), eid))
                self.model.contract_links.append(
                    dict(
                        src=src,
                        dst=event,
                        type="publish",
                        reason=f"{tensor}/{version}/{part}",
                    )
                )
            return
        self.missing_part(context, target, detail, before, candidates, available)

    def missing_part(self, context, target, detail, before, candidates, available):
        idx, objects, location, witness = context
        op, tensor, version, event = idx
        producer, part = target["producer"], target["part"]
        wrong = [
            (v, src)
            for v, src in self.alternate[producer, tensor, part]
            if v != version and src in before
        ]
        if wrong:
            self.emit(
                "PUBLICATION_VERSION_MISMATCH",
                "error",
                "Causal path carries a different version",
                objects=target,
                location=location,
                witness=dict(detail, other_versions=wrong),
                repair="Publish and bind the required version along the consumer's actual causal path.",
            )
        elif candidates and not available:
            self.emit(
                "PUBLICATION_AFTER_FIRST_USE",
                "error",
                "Every declared publication follows the first use",
                objects=target,
                location=location,
                witness=detail,
                repair="Delay only the actual first use or publish the missing fragment earlier.",
            )
        else:
            severity = (
                "error"
                if not available and idx[:3] in self.complete_domains
                else "warning"
            )
            self.emit(
                "PUBLICATION_PATH_MISSING" if available else "PUBLICATION_MISSING",
                severity,
                "No proven visibility path from a matching publication"
                if available
                else "Required part lacks a publication",
                objects=target,
                location=location,
                witness=detail,
                repair="Provide the matching release/publication and a causal path to the first use.",
            )


def proof_views(model, emit):
    return _PublicationProof(model, emit).run()


class _ReadChecks:
    def __init__(self, model, obligations, domains, declared, complete, scope, emit):
        self.model = model
        self.obligations = obligations
        self.domains = domains
        self.declared = declared
        self.complete = complete
        self.scope = scope
        self.emit = emit
        self.by_op_tensor = defaultdict(list)
        for key in dict.fromkeys([*self.domains, *self.declared]):
            self.by_op_tensor[key[:2]].append(key)
        self.consumers = defaultdict(set)
        for op, tensor in self.obligations:
            self.consumers[tensor].add(op)

    def run(self):
        for eid, item in self.model.events.items():
            self.check_event(eid, item)

    def versioned(self, text):
        if text in self.consumers:
            return text, None
        for sep in ("@", "/"):
            tensor, separator, version = text.rpartition(sep)
            if separator and tensor in self.consumers and version:
                return tensor, version
        return None, None

    def tile_of(self, item):
        return item["record"].get("tile", self.model.tasks[item["task"]].get("tile"))

    def same_consumer(self, item, target):
        first_tile, second_tile = self.tile_of(item), self.tile_of(target)
        return item["core"] == target["core"] and (
            item["instance"] == target["instance"]
            or first_tile is not None
            and first_tile == second_tile
        )

    def check_event(self, eid, item):
        event = item["record"]
        reads = {self.versioned(read) for read in event.get("reads", [])}
        writes = {self.versioned(write)[0] for write in event.get("writes", [])}
        operand = event.get("tensor_id")
        known = isinstance(operand, str) and operand in self.consumers
        if event["kind"] == "service" and known and operand not in writes:
            reads.add(
                (
                    operand,
                    event.get("version")
                    if isinstance(event.get("version"), str)
                    else None,
                )
            )
        if not any(tensor for tensor, _ in reads):
            return
        assigned = event_operations(self.model, eid)
        possible = set(self.model.tasks[item["task"]]["ops"])
        for tensor, version in sorted(reads, key=lambda r: (r[0] or "", r[1] or "")):
            if tensor is None:
                continue
            ops = self.consumers[tensor] & (assigned or possible)
            if not assigned and ops:
                self.emit(
                    "READ_ATTRIBUTION_UNKNOWN",
                    "warning",
                    "An annotated tensor read lacks definite operation attribution",
                    objects=dict(event=eid, tensor=tensor, candidates=sorted(ops)),
                    location=f"{eid}.op_id",
                    repair="Identify which fused operation reads the tensor at this event.",
                )
                continue
            if version is None and isinstance(event.get("version"), str):
                version = event["version"]
            for op in sorted(ops):
                self.check_consumer(eid, item, op, tensor, version)

    def check_consumer(self, eid, item, op, tensor, version):
        event = item["record"]
        candidates, matching = self.matches(item, event, op, tensor, version)
        objects = dict(op=op, tensor=tensor, event=eid, version=version)
        where = f"{eid}.reads" if "reads" in event else f"{eid}.tensor_id"
        witness = dict(
            core=item["core"],
            tile=self.tile_of(item),
            actual_start=item["start"],
            part=event.get("part"),
        )
        if matching:
            self.check_start(matching, item, objects, where, witness)
            return
        if not matching and candidates and version is not None:
            self.emit(
                "EVENT_READ_VERSION_MISMATCH",
                "error",
                "Annotated read uses a version outside its consumer declaration",
                objects=objects,
                location=where,
                witness=dict(
                    witness,
                    expected_versions=sorted({key[2] for key in candidates}),
                ),
                repair="Correct the event version or declare the real demand for the additional version.",
            )
        elif not matching:
            self.emit(
                "ACTUAL_READ_OUTSIDE_DOMAIN",
                "error"
                if self.scope == "complete"
                or any(
                    key[:3] in self.complete for key in self.by_op_tensor[op, tensor]
                )
                else "warning",
                "Annotated read is outside the independently declared consumer scope",
                objects=objects,
                location=where,
                witness=witness,
                repair="Add the actual event to the independent consumer domain with its required fragments.",
            )

    def matches(self, item, event, op, tensor, version):
        candidates = [
            key
            for key in self.by_op_tensor[op, tensor]
            if self.same_consumer(item, self.model.events[key[3]])
        ]
        part = event.get("part")
        if isinstance(part, str):
            candidates = [
                key
                for key in candidates
                if part in (self.domains.get(key) or self.declared[key])[0]
            ]
        matching = [key for key in candidates if version is None or key[2] == version]
        return candidates, matching

    def check_start(self, matching, item, objects, where, witness):
        earliest = min(
            matching,
            key=lambda key: (self.model.events[key[3]]["start"], key[3]),
        )
        anchor = earliest[3]
        start = self.model.events[anchor]["start"]
        if item["start"] < start:
            self.emit(
                "FIRST_USE_NOT_EARLIEST",
                "error",
                "An earlier annotated read precedes the declared first use",
                objects=dict(objects, declared_event=anchor),
                location=where,
                witness=dict(witness, declared_start=start),
                repair="Anchor the required publication to the real earlier read, or move that read.",
            )


def check_actual_reads(model, obligations, domains, declared, complete, scope, emit):
    """Ensure a later declared first use cannot hide an earlier annotated read."""
    return _ReadChecks(
        model, obligations, domains, declared, complete, scope, emit
    ).run()
