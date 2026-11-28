#!/usr/bin/env python3
# Copyright 2026 Huawei Technologies Co., Ltd
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""pt2 → epair 转换前预检 (诊断, 不修图): 一次性列出全图缺失/STUB converter 与守卫链等潜在阻塞点。"""

from __future__ import annotations

import argparse
import importlib
import inspect
import json
import logging
import operator
import os
import sys
from collections import Counter, defaultdict

os.environ.setdefault("TORCH_DEVICE_BACKEND_AUTOLOAD", "0")
os.environ.setdefault("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")

# ---- torchair 自动探测 (与 convert_pt2_to_epair.py 一致) ----
try:
    import torchair
except ImportError:
    _p = os.environ.get("TORCHAIR_PATH")
    if _p:
        sys.path.insert(0, _p)
    else:
        import torch_npu

        _d = os.path.join(os.path.dirname(torch_npu.__file__), "dynamo")
        if os.path.isdir(os.path.join(_d, "torchair")):
            sys.path.insert(0, _d)
    import torchair  # noqa: F401

import torch

log = logging.getLogger(__name__)

# 比较类 builtin: 在导出图里只作为 unbacked SymInt 的守卫表达式出现 (喂给 _assert_scalar)
_CMP_BUILTINS = {operator.ge, operator.le, operator.gt, operator.lt}
# item 类: unbacked SymInt 的来源 (data-dependent shape)
_ITEM_SOURCES = {
    torch.ops.aten.item.default,
    getattr(torch.ops.aten, "_local_scalar_dense").default,
}
# 死守卫类: 无计算语义, 需 no-op converter
_GUARD_SINKS = {
    getattr(torch.ops.aten, "_assert_scalar").default,
    torch.ops.aten.sym_constrain_range_for_size.default,
    torch.ops.aten.sym_constrain_range.default,
}


def _decompose(ep):
    """复现 torchair 转换的第一步 (run_decompositions), 使扫描结果与实际转换一致。"""
    from torchair._utils import add_npu_patch, get_npu_default_decompositions
    from torchair.configs.compiler_config import CompilerConfig

    d = get_npu_default_decompositions()
    add_npu_patch(d, CompilerConfig())
    try:
        return ep.run_decompositions(decomp_table=d)
    except Exception as e:  # 分解失败不致命, 退回原图继续扫描
        log.warning(
            "[warn] run_decompositions 失败, 用原图扫描: %s: %s", type(e).__name__, e
        )
        return ep


def _converter_of(target):
    """返回 (converter_or_None, origin)。origin ∈ {explicit, dict, None}。不触发自动生成 (其结果依赖构图上下文, 离线不可靠)。"""
    from torchair._ge_concrete_graph.fx2ge_converter import _CONVERTERS

    c = getattr(target, "_ge_converter", None)
    if c is not None:
        return c, "explicit"
    c = _CONVERTERS.get(target)
    if c is not None:
        return c, "dict"
    return None, None


def _is_stub(conv) -> bool:
    """converter 是否为「纯桩」: 去掉 docstring 后函数体只剩一条 raise NotImplementedError。

    用 AST 精确判定, 避免误报——很多 converter (如 aten.embedding) 主体是真实实现,
    只在 `if scale_grad_by_freq:` 等分支里条件性 raise, 那不是阻塞。
    适配前的 aten.item / narrow / _local_scalar_dense 才是「整函数体就是一个 raise」的纯桩。
    """
    import ast
    import textwrap

    orig = getattr(conv, "__wrapped__", conv)
    try:
        src = textwrap.dedent(inspect.getsource(orig))
    except (OSError, TypeError):
        return False
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return False
    fn = next((nd for nd in ast.walk(tree) if isinstance(nd, ast.FunctionDef)), None)
    if fn is None:
        return False
    body = fn.body
    first_is_docstring = (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    )
    if first_is_docstring:
        body = body[1:]  # 去掉 docstring
    return len(body) == 1 and isinstance(body[0], ast.Raise)


def _is_unbacked_symint(v) -> bool:
    """unbacked SymInt 判定: torch 用 'u' 前缀命名 unbacked 符号 (backed 为 's0'...)。
    不同 torch 版本 SymNode.is_backed 属性不稳定, 故用符号名约定 + item 来源兜底。"""
    if not isinstance(v, torch.SymInt):
        return False
    node = getattr(v, "node", None)
    backed = getattr(node, "is_backed", None)
    if backed is not None:
        return not backed
    return str(v).startswith("u")


def _guard_adaptation() -> dict:
    """检查守卫适配是否已就位 (用于区分「全新环境」与「已适配环境」)。"""
    status = {}
    for t in (
        getattr(torch.ops.aten, "_assert_scalar").default,
        torch.ops.aten.sym_constrain_range_for_size.default,
    ):
        conv, _ = _converter_of(t)
        status[str(t)] = bool(conv is not None and not _is_stub(conv))
    try:
        from torchair.core._concrete_graph import ValuePack

        status["ValuePack.__ge__/__le__/__gt__/__lt__"] = all(
            hasattr(ValuePack, m) for m in ("__ge__", "__le__", "__gt__", "__lt__")
        )
    except Exception:
        status["ValuePack.__ge__/__le__/__gt__/__lt__"] = False
    return status


def _classify_nodes(graph) -> dict:
    """遍历图节点, 按 STUB/无 converter/守卫/item 分类计数。"""
    stub = Counter()  # A 类硬阻塞: 有 converter 但 NotImplementedError
    no_converter = Counter()  # 无显式 converter (转换时靠分解/自动生成/mock, 需确认)
    guard_cmp = Counter()  # B 类: builtin 比较守卫
    guard_sink = Counter()  # B 类: _assert_scalar / sym_constrain_*
    item_nodes = []  # unbacked symint 来源
    unbacked_syms = set()

    for n in graph.nodes:
        if n.op != "call_function":
            continue
        t = n.target
        val = n.meta.get("val")
        if _is_unbacked_symint(val):
            unbacked_syms.add(str(val))

        if t in _CMP_BUILTINS:
            guard_cmp[t.__name__] += 1
            continue
        if t in _GUARD_SINKS:
            guard_sink[str(t)] += 1
            continue
        if t in _ITEM_SOURCES:
            item_nodes.append(n.name)
            if isinstance(val, torch.SymInt):
                unbacked_syms.add(str(val))  # item 的输出必为 unbacked symint
            # item 自身也要有 converter, 继续走下面的分类
        if not isinstance(t, torch.ops.OpOverload):
            continue  # getitem 等 builtin 由 ValuePack/解释器处理, 非 converter 范畴

        conv, _ = _converter_of(t)
        if conv is None:
            no_converter[str(t)] += 1
        elif _is_stub(conv):
            stub[str(t)] += 1

    return {
        "stub": stub,
        "no_converter": no_converter,
        "guard_cmp": guard_cmp,
        "guard_sink": guard_sink,
        "item_nodes": item_nodes,
        "unbacked_syms": sorted(unbacked_syms),
    }


def _collect_item_guards(graph) -> dict:
    """item → unbacked symint → 守卫链 关联分析。"""
    item_to_guards = defaultdict(list)
    for n in graph.nodes:
        if n.op != "call_function" or n.target not in _ITEM_SOURCES:
            continue
        for u in n.users:
            if u.target in _CMP_BUILTINS or u.target in _GUARD_SINKS:
                item_to_guards[n.name].append(str(u.target))
    return dict(item_to_guards)


def diagnose(ep) -> dict:
    importlib.import_module("torchair._ge_concrete_graph.ge_converter")

    graph = _decompose(ep).graph_module.graph
    r = _classify_nodes(graph)
    r["item_to_guards"] = _collect_item_guards(graph)
    r["guard_adapted"] = _guard_adaptation()
    return r


def _print_stub_section(r: dict) -> None:
    n = sum(r["stub"].values())
    log.info(
        "\n[A] STUB 算子 (有 converter 但 raise NotImplementedError)"
        " —— 硬阻塞, 必须补实现: %d 处",
        n,
    )
    if not r["stub"]:
        log.info("      (无)")
        return
    for k, v in r["stub"].most_common():
        log.info("      %4d× %s", v, k)


def _print_guard_section(r: dict) -> None:
    log.info(
        "\n[B] 守卫节点 (unbacked SymInt 的 data-dependent shape 守卫) —— 需 no-op 适配:"
    )
    log.info(
        "      builtin 比较 operator.ge/le/gt/lt : %d 处 %s",
        sum(r["guard_cmp"].values()),
        dict(r["guard_cmp"]) if r["guard_cmp"] else "",
    )
    log.info(
        "      _assert_scalar / sym_constrain_*  : %d 处", sum(r["guard_sink"].values())
    )
    items = r["item_nodes"]
    log.info(
        "      item 来源节点 (unbacked symint)   : %d 个 %s%s",
        len(items),
        items[:8],
        " ..." if len(items) > 8 else "",
    )
    syms = r["unbacked_syms"]
    log.info(
        "      unbacked symint 符号              : %s%s",
        syms[:12],
        " ..." if len(syms) > 12 else "",
    )
    if sum(r["guard_cmp"].values()) + sum(r["guard_sink"].values()) > 0:
        log.info("      适配状态:")
        for k, v in r.get("guard_adapted", {}).items():
            log.info("        [%s] %s", "✓已适配" if v else "✗待补", k)
    if r["item_to_guards"]:
        log.info("      item → 守卫链:")
        for it, gs in list(r["item_to_guards"].items())[:8]:
            log.info("        %s -> %s", it, Counter(gs))


def _print_noconv_section(r: dict) -> None:
    n = sum(r["no_converter"].values())
    log.info(
        "\n[C] 无显式 converter 的算子"
        " (转换时靠 分解/自动生成/mock, 不一定失败, 需确认): %d 处",
        n,
    )
    if not r["no_converter"]:
        log.info("      (无)")
        return
    for k, v in r["no_converter"].most_common(20):
        log.info("      %4d× %s", v, k)
    extra = len(r["no_converter"]) - 20
    if extra > 0:
        log.info("      ... 另有 %d 种", extra)


def _print_conclusion(r: dict) -> int:
    hard = sum(r["stub"].values())
    guard = sum(r["guard_cmp"].values()) + sum(r["guard_sink"].values())
    guard_ok = guard == 0 or all(r.get("guard_adapted", {}).values())
    log.info("\n%s\n结论:", "-" * 72)
    if hard == 0 and guard_ok:
        log.info(
            "  ✓ 无 STUB 硬阻塞; 守卫节点为空或已适配 → 可直接 convert_pt2_to_epair.py"
        )
    else:
        if hard:
            log.info("  ✗ 有 %d 处 STUB 算子, 转换必崩", hard)
            log.info("    → 先按 reference/PT2_CONVERT_ADAPTATION.md 补 converter")
        if guard and not guard_ok:
            log.info("  ✗ 有 %d 处守卫节点 (data-dependent 动态 shape) 尚未适配", guard)
            log.info(
                "    → 需 no-op converter + ValuePack 比较支持,"
                " 详见 reference/PT2_CONVERT_ADAPTATION.md"
            )
        elif guard:
            log.info(
                "  ✓ %d 处守卫节点已适配 (no-op converter + ValuePack 比较)", guard
            )
        if r["no_converter"]:
            log.info(
                "  ? 另有 %d 处无显式 converter, 多数会被分解/自动生成,"
                " 转换时若报错再针对性补",
                sum(r["no_converter"].values()),
            )
    log.info("%s\n", "-" * 72)
    return 0 if (hard == 0 and guard_ok) else 2


def _print_report(r: dict, pt2: str) -> int:
    log.info(
        "\n%s\nge_converter 预检报告: %s\n%s", "=" * 72, os.path.basename(pt2), "=" * 72
    )
    _print_stub_section(r)
    _print_guard_section(r)
    _print_noconv_section(r)
    return _print_conclusion(r)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="pt2 转 epair 前的 ge_converter 缺失预检")
    ap.add_argument("pt2", help="待检查的 .pt2 (建议先用 normalize_pt2.py 规范化)")
    ap.add_argument("--json", help="把报告另存为 JSON")
    a = ap.parse_args(argv)

    log.info("[diagnose] load: %s", a.pt2)
    ep = torch.export.load(a.pt2)
    r = diagnose(ep)
    if a.json:
        with open(a.json, "w") as f:
            json.dump(
                {k: (dict(v) if isinstance(v, Counter) else v) for k, v in r.items()},
                f,
                indent=2,
                ensure_ascii=False,
            )
        log.info("[diagnose] JSON saved: %s", a.json)
    return _print_report(r, a.pt2)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    sys.exit(main())
