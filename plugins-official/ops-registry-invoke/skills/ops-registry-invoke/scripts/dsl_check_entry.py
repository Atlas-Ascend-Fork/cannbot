#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Check DSL entry points against the ACLNN contract and optional published plan."""

import argparse
import ast
import json
import re
from pathlib import Path

from dsl_common import GATE_ERRORS, emit, require


def argument_name(expr):
    # OpKit examples also use zero-arg x.flatten(). Reject arbitrary method chains.
    is_attr_call = isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute)
    is_zero_arg = is_attr_call and not expr.args and not expr.keywords
    if is_zero_arg and expr.func.attr == "flatten":
        expr = expr.func.value
    if not isinstance(expr, ast.Name):
        raise ValueError(f"expected a named host slot at line {expr.lineno}")
    return expr.id


def _collect_owner_hosts(owner, hosts, host_decorators):
    for fn in owner.body:
        if not isinstance(fn, ast.FunctionDef):
            continue
        for dec in fn.decorator_list:
            dec_node = dec.func if isinstance(dec, ast.Call) else dec
            if ast.unparse(dec_node) in host_decorators:
                hosts[owner.name, fn.name] = owner


def _collect_hosts(tree):
    hosts = {}
    host_decorators = {"cbd.host", "cannbotdsl.host", "host"}
    for owner in tree.body:
        if isinstance(owner, ast.ClassDef):
            _collect_owner_hosts(owner, hosts, host_decorators)
    return hosts


def _check_plan(tree, operator, plan):
    metadata = json.loads(plan.read_text(encoding="utf-8"))
    require(metadata.get("op_name") == operator, f"wrong operator in {plan}")
    # A null query in OpKit's plan means there is no runtime capacity lookup.
    # A nonempty query is necessary but the caller must also trace its use.
    if "platform_query" in metadata:
        require(
            metadata["platform_query"],
            f"{plan}: missing runtime platform query (DSL-E06)",
        )
    else:
        emit(
            "No platform_query field; inspect the generated launch expression manually."
        )
    # Only apply the vector rule to an exclusively AIV package. A mixed
    # kernel can legitimately use logical Cube blocks.
    kernel_dir = plan.resolve().parents[2] / "kernel"
    kinds = set()
    for file in kernel_dir.glob(f"*/{operator}/*.json"):
        kinds.add(json.loads(file.read_text(encoding="utf-8")).get("coreType"))
    if kinds == {"VectorCore"}:
        fields = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        require(
            "vector_core_num" in fields,
            f"{plan}: pure VectorCore launch requires vector_core_num (DSL-E06)",
        )


def _check_imports(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            modules = [node.module or ""]
        else:
            continue
        require(
            all(m.split(".")[0] != "torch_npu" for m in modules),
            f"import torch_npu in the JIT caller only (line {node.lineno})",
        )


def _decorated_entry(tree, operator):
    decorated = {"aot.export": [], "opkit.aclnn": []}
    for fn in tree.body:
        if not isinstance(fn, ast.FunctionDef):
            continue
        for decorator in fn.decorator_list:
            if not isinstance(decorator, ast.Call):
                continue
            key = ast.unparse(decorator.func)
            if key in decorated:
                require(
                    decorator.args
                    and isinstance(decorator.args[0], ast.Constant)
                    and decorator.args[0].value == operator,
                    f"expected @{key}({operator!r}) on {fn.name}",
                )
                decorated[key].append(fn)
    for key, functions in decorated.items():
        require(len(functions) == 1, f"expected one @{key}, found {len(functions)}")
    return decorated["opkit.aclnn"][0]


def _host_params(contract):
    lines = re.findall(
        r"^host-params:[ \t]*(.+)$", contract.read_text(encoding="utf-8"), re.M
    )
    require(len(lines) == 1, "expected one host-params line")
    slots = [n.strip() for n in lines[0].split(",")]
    require(
        len(set(slots)) == len(slots) and all(s.isidentifier() for s in slots),
        f"invalid host-params: {slots}",
    )
    return slots


def _check_host_calls(entry, hosts, owners, slots):
    checked_calls = set()
    checked_owners = set()
    for call in ast.walk(entry):
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
            continue
        obj = call.func.value
        if not isinstance(obj, ast.Call) or not isinstance(obj.func, ast.Name):
            continue
        if obj.func.id not in owners:
            continue
        method = call.func.attr
        require(
            (obj.func.id, method) in hosts and not obj.args and not obj.keywords,
            f"line {call.lineno}: expected a stateless @host call",
        )
        # OpKit also rejects custom construction when the call passes no arguments.
        for fn in hosts[obj.func.id, method].body:
            if isinstance(fn, ast.FunctionDef) and fn.name in {"__init__", "__new__"}:
                raise ValueError(
                    f"line {fn.lineno}: {obj.func.id} defines {fn.name}. "
                    "Use a stateless owner and specialize inside @host."
                )
        names = [argument_name(a) for a in call.args]
        require(
            not call.keywords and names == slots,
            f"line {call.lineno}: expected .{method}{slots}, got {ast.unparse(call)}",
        )
        checked_calls.add(id(call))
        checked_owners.add(id(obj.func))
    return checked_calls, checked_owners


def _check_references(entry, owners, host_methods, checked_calls, checked_owners):
    for node in ast.walk(entry):
        if (
            isinstance(node, ast.Name)
            and node.id in owners
            and id(node) not in checked_owners
        ):
            raise ValueError(
                f"line {node.lineno}: {node.id} must only be used in direct "
                "Owner().method(...) @host calls"
            )
        is_untracked_call = (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Call)
            and id(node.value) not in checked_calls
        )
        is_host_attr = (
            is_untracked_call
            and isinstance(node.value.func, ast.Attribute)
            and node.value.func.attr in host_methods
        )
        if is_host_attr:
            raise ValueError(
                f"line {node.lineno}: expected a direct stateless @host call, "
                f"got {ast.unparse(node.value)}"
            )
    require(checked_calls, f"no direct @host call in {entry.name}")


def check_entry(source, operator, contract, plan=None):
    tree = ast.parse(source.read_text(encoding="utf-8"))
    if plan is not None:
        _check_plan(tree, operator, plan)
    _check_imports(tree)
    entry = _decorated_entry(tree, operator)
    slots = _host_params(contract)
    # OpKit resolves Owner().method(...) by the decorated method identity.
    # Specializations of one ACLNN entry need not all be named "run".
    hosts = _collect_hosts(tree)
    owners = {name for name, _ in hosts}
    host_methods = {method for _, method in hosts}
    checked_calls, checked_owners = _check_host_calls(entry, hosts, owners, slots)
    _check_references(entry, owners, host_methods, checked_calls, checked_owners)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--operator", required=True)
    parser.add_argument("source", type=Path)
    parser.add_argument("contract", type=Path)
    parser.add_argument("--plan", type=Path)
    args = parser.parse_args()
    try:
        check_entry(args.source, args.operator, args.contract, args.plan)
    except GATE_ERRORS as exc:
        parser.error(str(exc))
    emit("entry PASS")
