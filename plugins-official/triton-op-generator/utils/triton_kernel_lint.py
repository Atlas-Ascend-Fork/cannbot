#!/usr/bin/env python3
# ----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# ----------------------------------------------------------------------------------------------------------

"""静态预检 Triton-Ascend kernel，不导入或执行待检代码。"""

import argparse
import ast
import json
import logging
import math
import os
import stat
import sys
from pathlib import Path

UB_BYTES = 196608
REDUCTIONS = {"tl.sum", "tl.max", "tl.min"}
SENSITIVE = REDUCTIONS | {"tl.exp", "tl.log", "tl.math.exp"}


def _issue(rule, level, line, fn, msg):
    return dict(rule=rule, severity=level, line=line, function=fn, message=msg)


def _text(node):
    return ast.unparse(node) if node else ""


def _loop_writes(loop):
    # 包含 load 之后的指针更新和同址写入。
    names, stores = set(), set()
    for node in ast.walk(loop):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.add(node.id)
        elif isinstance(node, ast.Call) and _text(node.func) == "tl.store":
            stores.add(_text(_arg(node, "pointer", 0)))
    return names, stores


def _arg(call, name, pos=None):
    if pos is not None and len(call.args) > pos:
        return call.args[pos]
    return next((kw.value for kw in call.keywords if kw.arg == name), None)


def _integer(node):
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        value = _integer(node.operand)
        if value is not None:
            return -value if isinstance(node.op, ast.USub) else value
    return None


def _block_size(name, node, warn):
    n = _integer(node)
    if n is not None and (n < 16 or n & (n - 1)):
        msg = f"{name}={n}，建议使用不小于 16 的 2 的幂"
        warn(node, "non_power_of_two_block_size", msg)
    return n


def _blocks(fn, calls, warn):
    args = fn.args
    positional = args.posonlyargs + args.args
    defaults = [None] * (len(positional) - len(args.defaults)) + args.defaults
    calls = calls or [None]
    configs = [{} for _ in calls]
    params = zip(positional + args.kwonlyargs, defaults + args.kw_defaults)
    for i, (arg, default) in enumerate(params):
        name = arg.arg
        constexpr = "tl.constexpr" in _text(arg.annotation)
        if not (name.startswith("BLOCK") or (constexpr and "BLOCK" in name)):
            continue
        size = _block_size(name, default, warn)
        pos = i if i < len(positional) else None
        for config, call in zip(configs, calls):
            value = _arg(call, name, pos) if call else None
            config[name] = _block_size(name, value, warn) if value else size
    # 每次启动单独估算，避免拼出从未同时出现过的维度。
    return {tuple(c.items()): c for c in configs}.values()


def _width(node, widths):
    if isinstance(node, ast.Name):
        return widths.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        if 4 in (_width(node.left, widths), _width(node.right, widths)):
            return 4
    if not isinstance(node, ast.Call):
        return None
    op = _text(node.func)
    positions = {"tl.cast": 1, "tl.zeros": 1, "tl.full": 2}
    if op == "tl.where":
        x = _width(_arg(node, "x", 1), widths)
        return x if x == _width(_arg(node, "y", 2), widths) else None
    if op == "tl.dot":
        dtype = _arg(node, "out_dtype", 6)
        if not dtype:
            return _width(_arg(node, "acc", 2), widths)
    elif op.endswith(".to") or op in positions:
        dtype = _arg(node, "dtype", positions.get(op, 0))
    else:
        return None
    name = _text(dtype).removeprefix("tl.")
    if name in ("float16", "bfloat16", "fp16", "bf16"):
        return 2
    if name in ("float32", "fp32"):
        return 4
    return None


def _analyze(fn, sizes, warn):
    widths, offsets, tiles, counts = {}, {}, {}, {}

    def count(expr):
        return counts.get(expr.id if isinstance(expr, ast.Name) else expr, 0)

    def dimension(expr):
        return sizes.get(_text(expr)) or _integer(expr) or 0

    def span(expr):
        # 用 (行, 列) 追踪一维偏移和常见二维广播，0 表示长度未知。
        if isinstance(expr, ast.Name):
            return offsets.get(expr.id)
        if isinstance(expr, ast.Call):
            op = _text(expr.func)
            if op == "tl.arange":
                start = _integer(_arg(expr, "start", 0))
                end = dimension(_arg(expr, "end", 1))
                return (1, end if start == 0 else 0)
            if op in REDUCTIONS or op in ("tl.load", "tl.make_block_ptr"):
                return None
        if isinstance(expr, ast.Subscript) and _text(expr.slice) == "(:, None)":
            base = span(expr.value)
            return (base[1], 1) if base else None
        if expr:
            spans = [s for s in map(span, ast.iter_child_nodes(expr)) if s]
            if spans:
                return tuple(max(axis) if all(axis) else 0 for axis in zip(*spans))
        return None

    def record(call, elements):
        size = elements * (_width(call, widths) or 0)
        if size > 0:
            tiles[call] = size

    def check_memory(call, op, changed):
        ptr = _arg(call, "pointer", 0)
        mask = _arg(call, "mask", 1 if op == "tl.load" else 2)
        shape = span(ptr)
        if shape and _text(mask) in ("", "None"):
            msg = f"{op} 的 arange 地址缺少 mask，请检查尾块边界"
            warn(call, "unmasked_memory_access", msg)
        if op == "tl.store":
            return
        counts[call] = math.prod(shape) if shape else count(ptr)
        if changed and _text(_arg(call, "volatile", 7)) in ("", "False"):
            names, stores = changed
            refs = (n.id for n in ast.walk(call) if isinstance(n, ast.Name))
            if _text(ptr) not in stores and names.isdisjoint(refs):
                msg = "地址、mask 和 other 未变化，考虑外提 tl.load"
                warn(call, "loop_invariant_load", msg)

    def record_shape(call, op):
        block = op == "tl.make_block_ptr"
        shape = _arg(call, "block_shape", 4) if block else _arg(call, "shape", 0)
        elements = math.prod(map(dimension, getattr(shape, "elts", [shape])))
        if block:
            counts[call] = elements
        else:
            record(call, elements)

    def check_precision(call, op):
        if op == "tl.sum" and _text(_arg(call, "dtype")) == "tl.float32":
            return
        arg = "x" if op in ("tl.exp", "tl.math.exp") else "input"
        if _width(_arg(call, arg, 0), widths) == 2:
            msg = f"{op} 输入为低精度，建议先转为 tl.float32"
            warn(call, "low_precision_reduction_or_exp", msg)

    def check_dot(call, parent):
        acc = _arg(call, "acc", 2)
        if not acc and isinstance(getattr(parent, "op", None), ast.Add):
            if isinstance(parent, ast.BinOp):
                acc = parent.left if parent.right is call else parent.right
            else:
                acc = parent.target
        out = _text(_arg(call, "out_dtype", 6))
        if out != "tl.float32" and _width(acc, widths) != 4:
            msg = "tl.dot 未见显式 FP32 输出或 FP32 累加器"
            warn(call, "low_precision_reduction_or_exp", msg)

    def check_call(call, parent, changed):
        op = _text(call.func)
        if op in ("tl.load", "tl.store"):
            check_memory(call, op, changed)
            return
        if op in ("tl.zeros", "tl.full", "tl.make_block_ptr"):
            record_shape(call, op)
            return
        if op.endswith(".to") or op == "tl.cast":
            source = _arg(call, "input", 0) if op == "tl.cast" else call.func.value
            record(call, count(source))
            return
        if op == "tl.debug_barrier" and changed is not None:
            warn(call, "debug_barrier_in_loop", "循环内的屏障可能增加同步开销")
        elif op in SENSITIVE:
            check_precision(call, op)
        elif op == "tl.dot":
            check_dot(call, parent)

    def record_assignment(node):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
            if not isinstance(target, ast.Name):
                continue
            name = target.id
            if name.startswith("BLOCK"):
                sizes[name] = _block_size(name, node.value, warn)
            widths[name] = _width(node.value, widths)
            offsets[name] = span(node.value)
            counts[name] = count(node.value)

    nested_scopes = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)

    def visit(node, changed=None, parent=None):
        if isinstance(node, nested_scopes):
            return
        if isinstance(node, (ast.For, ast.While)):
            written = _loop_writes(node)
            if isinstance(node, ast.For):
                visit(node.iter, changed)
            else:
                visit(node.test, written)
            for stmt in node.body:
                visit(stmt, written)
            for stmt in node.orelse:
                visit(stmt, changed)
            return
        if isinstance(node, ast.If):
            visit(node.test, changed)
            branches(node, changed)
            return
        for child in ast.iter_child_nodes(node):
            visit(child, changed, node)
        if isinstance(node, ast.Call):
            check_call(node, parent, changed)
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            name = node.target.id
            offsets[name] = span(node)
            sizes.pop(name, None)
            counts.pop(name, None)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            record_assignment(node)

    def branches(node, changed):
        nonlocal offsets, widths, sizes, counts, tiles
        # 两支从相同状态出发，偏移保留可能的向量，互斥 tile 仅计较大的一支。
        before = offsets, widths, sizes, counts, tiles
        offsets, widths, sizes, counts, tiles = map(dict.copy, before)
        for stmt in node.body:
            visit(stmt, changed)
        spans, types, blocks, elements, costs = offsets, widths, sizes, counts, tiles
        offsets, widths, sizes, counts, tiles = before
        for stmt in node.orelse:
            visit(stmt, changed)
        for name, shape in spans.items():
            other = offsets.get(name)
            if shape and (not other or math.prod(shape) > math.prod(other)):
                offsets[name] = shape
        widths = dict(types.items() & widths.items())
        sizes = dict(blocks.items() & sizes.items())
        counts = dict(elements.items() & counts.items())
        tiles = max(costs, tiles, key=lambda t: sum(t.values()))

    for stmt in fn.body:
        visit(stmt)
    return tiles


def _check_kernel(fn, calls, budget):
    issues = {}

    def warn(node, rule, message):
        issues[node, rule] = _issue(rule, "warning", node.lineno, fn.name, message)

    configs = _blocks(fn, calls, warn)
    estimates = (_analyze(fn, config, warn) for config in configs)
    tiles = max(estimates, key=lambda t: sum(t.values()))
    total = sum(tiles.values())
    if tiles and total > budget:
        exprs = ", ".join(map(_text, tiles))
        msg = f"静态 tile 合计约 {total} 字节，超过 UB 预算 {budget} 字节：{exprs}"
        warn(next(iter(tiles)), "ub_tile_pressure", msg)
    return issues.values()


def _import_aliases(node):
    modules = {"triton": "triton", "triton.language": "tl"}
    out = {}
    for alias in node.names:
        mapped = modules.get(alias.name)
        if alias.asname and mapped is not None:
            out[alias.asname] = mapped
    return out


def lint_source(
    source: str, filename: str = "<string>", ub_bytes: int = UB_BYTES
) -> list[dict]:
    try:
        tree = ast.parse(source, filename)
    except SyntaxError as exc:
        return [_issue("syntax_error", "error", exc.lineno or 1, "", exc.msg)]
    issues, calls, functions, aliases = [], {}, [], {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and node in tree.body:
            aliases.update(_import_aliases(node))
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            node.value.id = aliases.get(node.value.id, node.value.id)
        if isinstance(node, ast.FunctionDef):
            functions.append(node)
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Subscript):
                func = func.value
            if isinstance(func, ast.Name):
                calls.setdefault(func.id, []).append(node)
    for fn in functions:
        if any(
            _text(d.func if isinstance(d, ast.Call) else d) in ("jit", "triton.jit")
            for d in fn.decorator_list
        ):
            issues.extend(_check_kernel(fn, calls.get(fn.name, []), ub_bytes))
    return sorted(issues, key=lambda issue: issue["line"])


def lint_file(path, ub_bytes=UB_BYTES) -> dict:
    source = Path(path).read_text(encoding="utf-8-sig")
    return {"file": str(path), "diagnostics": lint_source(source, str(path), ub_bytes)}


def _emit(msg):
    logger = logging.getLogger("triton_kernel_lint.cli")
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.handlers[:] = [handler]
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.info("%s", msg)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--ub-bytes", type=int, default=UB_BYTES)
    parser.add_argument("--strict", action="store_true", help="发现告警时也返回 1")
    args = parser.parse_args()
    reports, paths = [], []

    def error(exc, path=None):
        issue = _issue("io_error", "error", 1, "", str(exc))
        file = path or exc.filename or args.path
        reports.append({"file": str(file), "diagnostics": [issue]})

    try:
        if args.path.is_dir():
            for root, dirs, files in os.walk(args.path, onerror=error):
                dirs[:] = [d for d in dirs if d != "__pycache__"]
                paths.extend(Path(root) / f for f in files if f.endswith(".py"))
        else:
            paths.append(args.path)
    except OSError as exc:
        error(exc)
    for path in sorted(paths):
        try:
            if path == args.path or stat.S_ISREG(path.stat().st_mode):
                reports.append(lint_file(path, args.ub_bytes))
        except (OSError, UnicodeError) as exc:
            error(exc, path)
    if args.json:
        _emit(json.dumps(reports, ensure_ascii=False))
    failed = False
    for report in reports:
        for issue in report["diagnostics"]:
            failed |= args.strict or issue["severity"] == "error"
            if not args.json:
                fmt = "{file}:{line} {severity} {rule} {function} {message}"
                _emit(fmt.format(**report, **issue))
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
