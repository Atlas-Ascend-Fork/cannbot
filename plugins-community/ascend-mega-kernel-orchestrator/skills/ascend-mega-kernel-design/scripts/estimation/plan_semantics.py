# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Validate producer semantics and account for declared storage routes."""

import json
import re
from collections import Counter, defaultdict

from .records import ENGINES, number
from .service_tiling import attached_diagnostics

IDENTITY = re.compile(r"[\w.-]+", re.UNICODE)
COLOR = re.compile(r"#[\da-fA-F]{6}")
MEMORY_ENGINES = {"MTE1", "MTE2", "MTE3", "FIXP"}
EXTERNAL = {"GM", "HBM"}
OP_TIMING_NOT_SEPARATE = "OP_TIMING_NOT_SEPARATE"


class DuplicatePlanKey(ValueError):
    """A plan object repeats a literal JSON key."""


def load_semantic_plan(path):
    return parse_plan(path.read_bytes())


def parse_plan(payload):
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise DuplicatePlanKey(f"原始 JSON 对象重复键 {key!r}")
            result[key] = value
        return result

    return json.loads(payload.decode("utf-8-sig"), object_pairs_hook=unique_object)


def _instance_charges(instance, template, seen):
    for event in instance.get("events", []):
        if event.get("kind") != "service" or "charge_id" not in event:
            continue
        charge = event["charge_id"]
        path = f"{template.get('id')}/{template.get('revision')}/{event.get('id')}"
        if not isinstance(charge, str) or not charge.strip():
            message = "charge_id must be a nonempty physical transaction ID"
        elif charge in seen:
            message = f"repeated physical charge {charge}, first used by {seen[charge]}"
        else:
            seen[charge] = path
            continue
        yield dict(
            level="error",
            code="SERVICE_CHARGE_INVALID",
            path=path,
            message=message,
        )


def charge_diagnostics(template):
    """Charge identities refer to transactions within a template, not prices."""
    seen = {}
    for task in template.get("tasks", []):
        for instance in task.get("instances", []):
            yield from _instance_charges(instance, template, seen)


def has_text(value):
    return isinstance(value, str) and bool(value.strip())


def _tiling_tables(plan, issue, references):
    for key, pool in plan["pools"].items():
        if not all(has_text(pool.get(k)) for k in ("level", "scope")):
            yield issue("TILING_POOL", f"pools.{key}", "缺少存储层级或作用域。")
    for key, row in plan["allocations"].items():
        if not references([row.get("pool")], plan["pools"]):
            yield issue("TILING_ALLOCATION", f"allocations.{key}", "存储池引用无效。")
    for key, row in plan["profiles"].items():
        levels = row.get("levels")
        if not has_text(row.get("role")) or not _valid_levels(levels):
            yield issue(
                "TILING_PROFILE", f"profiles.{key}", "需要角色和分层 tile 记录。"
            )
        if not references(row.get("allocations"), plan["allocations"]):
            yield issue(
                "TILING_ALLOCATION_REF", f"profiles.{key}", "存储分配引用无效。"
            )


def _tiling_bindings(template, plan, issue, references):
    tasks = {task["id"]: task for task in template.get("tasks", [])}
    missing = {(tid, op) for tid, task in tasks.items() for op in task.get("ops", [])}
    for i, row in enumerate(plan["bindings"]):
        path = f"bindings[{i}]"
        if not isinstance(row, dict) or not all(
            has_text(row.get(k)) for k in ("task", "op", "profile")
        ):
            yield issue("TILING_BINDING", path, "需要任务、运算和分块配置 ID。")
            continue
        tid, op = row["task"], row["op"]
        task = tasks.get(tid, {})
        if op not in task.get("ops", []) or row["profile"] not in plan["profiles"]:
            yield issue("TILING_BINDING_REF", path, "任务、运算或分块配置引用无效。")
            continue
        missing.discard((tid, op))
        cores = task.get(
            "members", template.get("groups", {}).get(task.get("group"), [])
        )
        if "cores" in row and (not row["cores"] or not references(row["cores"], cores)):
            yield issue("TILING_BINDING_CORE", path, "核 ID 未归属于该任务。")
        if "events" in row:
            events = {
                event["id"]
                for inst in task.get("instances", [])
                for event in inst.get("events", [])
            }
            if not row["events"] or not references(row["events"], events):
                yield issue("TILING_BINDING_EVENT", path, "事件 ID 未归属于该任务。")
    if plan.get("coverage") == "complete" and missing:
        yield issue(
            "TILING_COVERAGE_MISSING",
            "bindings",
            f"缺少任务与运算的绑定 {sorted(missing)}。",
        )


def _valid_levels(levels):
    if not isinstance(levels, list) or not levels:
        return False
    for level in levels:
        if not isinstance(level, dict) or not has_text(level.get("level")):
            return False
        tile = level.get("tile")
        if not isinstance(tile, dict) or not tile:
            return False
    return True


def tiling_reference_issues(template):
    """Check data consumed by service pricing. The designer assesses feasibility."""
    plan = template["tiling_plan"]
    prefix = f"{template.get('id', '?')}/{template.get('revision', '?')}/tiling_plan"

    def issue(code, path, message):
        return {
            "level": "error",
            "code": code,
            "path": f"{prefix}.{path}",
            "message": message,
        }

    def references(ids, table):
        return isinstance(ids, list) and all(
            has_text(key) and key in table for key in ids
        )

    if (
        not isinstance(plan, dict)
        or type(plan.get("version")) is not int
        or plan["version"] != 1
    ):
        yield issue("TILING_VERSION", "version", "需要 tiling_plan.version = 1。")
        return
    if plan.get("coverage") not in ("partial", "complete"):
        yield issue("TILING_COVERAGE", "coverage", "声明 partial 或 complete。")
    for field in ("pools", "allocations", "profiles"):
        rows = plan.get(field)
        if not isinstance(rows, dict) or not all(
            has_text(key) and isinstance(row, dict) for key, row in rows.items()
        ):
            yield issue("TILING_FORMAT", field, "需要以稳定 ID 为键的对象。")
            return
    if not isinstance(plan.get("bindings"), list):
        yield issue("TILING_FORMAT", "bindings", "需要任务与分块配置的绑定数组。")
        return
    yield from _tiling_tables(plan, issue, references)

    yield from _tiling_bindings(template, plan, issue, references)


def _template_diagnostics(messages, template, require_tiling, check_costs, strict):
    messages.extend(charge_diagnostics(template))
    tiling_issues = []
    if "tiling_plan" in template:
        tiling_issues = list(tiling_reference_issues(template))
        messages.extend(tiling_issues)
        tiling = template["tiling_plan"]
        if (
            require_tiling
            and isinstance(tiling, dict)
            and tiling.get("coverage") == "partial"
        ):
            messages.append(
                {
                    "level": "error",
                    "code": "TILING_COMPLETE_REQUIRED",
                    "path": f"{template.get('id', '?')}/{template.get('revision', '?')}/tiling_plan.coverage",
                    "message": "定稿要求 complete 覆盖，代表窗口可作为阶段性设计审阅。",
                }
            )
    elif require_tiling:
        messages.append(
            {
                "level": "error",
                "code": "TILING_CONTRACT_REQUIRED",
                "path": f"{template.get('id', '?')}/{template.get('revision', '?')}/tiling_plan",
                "message": "完整新设计需要提交定稿分块及任务绑定。",
            }
        )
    if check_costs and not tiling_issues:
        messages.extend(attached_diagnostics(template))
    enhanced = (
        strict
        or "transfer_coverage" in template
        or any("op_type" in spec for spec in template.get("ops", {}).values())
    )
    if enhanced:
        messages.extend(check_template(template, strict))


def plan_diagnostics(plan, strict=False, require_tiling=False, *, check_costs=True):
    messages = []
    if not isinstance(plan, dict):
        return [{"level": "error", "path": "$", "message": "计划须为 JSON 对象。"}]
    if plan.get("version") != 3:
        if strict or require_tiling:
            messages.append(
                {
                    "level": "error",
                    "path": "version",
                    "message": "完整新交付使用 version=3",
                }
            )
        return messages

    values = plan.get("templates", [plan])
    if (
        not isinstance(values, list)
        or not values
        or any(not isinstance(t, dict) for t in values)
    ):
        return [
            {
                "level": "error",
                "path": "templates",
                "message": "需要至少一个实际模板对象。",
            }
        ]
    if len({template.get("id") for template in values}) != len(values):
        messages.append(
            {"level": "error", "path": "templates", "message": "重复模板 ID"}
        )
    for template in values:
        _template_diagnostics(messages, template, require_tiling, check_costs, strict)

    return messages


def require_semantics(plan, strict=False, *, check_costs=True):
    messages = plan_diagnostics(plan, strict, check_costs=check_costs)
    errors = [
        f"{row['path']}: {row['message']}"
        for row in messages
        if row["level"] == "error"
    ]
    if errors:
        raise ValueError("；".join(errors))
    return messages


def _child_id(key, parent):
    local = key.removeprefix(parent + ".")
    return bool(local) and local != key and "." not in local


def _valid_route(route, status):
    if (
        not isinstance(route, list)
        or not route
        or not all(has_text(hop) for hop in route)
    ):
        return False
    if status in {"modeled", "direct"} or (status == "resident" and len(route) > 1):
        return len(route) >= 2 and len(set(route)) == len(route)
    return True


class _TemplateChecks:
    def __init__(self, template, strict):
        self.template = template
        self.strict = strict
        self.prefix = (
            f"{self.template.get('id', '?')}/{self.template.get('revision', '?')}"
        )
        self.diagnostics = []
        self.unknowns = [
            entry
            for entry in self.template.get("unknowns", [])
            if isinstance(entry, str)
        ]
        self.tensors, self.ops = (
            self.template.get("tensors", {}),
            self.template.get("ops", {}),
        )
        self.used_ids = set()
        self.op_tensors, self.consumers, self.producers, self.dag_ops = (
            defaultdict(set),
            defaultdict(set),
            {},
            set(),
        )
        self.external_reads, self.external_writes = set(), set()
        self.event_index, self.event_ops, self.task_ids, self.assigned = (
            {},
            {},
            set(),
            set(),
        )
        self.groups, self.roles = (
            self.template.get("groups", {}),
            self.template.get("roles", {}),
        )
        self.publishes, self.unassigned_publish_targets = (
            defaultdict(set),
            defaultdict(set),
        )
        self.route_counts, self.charges, self.entered, self.exited = (
            Counter(),
            {},
            set(),
            set(),
        )

    def run(self):
        self.check_nodes()
        self.check_dag()
        self.check_tasks()
        self.check_edges()
        self.check_transfers()
        return self.diagnostics

    def issue(self, path, message, may_be_unknown=False):
        ref = f"{self.prefix}/{path}"
        documented = may_be_unknown and any(
            entry.startswith(ref + ":") and entry.split(":", 1)[1].strip()
            for entry in self.unknowns
        )
        self.diagnostics.append(
            {
                "level": "warning" if documented else "error",
                "path": ref,
                "message": message,
            }
        )

    def untimed(self, path, ops, reason):
        self.diagnostics.append(
            {
                "level": "warning",
                "code": OP_TIMING_NOT_SEPARATE,
                "path": f"{self.prefix}/{path}",
                "operation_ids": sorted(ops),
                "message": reason,
            }
        )

    def claim(self, key, path, parent=None):
        if not isinstance(key, str) or not IDENTITY.fullmatch(key):
            self.issue(path, "需要无空格或斜杠的稳定 ID")
        elif parent and not _child_id(key, parent):
            self.issue(path, f"ID 必须在父级 {parent} 下增加一个本地段")
        elif key in self.used_ids:
            self.issue(path, f"重复使用稳定 ID {key}")
        else:
            self.used_ids.add(key)

    def check_nodes(self):
        if self.template.get("version") != 3 or not all(
            isinstance(self.template.get(key), str)
            and IDENTITY.fullmatch(self.template[key])
            for key in ("id", "revision")
        ):
            self.issue("identity", "需要稳定的模板 ID 和修订号")

        self.check_tensors()
        for key, op in self.ops.items():
            self.claim(key, f"ops.{key}")
            if not has_text(op.get("op_type")):
                self.issue(f"ops.{key}.op_type", "需要运算类型", not self.strict)
            if "role" in op and not has_text(op["role"]):
                self.issue(f"ops.{key}.role", "运算角色不能为空")
            if not isinstance(op.get("color"), str) or not COLOR.fullmatch(op["color"]):
                self.issue(f"ops.{key}.color", "需要 DAG 与泳道共用的 #RRGGBB")

    def check_tensors(self):
        for key, tensor in self.tensors.items():
            self.claim(key, f"tensors.{key}")
            path = f"tensors.{key}"
            for field in ("name", "dtype"):
                if not has_text(tensor.get(field)):
                    self.issue(f"{path}.{field}", f"缺少有效的张量 {field}", True)
            shape = tensor.get("shape")
            if not isinstance(shape, list):
                self.issue(
                    f"{path}.shape",
                    "需要有序维度数组，标量用 []，未知维度写入 unknowns",
                    True,
                )
            elif any(
                not (
                    (type(dim) is int and dim >= 0)
                    or (isinstance(dim, str) and dim.strip())
                )
                for dim in shape
            ):
                self.issue(f"{path}.shape", "维度须为非负整数或已说明的符号", True)
            if tensor.get("kind") not in {"input", "intermediate", "output"}:
                self.issue(f"{path}.kind", "需要 input、intermediate 或 output")

    def check_dag(self):
        for i, row in enumerate(self.template.get("dag", [])):
            op = row.get("op")
            path = f"dag[{i}]"
            if op not in self.ops or op in self.dag_ops:
                self.issue(path, f"未知或重复的计算 ID {op}")
                continue
            self.dag_ops.add(op)
            for direction in ("inputs", "outputs"):
                operands = row.get(direction, [])
                invalid = direction not in row or not isinstance(operands, list)
                missing_output = direction == "outputs" and not operands
                if self.strict and (invalid or missing_output):
                    self.issue(
                        f"{path}.{direction}",
                        f"{op} 必须明确列出直接{('输入' if direction == 'inputs' else '输出')}张量",
                    )
                    continue
                self.record_operands(operands, op, path, direction)
        for op in self.ops.keys() - self.dag_ops:
            self.issue(f"ops.{op}", "缺少对应的张量 DAG 节点")

    def record_operands(self, operands, op, path, direction):
        for tensor in operands:
            if tensor not in self.tensors:
                self.issue(f"{path}.{direction}", f"未知张量 {tensor}")
                continue
            self.op_tensors[op].add(tensor)
            previous = self.producers.get(tensor)
            if direction == "inputs":
                self.consumers[tensor].add(op)
            if direction == "outputs":
                if previous or self.tensors[tensor].get("kind") == "input":
                    self.issue(
                        f"{path}.outputs",
                        f"{tensor} 已有生产者或为输入，请使用新版本 ID",
                    )
                self.producers[tensor] = op
            if self.tensors[tensor].get("storage") in EXTERNAL:
                (
                    self.external_reads
                    if direction == "inputs"
                    else self.external_writes
                ).add((op, tensor))

    def check_tasks(self):
        for task in self.template.get("tasks", []):
            task_id = task.get("id")
            self.claim(task_id, f"tasks.{task_id}")
            self.task_ids.add(task_id)
            refs = task.get("ops")
            if not isinstance(refs, list) or any(
                not isinstance(op, str) or op not in self.ops for op in refs
            ):
                self.issue(
                    f"tasks.{task_id}.ops", "须显式列出全部已知 op ID，同步任务用 []"
                )
                refs = []
            if len(set(refs)) != len(refs):
                self.issue(f"tasks.{task_id}.ops", "任务内重复引用同一 op")
            self.assigned.update(refs)
            group = task.get("group")
            if group not in self.groups and group not in self.roles:
                self.issue(f"tasks.{task_id}.group", f"未知核组或逻辑角色 {group}")
            members, timed = set(), set()
            ambiguous = set()
            for instance in task.get("instances", []):
                self.check_instance(
                    instance, task_id, group, members, refs, timed, ambiguous
                )
            if (
                self.strict
                and len(refs) > 1
                and (missing := set(refs) - timed - ambiguous)
            ):
                self.untimed(
                    f"tasks.{task_id}.ops",
                    missing,
                    "共享占核内缺少已知的独立运算边界；请给出真实分段或保留未独立定时",
                )

        for op in self.ops.keys() - self.assigned:
            self.issue(f"ops.{op}", "没有任务引用该计算节点")

    def check_instance(self, instance, task_id, group, members, refs, timed, ambiguous):
        iid, core = instance.get("id"), instance.get("core")
        self.claim(iid, f"instances.{iid}", task_id)
        if core not in self.groups.get(group, []) or core in members:
            self.issue(
                f"instances.{iid}.core", "逐核实例须是任务核组内唯一的已知物理核"
            )
        members.add(core)
        self.record_events(instance, iid, refs, timed, ambiguous)

    def record_service_timing(self, event, key, owners, refs, timed, ambiguous):
        if len(owners) == 1 and timed_service(event):
            timed.update(owners)
        else:
            affected = owners or refs
            ambiguous.update(affected)
            self.untimed(
                f"events.{key}",
                affected,
                "融合服务未独立定时；保留原服务和依赖，不生成分摊时长",
            )

    def record_events(self, instance, iid, refs, timed, ambiguous):
        for event in instance.get("events", []):
            key = event.get("id")
            self.claim(key, f"events.{key}", iid)
            if self.strict:
                owners = operation_refs(event, refs, self.issue)
                if len(refs) > 1 and event.get("kind") == "service":
                    self.record_service_timing(
                        event, key, owners, refs, timed, ambiguous
                    )

            elif "op_id" in event and event["op_id"] not in refs:
                self.issue(f"events.{key}.op_id", "事件 op 需归属于其任务")
                owners = refs
            else:
                owners = [event["op_id"]] if "op_id" in event else refs
            self.event_ops[key] = set(owners)
            self.event_index[key] = (set(refs), event)

    def check_endpoints(self, field, refs):
        for i, edge in enumerate(self.template.get(field, [])):
            for endpoint in ("src", "dst"):
                if edge.get(endpoint) not in refs:
                    self.issue(
                        f"{field}[{i}].{endpoint}",
                        f"找不到引用 {edge.get(endpoint)}",
                    )

    def check_edges(self):
        for field, refs in (
            ("dependencies", self.task_ids),
            ("event_dependencies", self.event_index),
        ):
            self.check_endpoints(field, refs)

        for edge in self.template.get("event_dependencies", []):
            if edge.get("type") == "publish" and edge.get("dst") in self.event_index:
                target, source = edge["dst"], edge["src"]
                task_refs = self.event_index[target][0]
                self.publishes[source].update(
                    self.event_ops[target] if self.strict else task_refs
                )
                if self.strict and not self.event_ops[target]:
                    self.unassigned_publish_targets[source].update(task_refs)

    def check_transfers(self):
        coverage = self.template.get("transfer_coverage", [])
        if not isinstance(coverage, list):
            self.issue("transfer_coverage", "需要覆盖项数组")
            coverage = []
        for i, record in enumerate(coverage):
            self.check_transfer(i, record)
        for key, (_, event) in self.event_index.items():
            if "route" in event and event.get("charge_id", key) not in self.charges:
                self.issue(
                    f"events.{key}.route", "已声明搬运事件未记入 transfer_coverage"
                )
        for direction, missing in (
            ("读入", self.external_reads - self.entered),
            ("写回", self.external_writes - self.exited),
        ):
            for op, tensor in sorted(missing):
                self.issue(
                    f"transfer_coverage.{op}.{tensor}",
                    f"声明了外存{direction}，缺对应存储通路和覆盖状态",
                )

    def check_transfer(self, i, record):
        path = f"transfer_coverage[{i}]"
        if not isinstance(record, dict):
            self.issue(path, "需要对象")
            return
        op, tensor = record.get("op_id"), record.get("tensor_id")
        if tensor not in self.op_tensors.get(op, ()):
            self.issue(path, f"{op}/{tensor} 未在同一 DAG 边上")
        status, route, ids = (
            record.get("status"),
            record.get("route"),
            record.get("event_ids", []),
        )
        if status not in {"modeled", "resident", "direct", "unknown"}:
            self.issue(f"{path}.status", "需要 modeled、resident、direct 或 unknown")
            return
        if not _valid_route(route, status):
            self.issue(f"{path}.route", "给出有向的存储层级数组，驻留仅列所在存储")
            return
        if status == "resident" and (len(route) != 1 or route[0] in EXTERNAL):
            self.issue(f"{path}.route", "resident 只表示一处片上驻留")
        if not isinstance(ids, list) or not all(isinstance(key, str) for key in ids):
            self.issue(f"{path}.event_ids", "需要稳定事件 ID 数组")
            return
        self.check_route(record, op, tensor, status, ids, route, path)

    def check_route(self, record, op, tensor, status, ids, route, path):
        if "bytes" in record and (
            type(record["bytes"]) is not int or record["bytes"] < 0
        ):
            self.issue(f"{path}.bytes", "需要非负的净载荷字节数")
        if status in {"resident", "direct", "unknown"} and not (
            isinstance(record.get("reason"), str) and record["reason"].strip()
        ):
            self.issue(f"{path}.reason", f"{status} 需要说明证据、绕过原因或缺项")
        if status in {"resident", "unknown"} and ids:
            self.issue(f"{path}.event_ids", f"{status} 不应占用服务计价事件")
        if status == "modeled" and not ids:
            self.issue(f"{path}.event_ids", "已计搬运缺少服务事件")
        if status == "direct" and not ids and set(route) & EXTERNAL:
            self.issue(
                f"{path}.event_ids", "外存直达仍须关联实际搬运事件，证据缺失用 unknown"
            )
        self.record_external(op, tensor, ids, status, route)
        scope = record.get("scope")
        if scope is not None and (not isinstance(scope, str) or not scope.strip()):
            self.issue(f"{path}.scope", "分片范围须用非空字符串说明")
            return
        route_key = (op, tensor, tuple(route), scope)
        self.route_counts[route_key] += 1
        if self.route_counts[route_key] > 1:
            self.issue(path, "重复覆盖记录，分片使用不同 scope 或汇总到同一项")
        self.check_bytes(record, op, tensor, status, ids, route, path)

    def check_bytes(self, record, op, tensor, status, ids, route, path):
        total, all_bytes = 0, bool(ids)
        for key in ids:
            if key not in self.event_index:
                self.issue(f"{path}.event_ids", f"未知搬运事件 {key}")
                all_bytes = False
                continue
            refs, event = self.event_index[key]
            raw_engine = (
                str(event.get("engine", "")).removesuffix("_AIC").removesuffix("_AIV")
            )
            if (
                event.get("kind") != "service"
                or ENGINES.get(raw_engine.upper()) not in MEMORY_ENGINES
            ):
                self.issue(f"{path}.event_ids", f"{key} 不是搬运服务")
            self.check_owner(op, tensor, key, refs, status, path)
            if (
                event.get("tensor_id", tensor) != tensor
                or event.get("route", route) != route
            ):
                self.issue(f"{path}.event_ids", f"{key} 的张量或存储方向与记录冲突")
            charge = event.get("charge_id", key)
            if charge in self.charges:
                self.issue(
                    f"{path}.event_ids",
                    f"{key} 重复计费，首次登记于 {self.charges[charge]}",
                )
            self.charges[charge] = path
            if type(event.get("bytes")) is int:
                total += event["bytes"]
            else:
                all_bytes = False
        if all_bytes and "bytes" in record and record["bytes"] != total:
            self.issue(f"{path}.bytes", f"记录字节与所列事件不一致，事件共 {total} B")
        if status == "unknown":
            self.diagnostics.append(
                {
                    "level": "warning",
                    "path": f"{self.prefix}/{path}",
                    "message": f"{op}/{tensor} 搬运未建模。{record.get('reason', '')}",
                }
            )

    def record_external(self, op, tensor, ids, status, route):
        if ids or status == "unknown":
            if route[0] in EXTERNAL and (len(route) == 1 or route[-1] not in EXTERNAL):
                self.entered.add((op, tensor))
            if route[-1] in EXTERNAL and (len(route) == 1 or route[0] not in EXTERNAL):
                self.exited.add((op, tensor))

    def check_owner(self, op, tensor, key, refs, status, path):
        producer = self.producers.get(tensor)
        owners = self.event_ops[key]
        owns = op in owners
        direct = status == "direct" and producer in owners
        direct_to_consumer = (
            direct and op in self.consumers[tensor] and op in self.publishes[key]
        )

        if not owns and not direct_to_consumer:
            source_missing = not owners and op in refs
            unknown_source = (
                not owners and producer in refs and op in self.publishes[key]
            )
            unknown_target = (
                producer in owners and op in self.unassigned_publish_targets[key]
            )
            direct_missing = (
                status == "direct"
                and op in self.consumers[tensor]
                and (unknown_source or unknown_target)
            )

            if self.strict and (source_missing or direct_missing):
                self.untimed(
                    f"{path}.event_ids",
                    [op],
                    f"{key} 缺少 {op}/{tensor} 的独立搬运归属",
                )
            else:
                self.issue(f"{path}.event_ids", f"{key} 与 {op}/{tensor} 归属冲突")


def check_template(template, strict=False):
    return _TemplateChecks(template, strict).run()


def operation_refs(event, task_ops, issue):
    """Read the same v3 attribution fields used by the operation projection."""
    path = f"events.{event.get('id')}"
    if "op_id" in event and "ops" in event:
        issue(f"{path}.ops", "event.op_id 和 event.ops 只填写一个")
        return []
    if "op_id" not in event and "ops" not in event:
        return task_ops if len(task_ops) == 1 else []
    refs = [event["op_id"]] if "op_id" in event else event["ops"]
    invalid = not isinstance(refs, list) or not refs
    if (
        invalid
        or any(not isinstance(op, str) or op not in task_ops for op in refs)
        or len(refs) != len(set(refs))
    ):
        issue(
            f"{path}.{'op_id' if 'op_id' in event else 'ops'}",
            "事件归属必须列出所属任务内唯一且有效的 Operation ID",
        )
        return []
    return refs


def timed_service(event):
    try:
        number(event.get("start"), "event start")
        number(event.get("duration"), "event duration", positive=True)
    except ValueError:
        return False
    return True
