#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Verify golden.py hooks do not mutate caller buffers and stay compatible with NumPy/Torch inputs.

Combines three checks:
1. Static ordered AST check (stdlib-only): walks `pre_compare`/`compare` statements in execution
   order with branch-aware state tracking (including `*args`, fresh container wrappers with
   per-slot copy tracking, local copy helpers, `out=` keyword targets, and in-place methods).
2. Live NumPy probe (when numpy is installed): imports `<golden.py>` and invokes registered
   TestSpec hooks following TTK's exact class-attribute calling convention on non-writeable
   (`flags.writeable = False`) arrays, validating `pre_compare`'s TTK return-length contract and
   chaining its outputs into context-free `compare` hooks.
3. Live Torch probe (when torch is installed; enforceable via `--require-torch`): runs the same
   TTK-chained probe on CPU `torch.Tensor` inputs (`bfloat16`/`float32`/`float16`/`int32`),
   catching conversion/attribute/value errors and caller-buffer byte mutations.

Hooks declaring `compare_context` depend on operator-specific attributes/inputs and are checked
statically here while deferring runtime context probing to `$WORK_DIR/golden_invariant_check.py`
(reported explicitly in `deferred_hooks`).

Exit codes: 0 pass; 1 violation or probe failure; 2 invalid arguments or parse/import error.
"""

import argparse
import ast
from dataclasses import dataclass, field
import importlib.util
import inspect
import json
import logging
import os
import re
import sys
from pathlib import Path

try:
    import numpy as np
except ImportError:
    np = None

try:
    import yaml
except ImportError:
    yaml = None


def _import_torch_cpu():
    """Import torch for CPU probing without triggering NPU backend autoload failures."""
    prev = os.environ.get("TORCH_DEVICE_BACKEND_AUTOLOAD")
    if prev is None and "torch" not in sys.modules:
        os.environ["TORCH_DEVICE_BACKEND_AUTOLOAD"] = "0"
    try:
        import torch as _torch
        return _torch, None
    except (ImportError, OSError, RuntimeError) as exc:
        return None, f"{type(exc).__name__}: {exc}"
    finally:
        if prev is None and os.environ.get("TORCH_DEVICE_BACKEND_AUTOLOAD") == "0":
            os.environ.pop("TORCH_DEVICE_BACKEND_AUTOLOAD", None)


torch, TORCH_IMPORT_ERROR = _import_torch_cpu()

LOG = logging.getLogger(__name__)

HOOK_NAMES = ("pre_compare", "compare")
COPY_FUNCS = frozenset({"copy", "where", "zeros_like", "empty_like", "ones_like", "full_like", "clone"})
INPLACE_ARRAY_METHODS = frozenset({
    "fill", "put", "itemset", "resize", "partition",
    "fill_", "zero_", "copy_", "clamp_", "masked_fill_", "nan_to_num_", "sort_",
})
INPLACE_NP_FIRST_ARG_FUNCS = frozenset({"copyto", "place", "put", "putmask", "fill_diagonal"})
EXCLUDED_PARAM_NAMES = frozenset({"self", "cls", "compare_context"})
FRESH_CONTAINER_FUNCS = frozenset({"list", "dict"})
METADATA_ATTRS = frozenset({"shape", "dtype", "ndim", "size", "itemsize", "nbytes", "device"})
FLOAT_SPEC_DTYPES = frozenset({"float16", "float32", "float64", "bfloat16"})
INT_SPEC_DTYPES = frozenset({"int8", "int16", "int32", "int64", "uint8", "uint16", "uint32", "uint64"})
DTYPE_ALIAS_MAP = {"fp16": "float16", "fp32": "float32", "fp64": "float64", "bf16": "bfloat16"}
DTYPE_TOKEN_RE = re.compile(
    r"\b(bfloat16|float16|float32|float64|u?int(?:8|16|32|64)|bool|bf16|fp16|fp32|fp64)\b",
    re.IGNORECASE,
)
FIXED_INT_DTYPE_RE = re.compile(r"\b(?:u?int(?:8|16|32|64))\b", re.IGNORECASE)
SCALAR_SHAPE_RE = re.compile(r"^\s*(?:\(\s*\)|\[\s*\]|\[\s*1\s*\]|\(\s*1\s*,?\s*\)|scalar)\s*$", re.IGNORECASE)
COUNT_NAME_RE = re.compile(r"(?:count|num|size|len)", re.IGNORECASE)
SIGNATURE_TYPE_ERR_RE = re.compile(
    r"(missing \d+ required|takes \d+ .*positional|unexpected keyword argument|not callable)",
    re.IGNORECASE,
)
UNPACK_ERR_RE = re.compile(r"(not enough values to unpack|too many values to unpack)", re.IGNORECASE)
PROBE_SHAPES = (None, (2, 2), (1, 2, 2), (1, 1, 2, 2))
DTYPE_CANON_ORDER = (
    "bfloat16", "float32", "float16", "float64",
    "int32", "int64", "int16", "int8", "uint8", "uint16", "uint32", "uint64", "bool",
)


@dataclass
class _AstState:
    unsafe: set = field(default_factory=set)
    containers: set = field(default_factory=set)
    safe_slots: dict = field(default_factory=dict)

    def clone(self) -> "_AstState":
        return _AstState(
            unsafe=set(self.unsafe),
            containers=set(self.containers),
            safe_slots={k: set(v) for k, v in self.safe_slots.items()},
        )

    def all_names(self) -> set:
        return self.unsafe | self.containers


@dataclass(frozen=True)
class _OutputSpec:
    name: str
    is_scalar_int: bool = False
    allowed_dtypes: frozenset = frozenset()
    probe_rank: int = 0
    combo_dtypes: tuple = ()


@dataclass(frozen=True)
class _ClassHooks:
    cls: type
    pre_fn: object
    cmp_fn: object
    cmp_needs_ctx: bool
    output_specs: tuple


def _merge_states(a: _AstState, b: _AstState) -> _AstState:
    merged_containers = a.containers | b.containers
    merged_slots = {}
    for name in merged_containers:
        if name in a.containers and name in b.containers:
            merged_slots[name] = a.safe_slots.get(name, set()) & b.safe_slots.get(name, set())
        elif name in a.containers:
            merged_slots[name] = set(a.safe_slots.get(name, set()))
        else:
            merged_slots[name] = set(b.safe_slots.get(name, set()))
    return _AstState(unsafe=a.unsafe | b.unsafe, containers=merged_containers, safe_slots=merged_slots)


def _const_slot_key(node: ast.AST):
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, str)):
        return True, node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        operand = node.operand
        if isinstance(operand, ast.Constant) and isinstance(operand.value, int):
            return True, -operand.value
    return False, None


def _has_non_true_copy_kw(node: ast.Call) -> bool:
    return any(
        kw.arg == "copy" and isinstance(kw.value, ast.Constant) and kw.value.value in {False, None}
        for kw in node.keywords
    )


def _has_inplace_true_arg(node: ast.Call) -> bool:
    if node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value is True:
        return True
    return any(
        kw.arg == "inplace" and isinstance(kw.value, ast.Constant) and kw.value.value is True
        for kw in node.keywords
    )


def _is_shallow_container_copy(func: ast.AST, attr: str) -> bool:
    return attr == "copy" and isinstance(func, ast.Attribute) and _is_fresh_container_expr(func.value)


def _is_copy_expr(node: ast.AST, copy_helpers: frozenset = frozenset()) -> bool:
    """Return True if an expression clearly creates a fresh writeable buffer."""
    if isinstance(node, ast.IfExp):
        return _is_copy_expr(node.body, copy_helpers) and _is_copy_expr(node.orelse, copy_helpers)
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    attr = func.attr if isinstance(func, ast.Attribute) else (func.id if isinstance(func, ast.Name) else "")
    if _is_shallow_container_copy(func, attr):
        return False
    if attr in COPY_FUNCS or attr in copy_helpers:
        return True
    if attr in {"array", "astype"}:
        return not _has_non_true_copy_kw(node)
    return False


def _is_fresh_container_expr(node: ast.AST) -> bool:
    if isinstance(node, (ast.List, ast.Dict, ast.ListComp, ast.DictComp)):
        return True
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FRESH_CONTAINER_FUNCS


def _root_name(node: ast.AST):
    while isinstance(node, (ast.Subscript, ast.Attribute)):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def _is_safe_slot_read(node: ast.AST, state: _AstState) -> bool:
    if not isinstance(node, ast.Subscript) or not isinstance(node.value, ast.Name):
        return False
    cname = node.value.id
    if cname not in state.containers:
        return False
    ok, key = _const_slot_key(node.slice)
    return ok and key in state.safe_slots.get(cname, set())


def _shallow_copy_target(node: ast.AST, state: _AstState):
    """Return ('named', cname) or ('fresh', inner_expr) if node is a shallow container .copy()."""
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
        return None, None
    if node.func.attr != "copy":
        return None, None
    recv = node.func.value
    if isinstance(recv, ast.Name) and recv.id in state.containers:
        return "named", recv.id
    if _is_fresh_container_expr(recv):
        return "fresh", recv
    return None, None


def _is_safe_leaf_or_copy(node: ast.AST, state: _AstState, copy_helpers: frozenset) -> bool:
    if _shallow_copy_target(node, state)[0] is not None:
        return False
    if _is_copy_expr(node, copy_helpers) or _is_safe_slot_read(node, state):
        return True
    return isinstance(node, ast.Attribute) and node.attr in METADATA_ATTRS


def _collect_target_names(node: ast.AST) -> set:
    if isinstance(node, ast.Name):
        return {node.id}
    if isinstance(node, (ast.Tuple, ast.List)):
        names = set()
        for elt in node.elts:
            names |= _collect_target_names(elt)
        return names
    if isinstance(node, ast.Starred):
        return _collect_target_names(node.value)
    return set()


def _comp_has_unsafe_ref(node: ast.AST, state: _AstState, copy_helpers: frozenset, unsafe_names: set) -> bool:
    scoped = set(unsafe_names)
    for gen in node.generators:
        targets = _collect_target_names(gen.target)
        if _expr_has_unsafe_ref(gen.iter, state, copy_helpers, scoped):
            scoped |= targets
        else:
            scoped -= targets
    if isinstance(node, ast.DictComp):
        return (
            _expr_has_unsafe_ref(node.key, state, copy_helpers, scoped)
            or _expr_has_unsafe_ref(node.value, state, copy_helpers, scoped)
        )
    return _expr_has_unsafe_ref(node.elt, state, copy_helpers, scoped)


def _expr_has_unsafe_ref(node: ast.AST, state: _AstState, copy_helpers: frozenset, unsafe_names=None) -> bool:
    """Return True if expr can alias an unsafe name without passing through a copy subtree."""
    names = state.all_names() if unsafe_names is None else unsafe_names
    if not names or _is_safe_leaf_or_copy(node, state, copy_helpers):
        return False
    if isinstance(node, ast.Name):
        return node.id in names
    if isinstance(node, ast.IfExp):
        return (
            _expr_has_unsafe_ref(node.body, state, copy_helpers, names)
            or _expr_has_unsafe_ref(node.orelse, state, copy_helpers, names)
        )
    if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
        return _comp_has_unsafe_ref(node, state, copy_helpers, names)
    return any(_expr_has_unsafe_ref(child, state, copy_helpers, names) for child in ast.iter_child_nodes(node))


def _is_safe_expr(node: ast.AST, state: _AstState, copy_helpers: frozenset) -> bool:
    return not _expr_has_unsafe_ref(node, state, copy_helpers)


def _init_safe_container_slots(value: ast.AST, state: _AstState, copy_helpers: frozenset) -> set:
    if not isinstance(value, ast.List):
        return set()
    return {idx for idx, elt in enumerate(value.elts) if _is_safe_expr(elt, state, copy_helpers)}


def _ends_with_exit(stmts: list) -> bool:
    if not stmts:
        return False
    last = stmts[-1]
    if isinstance(last, (ast.Return, ast.Raise)):
        return True
    if isinstance(last, ast.If) and last.orelse:
        return _ends_with_exit(last.body) and _ends_with_exit(last.orelse)
    return False


def _bind_star_or_name(elt: ast.AST, is_unsafe: bool, state: _AstState) -> None:
    target = elt.value if isinstance(elt, ast.Starred) else elt
    if not isinstance(target, ast.Name):
        return
    state.containers.discard(target.id)
    state.safe_slots.pop(target.id, None)
    if is_unsafe:
        state.unsafe.add(target.id)
    else:
        state.unsafe.discard(target.id)


def _bind_container_value(lhs: str, value: ast.AST, state: _AstState, copy_helpers: frozenset) -> bool:
    kind, src = _shallow_copy_target(value, state)
    if kind == "named":
        state.unsafe.discard(lhs)
        state.containers.add(lhs)
        state.safe_slots[lhs] = set(state.safe_slots.get(src, set()))
        return True
    inner = src if kind == "fresh" else (value if _is_fresh_container_expr(value) else None)
    if inner is None:
        return False
    state.unsafe.discard(lhs)
    if _expr_has_unsafe_ref(inner, state, copy_helpers):
        state.containers.add(lhs)
        state.safe_slots[lhs] = _init_safe_container_slots(inner, state, copy_helpers)
    else:
        state.containers.discard(lhs)
        state.safe_slots.pop(lhs, None)
    return True


def _apply_binding(target: ast.AST, value: ast.AST, state: _AstState, copy_helpers: frozenset) -> None:
    """Update unsafe buffers and container tracking for an assignment target."""
    if isinstance(target, ast.Name):
        lhs = target.id
        if _bind_container_value(lhs, value, state, copy_helpers):
            return
        state.containers.discard(lhs)
        state.safe_slots.pop(lhs, None)
        if _is_safe_expr(value, state, copy_helpers):
            state.unsafe.discard(lhs)
        else:
            state.unsafe.add(lhs)
    elif isinstance(target, (ast.Tuple, ast.List)):
        if isinstance(value, (ast.Tuple, ast.List)) and len(target.elts) == len(value.elts):
            for t_elt, v_elt in zip(target.elts, value.elts):
                _apply_binding(t_elt, v_elt, state, copy_helpers)
            return
        is_unsafe = not _is_safe_expr(value, state, copy_helpers)
        for t_elt in target.elts:
            _bind_star_or_name(t_elt, is_unsafe, state)


def _nested_container_slot_is_safe(target: ast.Subscript, state: _AstState) -> bool:
    inner = target.value
    while isinstance(inner, ast.Subscript) and isinstance(inner.value, ast.Subscript):
        inner = inner.value
    return _is_safe_slot_read(inner, state)


def _update_container_slot(target: ast.Subscript, value: ast.AST, state: _AstState, copy_helpers: frozenset) -> None:
    cname = target.value.id
    ok, key = _const_slot_key(target.slice)
    if not ok:
        return
    slots = state.safe_slots.setdefault(cname, set())
    if value is not None and _is_safe_expr(value, state, copy_helpers):
        slots.add(key)
    else:
        slots.discard(key)


def _handle_subscript_write(target: ast.Subscript, value: ast.AST, state: _AstState, ctx: dict, verb: str) -> None:
    if isinstance(target.value, ast.Name) and target.value.id in state.containers:
        if verb != "mutates":
            _update_container_slot(target, value, state, ctx["copy_helpers"])
            return
        if _is_safe_slot_read(target, state):
            return
    if _nested_container_slot_is_safe(target, state):
        return
    root = _root_name(target)
    if root not in state.all_names():
        return
    ctx["findings"].append({
        "check": "ast_inplace_write",
        "hook": ctx["hook"],
        "line": target.lineno,
        "message": (
            f"`{ctx['hook']}` {verb} `{root}[...]` in place without copying first; "
            "TTK GEIR passes non-writeable np.frombuffer arrays."
        ),
    })


def _is_unsafe_target(node: ast.AST, state: _AstState) -> bool:
    if _is_safe_slot_read(node, state):
        return False
    if isinstance(node, ast.Subscript) and _nested_container_slot_is_safe(node, state):
        return False
    return _root_name(node) in state.all_names()


def _check_out_kwarg(expr: ast.Call, state: _AstState, ctx: dict) -> None:
    for kw in expr.keywords:
        if kw.arg == "out" and _is_unsafe_target(kw.value, state):
            root = _root_name(kw.value)
            ctx["findings"].append({
                "check": "ast_inplace_out_arg",
                "hook": ctx["hook"],
                "line": expr.lineno,
                "message": (
                    f"`{ctx['hook']}` mutates `{root}` in place via `out={root}` without copying first; "
                    "TTK GEIR passes non-writeable np.frombuffer arrays."
                ),
            })


def _is_inplace_attr_method(expr: ast.Call, attr: str, stmt_level: bool) -> bool:
    if attr in INPLACE_ARRAY_METHODS:
        return True
    if attr == "sort" and stmt_level:
        return True
    return attr == "byteswap" and _has_inplace_true_arg(expr)


def _check_inplace_call(expr: ast.AST, state: _AstState, ctx: dict, stmt_level: bool = False) -> None:
    """Flag obvious in-place NumPy/Torch method calls and `out=` keyword writes on unsafe buffers."""
    if not isinstance(expr, ast.Call):
        return
    _check_out_kwarg(expr, state, ctx)
    func = expr.func
    if isinstance(func, ast.Attribute) and _is_inplace_attr_method(expr, func.attr, stmt_level):
        if _is_unsafe_target(func.value, state):
            root = _root_name(func.value)
            ctx["findings"].append({
                "check": "ast_inplace_method",
                "hook": ctx["hook"],
                "line": expr.lineno,
                "message": (
                    f"`{ctx['hook']}` calls in-place method `{root}.{func.attr}(...)` without copying first; "
                    "TTK GEIR passes non-writeable np.frombuffer arrays."
                ),
            })
            return
    callee = func.attr if isinstance(func, ast.Attribute) else (func.id if isinstance(func, ast.Name) else "")
    if callee in INPLACE_NP_FIRST_ARG_FUNCS and expr.args:
        if _is_unsafe_target(expr.args[0], state):
            root = _root_name(expr.args[0])
            ctx["findings"].append({
                "check": "ast_inplace_method",
                "hook": ctx["hook"],
                "line": expr.lineno,
                "message": (
                    f"`{ctx['hook']}` mutates `{root}` via `{callee}(...)` without copying first; "
                    "TTK GEIR passes non-writeable np.frombuffer arrays."
                ),
            })


def _handle_assign(stmt: ast.Assign, state: _AstState, ctx: dict) -> _AstState:
    for tgt in stmt.targets:
        if isinstance(tgt, ast.Subscript):
            _handle_subscript_write(tgt, stmt.value, state, ctx, verb="writes to")
        else:
            _apply_binding(tgt, stmt.value, state, ctx["copy_helpers"])
    _check_inplace_call(stmt.value, state, ctx)
    return state


def _handle_ann_assign(stmt: ast.AnnAssign, state: _AstState, ctx: dict) -> _AstState:
    if isinstance(stmt.target, ast.Subscript):
        _handle_subscript_write(stmt.target, stmt.value, state, ctx, verb="writes to")
    elif stmt.value is not None:
        _apply_binding(stmt.target, stmt.value, state, ctx["copy_helpers"])
    if stmt.value is not None:
        _check_inplace_call(stmt.value, state, ctx)
    return state


def _handle_aug_assign(stmt: ast.AugAssign, state: _AstState, ctx: dict) -> _AstState:
    if isinstance(stmt.target, ast.Subscript):
        _handle_subscript_write(stmt.target, None, state, ctx, verb="mutates")
    elif isinstance(stmt.target, ast.Name) and stmt.target.id in state.unsafe:
        ctx["findings"].append({
            "check": "ast_inplace_write",
            "hook": ctx["hook"],
            "line": stmt.lineno,
            "message": (
                f"`{ctx['hook']}` mutates `{stmt.target.id}` in place via augmented assignment "
                "without copying first; TTK GEIR passes non-writeable np.frombuffer arrays."
            ),
        })
    return state


def _handle_expr(stmt: ast.Expr, state: _AstState, ctx: dict) -> _AstState:
    _check_inplace_call(stmt.value, state, ctx, stmt_level=True)
    return state


def _handle_if(stmt: ast.If, state: _AstState, ctx: dict) -> _AstState:
    then_end = _walk_stmts(stmt.body, state.clone(), ctx)
    else_end = _walk_stmts(stmt.orelse, state.clone(), ctx)
    then_exits = _ends_with_exit(stmt.body)
    else_exits = _ends_with_exit(stmt.orelse)
    if then_exits and else_exits:
        return _AstState()
    if then_exits:
        return else_end
    if else_exits:
        return then_end
    return _merge_states(then_end, else_end)


def _handle_loop(stmt: ast.AST, state: _AstState, ctx: dict) -> _AstState:
    loop_in = state.clone()
    if isinstance(stmt, (ast.For, ast.AsyncFor)) and _expr_has_unsafe_ref(stmt.iter, state, ctx["copy_helpers"]):
        _apply_binding(stmt.target, stmt.iter, loop_in, ctx["copy_helpers"])
    body_end = _walk_stmts(stmt.body, loop_in, ctx)
    else_end = _walk_stmts(stmt.orelse, state.clone(), ctx)
    return _merge_states(_merge_states(state, body_end), else_end)


def _handle_with(stmt: ast.AST, state: _AstState, ctx: dict) -> _AstState:
    return _walk_stmts(stmt.body, state, ctx)


def _handle_try(stmt: ast.AST, state: _AstState, ctx: dict) -> _AstState:
    body_end = _walk_stmts(stmt.body, state.clone(), ctx)
    merged = _AstState()
    if not _ends_with_exit(stmt.body):
        if stmt.orelse:
            else_end = _walk_stmts(stmt.orelse, body_end.clone(), ctx)
            if not _ends_with_exit(stmt.orelse):
                merged = _merge_states(merged, else_end)
        else:
            merged = _merge_states(merged, body_end)
    for handler in stmt.handlers:
        h_end = _walk_stmts(handler.body, _merge_states(state, body_end), ctx)
        if not _ends_with_exit(handler.body):
            merged = _merge_states(merged, h_end)
    return _walk_stmts(stmt.finalbody, merged, ctx) if stmt.finalbody else merged


STMT_HANDLERS = {
    ast.Assign: _handle_assign,
    ast.AnnAssign: _handle_ann_assign,
    ast.AugAssign: _handle_aug_assign,
    ast.Expr: _handle_expr,
    ast.If: _handle_if,
    ast.For: _handle_loop,
    ast.AsyncFor: _handle_loop,
    ast.While: _handle_loop,
    ast.With: _handle_with,
    ast.AsyncWith: _handle_with,
    ast.Try: _handle_try,
}
if hasattr(ast, "TryStar"):
    STMT_HANDLERS[ast.TryStar] = _handle_try


def _walk_stmts(stmts: list, state: _AstState, ctx: dict) -> _AstState:
    """Walk statements in execution order, maintaining branch-aware unsafe buffer/container state."""
    cur_state = state.clone()
    returns_out = ctx.get("returns")
    for stmt in stmts:
        if isinstance(stmt, ast.Return):
            if returns_out is not None:
                returns_out.append((stmt, cur_state.clone()))
            break
        if isinstance(stmt, ast.Raise):
            break
        handler = STMT_HANDLERS.get(type(stmt))
        if handler is not None:
            cur_state = handler(stmt, cur_state, ctx)
    return cur_state


def _collect_hook_params(fn_node: ast.AST) -> set:
    args = fn_node.args
    names = {
        arg.arg for arg in (list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs))
        if arg.arg not in EXCLUDED_PARAM_NAMES
    }
    if args.vararg and args.vararg.arg not in EXCLUDED_PARAM_NAMES:
        names.add(args.vararg.arg)
    return names


def _collect_local_copy_helpers(tree: ast.Module) -> frozenset:
    """Identify top-level helper functions guaranteed to return fresh copies on every return path."""
    helpers = set()
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if node.name in HOOK_NAMES or not _ends_with_exit(node.body):
            continue
        returns = []
        ctx = {"hook": node.name, "findings": [], "copy_helpers": frozenset(), "returns": returns}
        _walk_stmts(node.body, _AstState(unsafe=_collect_hook_params(node)), ctx)
        if returns and all(
            ret.value is not None and _is_safe_expr(ret.value, st, frozenset())
            for ret, st in returns
        ):
            helpers.add(node.name)
    return frozenset(helpers)


def check_ast_inplace_mutation(golden_path: Path) -> list:
    """Detect in-place mutations on uncopied pre_compare/compare parameters using ordered AST analysis."""
    source = golden_path.read_text(encoding="utf-8", errors="replace")
    tree = ast.parse(source, filename=str(golden_path))
    copy_helpers = _collect_local_copy_helpers(tree)
    findings = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in HOOK_NAMES:
            ctx = {"hook": node.name, "findings": findings, "copy_helpers": copy_helpers}
            _walk_stmts(node.body, _AstState(unsafe=_collect_hook_params(node)), ctx)
    return findings


def _is_scalar_int_output(
    name: str,
    dtype_rule: str,
    shape_rule: str,
    multi_output: bool,
    probe_rank: int = 0,
) -> bool:
    if not multi_output or probe_rank >= 1:
        return False
    dt_text = str(dtype_rule or "")
    has_fixed_int = bool(FIXED_INT_DTYPE_RE.search(dt_text)) and "float" not in dt_text.lower()
    if not has_fixed_int:
        return False
    sr_text = str(shape_rule or "").strip()
    if sr_text:
        return bool(SCALAR_SHAPE_RE.match(sr_text))
    return bool(COUNT_NAME_RE.search(name))


def _normalize_spec_dtype(tok: str) -> str:
    low = str(tok or "").strip().lower()
    return DTYPE_ALIAS_MAP.get(low, low)


def _extract_combo_output_dtypes(doc: dict) -> dict:
    policy = doc.get("dtype_policy")
    combos = policy.get("supported_combinations") if isinstance(policy, dict) else None
    if not isinstance(combos, list):
        return {}
    by_out = {}
    for entry in combos:
        outs = entry.get("outputs") if isinstance(entry, dict) else None
        if not isinstance(outs, dict):
            continue
        for out_name, dt_val in outs.items():
            norm = _normalize_spec_dtype(dt_val)
            if norm:
                by_out.setdefault(str(out_name), set()).add(norm)
    return by_out


def _extract_rule_fixed_dtypes(dtype_rule: str) -> set:
    text = str(dtype_rule or "")
    if not text or ".dtype" in text.split("=", 1)[-1]:
        return set()
    return {_normalize_spec_dtype(m) for m in DTYPE_TOKEN_RE.findall(text)}


def _extract_output_dtypes(item: dict, combo_map: dict) -> frozenset:
    name = str(item.get("name", ""))
    dtypes = set(combo_map.get(name, set()))
    dtype_set = item.get("dtype_set")
    if isinstance(dtype_set, list):
        dtypes |= {_normalize_spec_dtype(d) for d in dtype_set if d}
    if not dtypes:
        dtypes |= _extract_rule_fixed_dtypes(str(item.get("dtype_rule", "")))
    return frozenset(dtypes)


def _extract_output_rank(item: dict) -> int:
    bounds = item.get("shape_bounds")
    if isinstance(bounds, dict):
        rank = bounds.get("output_rank")
        if isinstance(rank, int) and rank > 0:
            return rank
    return 0


def _update_output_field(cur: dict, line: str) -> None:
    for key in ("dtype_rule", "shape_rule"):
        m_kv = re.match(rf"^\s*{key}\s*:\s*(.*)$", line)
        if m_kv:
            cur[key] = m_kv.group(1).strip().strip("'\"")
            return
    m_rank = re.match(r"^\s*output_rank\s*:\s*(\d+)\s*$", line)
    if m_rank:
        cur.setdefault("shape_bounds", {})["output_rank"] = int(m_rank.group(1))


def _parse_outputs_fallback(text: str) -> list:
    items = []
    in_outputs = False
    cur = None
    for line in text.splitlines():
        if re.match(r"^[A-Za-z0-9_]+\s*:", line):
            in_outputs = line.startswith("outputs:")
            continue
        if not in_outputs:
            continue
        m_name = re.match(r"^\s*-\s+name\s*:\s*(\S+)", line)
        if m_name:
            cur = {"name": m_name.group(1).strip("'\""), "dtype_rule": "", "shape_rule": ""}
            items.append(cur)
        elif cur is not None:
            _update_output_field(cur, line)
    return items


def _extract_combo_rows(doc: dict, output_names: list) -> list:
    policy = doc.get("dtype_policy")
    combos = policy.get("supported_combinations") if isinstance(policy, dict) else None
    if not isinstance(combos, list) or not output_names:
        return []
    rows, seen = [], set()
    for entry in combos:
        outs = entry.get("outputs") if isinstance(entry, dict) else None
        if not isinstance(outs, dict):
            continue
        row = tuple(_normalize_spec_dtype(outs.get(name, "")) for name in output_names)
        if all(row) and row not in seen:
            seen.add(row)
            rows.append(row)
    return rows


COMBO_OUTPUTS_RE = re.compile(r"outputs\s*:\s*\{([^}]+)\}")
COMBO_PAIR_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*:\s*([A-Za-z0-9_]+)")


def _strip_yaml_comment(line: str) -> str:
    in_s, in_d = False, False
    for i, ch in enumerate(line):
        if ch == "'" and not in_d:
            in_s = not in_s
        elif ch == '"' and not in_s:
            in_d = not in_d
        elif ch == "#" and not in_s and not in_d:
            return line[:i]
    return line


def _record_combo_pairs(pairs: dict, output_names: list, seen: set, rows: list) -> None:
    row = tuple(pairs.get(name, "") for name in output_names)
    if all(row) and row not in seen:
        seen.add(row)
        rows.append(row)


def _extract_supported_combo_lines(text: str) -> list:
    lines, in_policy, in_combos = [], False, False
    for raw in text.splitlines():
        clean = _strip_yaml_comment(raw).rstrip()
        if not clean.strip():
            continue
        if re.match(r"^[A-Za-z0-9_]+\s*:", clean):
            in_policy = clean.startswith("dtype_policy:")
            in_combos = False
            continue
        if not in_policy:
            continue
        if re.match(r"^\s+supported_combinations\s*:", clean):
            in_combos = True
            continue
        if in_combos and re.match(r"^\s{2}[A-Za-z0-9_]+\s*:", clean):
            in_combos = False
            continue
        if in_combos:
            lines.append(clean)
    return lines


def _consume_block_output_kv(clean: str, indent: int, state: dict, output_names: list) -> None:
    if indent <= state["out_indent"]:
        _record_combo_pairs(state["pairs"], output_names, state["seen"], state["rows"])
        state["pairs"], state["out_indent"] = {}, None
        return
    m_kv = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*:\s*([A-Za-z0-9_]+)", clean)
    if m_kv:
        state["pairs"][m_kv.group(1)] = _normalize_spec_dtype(m_kv.group(2))


def _parse_combo_rows_fallback(text: str, output_names: list) -> list:
    if not output_names:
        return []
    state = {"rows": [], "seen": set(), "pairs": {}, "out_indent": None}
    for clean in _extract_supported_combo_lines(text):
        indent = len(clean) - len(clean.lstrip())
        if re.match(r"^\s*-\s+", clean):
            _record_combo_pairs(state["pairs"], output_names, state["seen"], state["rows"])
            state["pairs"], state["out_indent"] = {}, None
        m_flow = COMBO_OUTPUTS_RE.search(clean)
        if m_flow:
            pairs = {k: _normalize_spec_dtype(v) for k, v in COMBO_PAIR_RE.findall(m_flow.group(1))}
            _record_combo_pairs(pairs, output_names, state["seen"], state["rows"])
            state["pairs"], state["out_indent"] = {}, None
            continue
        if re.match(r"^\s*(?:-\s+)?outputs\s*:\s*$", clean):
            state["out_indent"] = indent
            continue
        if state["out_indent"] is not None:
            _consume_block_output_kv(clean, indent, state, output_names)
    _record_combo_pairs(state["pairs"], output_names, state["seen"], state["rows"])
    return state["rows"]


def _load_spec_fallback(text: str) -> tuple:
    raw_items = _parse_outputs_fallback(text)
    if not raw_items:
        return [], {}, []
    out_names = [str(it.get("name", f"out{i}")) for i, it in enumerate(raw_items)]
    combo_rows = _parse_combo_rows_fallback(text, out_names)
    combo_map = {}
    for row in combo_rows:
        for out_name, dt_val in zip(out_names, row):
            combo_map.setdefault(out_name, set()).add(dt_val)
    return raw_items, combo_map, combo_rows


def _load_spec_items_and_combos(text: str) -> tuple:
    if yaml is not None:
        doc = yaml.safe_load(text)
        outputs = doc.get("outputs") if isinstance(doc, dict) else None
        if isinstance(outputs, list) and outputs:
            raw_items = [item for item in outputs if isinstance(item, dict)]
            out_names = [str(it.get("name", f"out{i}")) for i, it in enumerate(raw_items)]
            return raw_items, _extract_combo_output_dtypes(doc), _extract_combo_rows(doc, out_names)
    return _load_spec_fallback(text)


def parse_spec_outputs(spec_path: Path) -> tuple:
    """Return tuple of _OutputSpec entries parsed from spec.yaml."""
    text = spec_path.read_text(encoding="utf-8", errors="replace")
    raw_items, combo_map, combo_rows = _load_spec_items_and_combos(text)
    if not raw_items:
        raise ValueError(f"spec.yaml has no non-empty 'outputs' entries: {spec_path}")
    multi = len(raw_items) >= 2
    return tuple(
        _OutputSpec(
            name=str(it.get("name", f"out{idx}")),
            is_scalar_int=_is_scalar_int_output(
                str(it.get("name", "")),
                str(it.get("dtype_rule", "")),
                str(it.get("shape_rule", "")),
                multi,
                probe_rank=_extract_output_rank(it),
            ),
            allowed_dtypes=_extract_output_dtypes(it, combo_map),
            probe_rank=_extract_output_rank(it),
            combo_dtypes=tuple(row[idx] for row in combo_rows),
        )
        for idx, it in enumerate(raw_items)
    )


def _tensor_raw_bytes(tensor):
    return tensor.reshape(-1).contiguous().view(torch.uint8).clone()


def _is_float_dtype(dt, is_torch: bool) -> bool:
    if is_torch:
        return bool(getattr(dt, "is_floating_point", False))
    return bool(np.issubdtype(dt, np.floating))


def _is_bool_dtype(dt, is_torch: bool) -> bool:
    if is_torch:
        return str(dt) == "torch.bool"
    return bool(np.issubdtype(dt, np.bool_))


def _map_spec_dtype(name: str, is_torch: bool):
    norm = _normalize_spec_dtype(name)
    if is_torch:
        fallback = torch.float32 if norm in FLOAT_SPEC_DTYPES else torch.int32
        return getattr(torch, norm, fallback)
    if norm == "bfloat16":
        return np.float32
    if norm == "bool":
        return np.bool_
    return getattr(np, norm, np.float32 if norm in FLOAT_SPEC_DTYPES else np.int32)


def _is_unsigned_dtype(dt, is_torch: bool) -> bool:
    if is_torch:
        return str(dt) == "torch.uint8"
    return bool(np.issubdtype(dt, np.unsignedinteger))


def _shape_for_rank(rank: int):
    if rank >= 2:
        return (1,) * (rank - 2) + (2, 2)
    return None


def _probe_values_for_shape(dt, is_torch: bool, shape):
    if _is_float_dtype(dt, is_torch):
        nan_val = float("nan") if is_torch else np.nan
        base_1d = [0.0, -0.0, 1.0, nan_val]
        base_2d = [[0.0, -0.0], [1.0, nan_val]]
    elif _is_bool_dtype(dt, is_torch):
        base_1d = [False, True, False, True]
        base_2d = [[False, True], [True, False]]
    elif _is_unsigned_dtype(dt, is_torch):
        base_1d = [0, 1, 2, 42]
        base_2d = [[0, 1], [2, 42]]
    else:
        base_1d = [0, 1, -1, 42]
        base_2d = [[0, 1], [-1, 42]]
    if shape is None:
        return base_1d
    nested = base_2d
    for _ in range(max(0, len(shape) - 2)):
        nested = [nested]
    return nested


def _make_numpy_inputs(dt_tuple: tuple, output_specs: tuple, shape=None) -> list:
    res = []
    for _ in range(2):
        for spec, eff_dt in zip(output_specs, dt_tuple):
            if spec.is_scalar_int:
                arr = np.array(1, dtype=eff_dt if not _is_float_dtype(eff_dt, False) else np.int32)
            else:
                eff_shape = _shape_for_rank(spec.probe_rank) if spec.probe_rank > 0 else shape
                arr = np.array(_probe_values_for_shape(eff_dt, False, eff_shape), dtype=eff_dt)
            arr.flags.writeable = False
            res.append(arr)
    return res


def _make_torch_inputs(dt_tuple: tuple, output_specs: tuple, shape=None) -> list:
    res = []
    for _ in range(2):
        for spec, eff_dt in zip(output_specs, dt_tuple):
            if spec.is_scalar_int:
                t = torch.tensor(1, dtype=eff_dt if not _is_float_dtype(eff_dt, True) else torch.int32)
            else:
                eff_shape = _shape_for_rank(spec.probe_rank) if spec.probe_rank > 0 else shape
                t = torch.tensor(_probe_values_for_shape(eff_dt, True, eff_shape), dtype=eff_dt)
            res.append(t)
    return res


def _iter_registered_spec_classes(mod, seen: set):
    reg = getattr(mod, "__spec__", None)
    if not isinstance(reg, dict):
        return
    for target in reg.values():
        cls = getattr(mod, target, None) if isinstance(target, str) else target
        if inspect.isclass(cls) and cls not in seen:
            seen.add(cls)
            yield cls


def _iter_spec_classes(mod):
    seen = set()
    yield from _iter_registered_spec_classes(mod, seen)
    for _, obj in inspect.getmembers(mod, inspect.isclass):
        if obj.__module__ != mod.__name__ or obj in seen:
            continue
        if any(inspect.getattr_static(obj, h, None) is not None for h in HOOK_NAMES):
            seen.add(obj)
            yield obj


def _resolve_hook_callable(cls, hook_name: str):
    """Resolve hook strictly via TTK's class-attribute convention (no implicit cls() binding)."""
    if inspect.getattr_static(cls, hook_name, None) is None:
        return None
    fn = getattr(cls, hook_name, None)
    return fn if callable(fn) else None


def _compare_needs_context(fn) -> tuple:
    """Return (needs_context_bool, signature_error_or_None)."""
    if fn is None:
        return False, None
    sig = inspect.signature(fn)
    ctx_param = sig.parameters.get("compare_context")
    if ctx_param is None:
        return False, None
    if ctx_param.kind == inspect.Parameter.POSITIONAL_ONLY:
        return True, "compare_context must be a keyword or keyword-only parameter"
    return True, None


def _infer_positional_arity(fn) -> int:
    sig = inspect.signature(fn)
    pos_kinds = (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    pos_params = [p for p in sig.parameters.values() if p.kind in pos_kinds and p.name != "compare_context"]
    req_count = sum(1 for p in pos_params if p.default is inspect.Parameter.empty)
    has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
    if req_count and not has_varargs:
        return req_count
    if has_varargs:
        return max(2, req_count)
    return max(2, len(pos_params))


def _infer_output_specs(pre_fn, cmp_fn, explicit_specs) -> tuple:
    if explicit_specs is not None:
        return explicit_specs
    fn = pre_fn or cmp_fn
    if fn is None:
        return (_OutputSpec("out0"),)
    count = max(1, _infer_positional_arity(fn) // 2)
    return tuple(_OutputSpec(f"out{i}") for i in range(count))


def _snapshot_bytes(items: list, is_torch: bool) -> list:
    return [_tensor_raw_bytes(x) for x in items] if is_torch else [x.tobytes() for x in items]


def _buffers_mutated(items: list, before: list, is_torch: bool) -> bool:
    if is_torch:
        return any(not torch.equal(_tensor_raw_bytes(t), b) for t, b in zip(items, before))
    return any(a.tobytes() != b for a, b in zip(items, before))


def _classify_probe_exception(exc: Exception, full_hook: str, dtype_name: str, is_torch: bool) -> dict:
    if isinstance(exc, ValueError):
        msg = str(exc).lower()
        if "read-only" in msg or "not writeable" in msg:
            return {
                "check": "runtime_torch_readonly_probe" if is_torch else "runtime_readonly_probe",
                "hook": full_hook,
                "dtype": dtype_name,
                "message": f"{full_hook} mutated non-writeable buffer: {exc}",
            }
    return {
        "check": "runtime_torch_probe_error" if is_torch else "runtime_probe_invocation_error",
        "hook": full_hook,
        "dtype": dtype_name,
        "message": (
            f"{full_hook} failed on {dtype_name} ({'torch.Tensor' if is_torch else 'NumPy'}) "
            f"with {type(exc).__name__}: {exc}"
        ),
    }


def _invoke_single_hook(fn, inputs: list, meta: dict) -> tuple:
    """Invoke one hook and return (returned_value, findings_list, exc_or_None)."""
    is_torch = meta["is_torch"]
    before = _snapshot_bytes(inputs, is_torch) if meta["check_bytes"] else None
    exc_caught = None
    result = None
    try:
        result = fn(*inputs)
    except (ValueError, TypeError, AttributeError, RuntimeError, IndexError, KeyError) as exc:
        exc_caught = exc

    if before is not None and _buffers_mutated(inputs, before, is_torch):
        return None, [{
            "check": "runtime_torch_readonly_probe" if is_torch else "runtime_readonly_probe",
            "hook": meta["full_hook"],
            "dtype": meta["dtype_name"],
            "message": f"{meta['full_hook']} modified caller-owned buffer bytes in place.",
        }], None
    if exc_caught is not None:
        err = _classify_probe_exception(exc_caught, meta["full_hook"], meta["dtype_name"], is_torch)
        return None, [err], exc_caught
    return result, [], None


def _validate_pre_compare_return(transformed, expected_len: int, meta: dict):
    if isinstance(transformed, (list, tuple)) and len(transformed) == expected_len:
        return None
    actual = len(transformed) if hasattr(transformed, "__len__") else "?"
    return {
        "check": "runtime_probe_return_contract_error",
        "hook": meta["full_hook"],
        "dtype": meta["dtype_name"],
        "message": (
            f"pre_compare returned len={actual} ({type(transformed).__name__}), "
            f"expected {expected_len} (matching TTK *outputs, *goldens)."
        ),
    }


def _format_dtype_tuple(dt_tuple: tuple, is_torch: bool) -> str:
    names = [str(dt) if is_torch else dt.__name__ for dt in dt_tuple]
    return names[0] if len(set(names)) == 1 else "(" + ", ".join(names) + ")"


def _run_pre_compare_stage(hooks: _ClassHooks, inputs: list, is_torch: bool, dtype_name: str) -> tuple:
    """Return (cmp_inputs, cmp_check_bytes, findings, exc)."""
    if hooks.pre_fn is None:
        return inputs, True, [], None
    meta = {
        "is_torch": is_torch,
        "check_bytes": True,
        "full_hook": f"{hooks.cls.__name__}.pre_compare",
        "dtype_name": dtype_name,
    }
    transformed, findings, exc = _invoke_single_hook(hooks.pre_fn, inputs, meta)
    if findings:
        return inputs, True, findings, exc
    if transformed is None:
        return inputs, True, [], None
    ret_err = _validate_pre_compare_return(transformed, len(inputs), meta)
    if ret_err is not None:
        return inputs, True, [ret_err], None
    return list(transformed), False, [], None


def _probe_hooks_at_shape(hooks: _ClassHooks, dt_tuple: tuple, is_torch: bool, shape) -> tuple:
    """Run TTK-chained pre_compare -> compare probe for one dtype tuple and shape."""
    dtype_name = _format_dtype_tuple(dt_tuple, is_torch)
    inputs = (
        _make_torch_inputs(dt_tuple, hooks.output_specs, shape=shape)
        if is_torch
        else _make_numpy_inputs(dt_tuple, hooks.output_specs, shape=shape)
    )
    orig_before = _snapshot_bytes(inputs, is_torch)
    cmp_inputs, cmp_check_bytes, findings, exc = _run_pre_compare_stage(hooks, inputs, is_torch, dtype_name)
    if findings:
        return findings, exc
    if hooks.cmp_fn is None or hooks.cmp_needs_ctx:
        return [], None
    meta = {
        "is_torch": is_torch,
        "check_bytes": cmp_check_bytes,
        "full_hook": f"{hooks.cls.__name__}.compare",
        "dtype_name": dtype_name,
    }
    _, findings, exc = _invoke_single_hook(hooks.cmp_fn, cmp_inputs, meta)
    if not cmp_check_bytes and _buffers_mutated(inputs, orig_before, is_torch):
        return [{
            "check": "runtime_torch_readonly_probe" if is_torch else "runtime_readonly_probe",
            "hook": meta["full_hook"],
            "dtype": dtype_name,
            "message": f"{meta['full_hook']} modified caller-owned buffer bytes in place via returned view.",
        }], None
    return findings, exc


def _is_readonly_finding(findings: list) -> bool:
    return any(f.get("check") in {"runtime_readonly_probe", "runtime_torch_readonly_probe"} for f in findings)


def _has_unknown_rank(output_specs: tuple) -> bool:
    return any(not spec.is_scalar_int and spec.probe_rank <= 0 for spec in output_specs)


def _probe_hooks_for_dtype(hooks: _ClassHooks, dt_tuple: tuple, is_torch: bool) -> tuple:
    """Probe one dtype tuple, retrying higher ranks only when output rank is unspecified."""
    shapes = PROBE_SHAPES if _has_unknown_rank(hooks.output_specs) else (None,)
    last_findings, last_exc = [], None
    for shape in shapes:
        findings, exc = _probe_hooks_at_shape(hooks, dt_tuple, is_torch, shape)
        if not findings:
            return [], None
        last_findings, last_exc = findings, exc
        if not isinstance(exc, IndexError) or _is_readonly_finding(findings):
            return findings, exc
    return last_findings, last_exc


def _tuple_has_bfloat16(dt_tuple: tuple, is_torch: bool) -> bool:
    return is_torch and any(str(dt) == "torch.bfloat16" for dt in dt_tuple)


def _tuple_is_float(dt_tuple: tuple, is_torch: bool) -> bool:
    return any(_is_float_dtype(dt, is_torch) for dt in dt_tuple)


def _is_hard_invocation_error(exc, dt_tuple: tuple, is_torch: bool) -> bool:
    if isinstance(exc, (AttributeError, KeyError, IndexError)):
        return True
    if isinstance(exc, TypeError) and SIGNATURE_TYPE_ERR_RE.search(str(exc)):
        return True
    if isinstance(exc, ValueError) and UNPACK_ERR_RE.search(str(exc)):
        return True
    return _tuple_has_bfloat16(dt_tuple, is_torch) and isinstance(exc, TypeError)


def _is_soft_dtype_error(exc, dt_tuple: tuple, is_torch: bool, strict_dtypes: bool) -> bool:
    """Return True only when an exception may stem from probing an inapplicable dtype family."""
    if strict_dtypes or exc is None or _is_hard_invocation_error(exc, dt_tuple, is_torch):
        return False
    if _tuple_is_float(dt_tuple, is_torch):
        return isinstance(exc, (TypeError, RuntimeError))
    return isinstance(exc, (TypeError, ValueError, RuntimeError))


def _resolve_soft_findings(passed_float: int, passed_int: int, soft_float: list, soft_int: list) -> list:
    if passed_float == 0 and passed_int == 0:
        return soft_float + soft_int
    if passed_float > 0 and soft_float:
        return soft_float
    if passed_int > 0 and soft_int:
        return soft_int
    return []


def _run_dtype_suite(hooks: _ClassHooks, dt_tuples: tuple, is_torch: bool, strict_dtypes: bool = False) -> list:
    hard_findings, soft_float, soft_int = [], [], []
    passed_float, passed_int = 0, 0
    for dt_tuple in dt_tuples:
        dt_findings, exc = _probe_hooks_for_dtype(hooks, dt_tuple, is_torch=is_torch)
        is_flt = _tuple_is_float(dt_tuple, is_torch)
        if not dt_findings:
            passed_float += 1 if is_flt else 0
            passed_int += 0 if is_flt else 1
            continue
        if _is_readonly_finding(dt_findings):
            hard_findings.extend(dt_findings)
            continue
        if not _is_soft_dtype_error(exc, dt_tuple, is_torch, strict_dtypes):
            hard_findings.extend(dt_findings)
            break
        (soft_float if is_flt else soft_int).extend(dt_findings)
    if hard_findings:
        return hard_findings
    return _resolve_soft_findings(passed_float, passed_int, soft_float, soft_int)


def _dedupe_tuples(tuples_iter) -> tuple:
    seen, out = set(), []
    for item in tuples_iter:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return tuple(out)


def _ordered_dtypes_for_spec(spec: _OutputSpec, is_torch: bool) -> list:
    if spec.is_scalar_int:
        return [torch.int32 if is_torch else np.int32]
    if not spec.allowed_dtypes:
        return (
            [torch.bfloat16, torch.float32, torch.float16, torch.int32]
            if is_torch
            else [np.float32, np.float16, np.int32]
        )
    ordered = [d for d in DTYPE_CANON_ORDER if d in spec.allowed_dtypes]
    ordered.extend(sorted(spec.allowed_dtypes - set(ordered)))
    return list(_dedupe_tuples((_map_spec_dtype(d, is_torch),) for d in ordered))


def _map_combo_dtype_tuples(output_specs: tuple, is_torch: bool) -> tuple:
    row_count = min(len(s.combo_dtypes) for s in output_specs)
    mapped = [
        tuple(_map_spec_dtype(s.combo_dtypes[i], is_torch) for s in output_specs)
        for i in range(row_count)
    ]
    return _dedupe_tuples(mapped)


def _build_per_output_dtype_tuples(output_specs: tuple, is_torch: bool) -> tuple:
    per_out = []
    for spec in output_specs:
        items = _ordered_dtypes_for_spec(spec, is_torch)
        per_out.append([it[0] if isinstance(it, tuple) else it for it in items])
    max_len = max(len(c) for c in per_out)
    rows = [tuple(c[i % len(c)] for c in per_out) for i in range(max_len)]
    all_constrained = all(s.is_scalar_int or bool(s.allowed_dtypes) for s in output_specs)
    return _dedupe_tuples(rows), all_constrained


def _select_suite_dtype_tuples(output_specs: tuple, is_torch: bool) -> tuple:
    """Return (tuple_of_per_output_dtype_tuples, strict_dtypes_bool)."""
    if output_specs and all(s.combo_dtypes for s in output_specs):
        return _map_combo_dtype_tuples(output_specs, is_torch), True
    if not any(s.allowed_dtypes for s in output_specs if not s.is_scalar_int):
        defaults = (
            (torch.bfloat16, torch.float32, torch.float16, torch.int32)
            if is_torch
            else (np.float32, np.float16, np.int32)
        )
        return tuple((dt,) * len(output_specs) for dt in defaults), False
    return _build_per_output_dtype_tuples(output_specs, is_torch)


def _run_all_dtype_suites(hooks: _ClassHooks) -> list:
    findings = []
    if np is not None:
        np_tuples, strict = _select_suite_dtype_tuples(hooks.output_specs, is_torch=False)
        findings.extend(_run_dtype_suite(hooks, np_tuples, is_torch=False, strict_dtypes=strict))
    if torch is not None:
        th_tuples, strict = _select_suite_dtype_tuples(hooks.output_specs, is_torch=True)
        findings.extend(_run_dtype_suite(hooks, th_tuples, is_torch=True, strict_dtypes=strict))
    return findings


def _probe_spec_class(cls, skip_hooks: set, explicit_specs) -> tuple:
    """Return (findings_list, deferred_hooks_list) for one TestSpec class."""
    pre_fn = None if "pre_compare" in skip_hooks else _resolve_hook_callable(cls, "pre_compare")
    cmp_fn = None if "compare" in skip_hooks else _resolve_hook_callable(cls, "compare")
    if pre_fn is None and cmp_fn is None:
        return [], []

    cmp_needs_ctx, ctx_err = _compare_needs_context(cmp_fn)
    if ctx_err is not None:
        return [{
            "check": "runtime_probe_invocation_error",
            "hook": f"{cls.__name__}.compare",
            "message": ctx_err,
        }], []

    deferred = (
        [f"{cls.__name__}.compare (requires compare_context; verify in golden_invariant_check.py)"]
        if cmp_fn is not None and cmp_needs_ctx
        else []
    )
    if pre_fn is None and cmp_needs_ctx:
        return [], deferred

    output_specs = _infer_output_specs(pre_fn, cmp_fn, explicit_specs)
    hooks = _ClassHooks(cls, pre_fn, cmp_fn, cmp_needs_ctx, output_specs)
    return _run_all_dtype_suites(hooks), deferred


def check_runtime_readonly(golden_path: Path, skip_hooks: set = None, output_specs=None) -> tuple:
    """Invoke registered hooks on read-only NumPy arrays and CPU Torch tensors."""
    if np is None and torch is None:
        return [], []
    skip_hooks = skip_hooks or set()
    spec = importlib.util.spec_from_file_location("_golden_readonly_probe", golden_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load module spec for {golden_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    findings = []
    deferred = []
    for cls in _iter_spec_classes(mod):
        cls_findings, cls_deferred = _probe_spec_class(cls, skip_hooks, output_specs)
        findings.extend(cls_findings)
        deferred.extend(cls_deferred)
    return findings, deferred


def check_golden_readonly_detailed(
    golden_path: Path,
    output_specs=None,
    num_outputs=None,
    require_torch: bool = False,
) -> tuple:
    """Return (findings_list, deferred_hooks_list)."""
    if output_specs is None and num_outputs is not None:
        output_specs = tuple(_OutputSpec(f"out{i}") for i in range(num_outputs))
    findings = check_ast_inplace_mutation(golden_path)
    if require_torch and torch is None:
        findings.append({
            "check": "runtime_torch_unavailable",
            "hook": "environment",
            "message": (
                "torch is unavailable for live bfloat16/Tensor hook probing "
                f"(--require-torch set): {TORCH_IMPORT_ERROR or 'import failed'}"
            ),
        })
    ast_hooks = {f.get("hook") for f in findings}
    deferred = []
    if np is not None or torch is not None:
        rt_findings, deferred = check_runtime_readonly(golden_path, skip_hooks=ast_hooks, output_specs=output_specs)
        findings.extend(rt_findings)
    return findings, deferred


def check_golden_readonly(
    golden_path: Path,
    num_outputs=None,
    require_torch: bool = False,
    output_specs=None,
) -> list:
    findings, _ = check_golden_readonly_detailed(
        golden_path,
        output_specs=output_specs,
        num_outputs=num_outputs,
        require_torch=require_torch,
    )
    return findings


def _runtime_mode() -> str:
    parts = ["ast"]
    if np is not None:
        parts.append("numpy")
    if torch is not None:
        parts.append("torch")
    return "+".join(parts) if len(parts) > 1 else "ast-only"


def _emit_report(args, golden_path: Path, findings: list, deferred: list) -> None:
    status = "PASS" if not findings else "FAIL"
    mode = _runtime_mode()
    if args.json:
        payload = {
            "status": status,
            "mode": mode,
            "golden": str(golden_path),
            "findings": findings,
            "deferred_hooks": deferred,
        }
        LOG.info("%s", json.dumps(payload, indent=2))
        return
    LOG.info(
        "[check_golden_readonly] status=%s mode=%s findings=%d deferred=%d",
        status,
        mode,
        len(findings),
        len(deferred),
    )
    for item in findings:
        LOG.info("  - [%s %s] %s", item["check"], item["hook"], item["message"])
    for item in deferred:
        LOG.info("  - [deferred] %s", item)


def main(argv=None) -> int:
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--golden", required=True, help="Path to $WORK_DIR/golden.py")
    parser.add_argument("--spec", default=None, help="Optional path to $WORK_DIR/spec/spec.yaml for output specs")
    parser.add_argument("--num-outputs", type=int, default=None, help="Optional explicit operator output count")
    parser.add_argument(
        "--require-torch",
        action="store_true",
        help="Fail if torch cannot be imported for live bfloat16/Tensor hook probing",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON summary")
    args = parser.parse_args(argv)

    golden_path = Path(args.golden)
    if not golden_path.is_file():
        LOG.error("[check_golden_readonly] ERROR: file not found: %s", golden_path)
        return 2

    output_specs = None
    if args.num_outputs is not None:
        if args.num_outputs <= 0:
            LOG.error("[check_golden_readonly] ERROR: --num-outputs must be positive, got %d", args.num_outputs)
            return 2
        output_specs = tuple(_OutputSpec(f"out{i}") for i in range(args.num_outputs))
    elif args.spec is not None:
        spec_path = Path(args.spec)
        if not spec_path.is_file():
            LOG.error("[check_golden_readonly] ERROR: spec file not found: %s", spec_path)
            return 2
        try:
            output_specs = parse_spec_outputs(spec_path)
        except Exception as exc:
            LOG.error("[check_golden_readonly] ERROR: failed to parse spec outputs (%s): %s", type(exc).__name__, exc)
            return 2

    try:
        findings, deferred = check_golden_readonly_detailed(
            golden_path,
            output_specs=output_specs,
            require_torch=args.require_torch,
        )
    except Exception as exc:
        LOG.error("[check_golden_readonly] ERROR (%s): %s", type(exc).__name__, exc)
        return 2

    _emit_report(args, golden_path, findings, deferred)
    return 0 if not findings else 1


if __name__ == "__main__":
    sys.exit(main())
