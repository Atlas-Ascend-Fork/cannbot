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
"""pt2 图规范化 (pt2 → pt2): 删除 _assert_tensor_metadata guard 并统一 eq 两侧 dtype, 幂等, 产出 *_norm.pt2。"""

from __future__ import annotations

import logging
import os
import sys

os.environ.setdefault("TORCH_DEVICE_BACKEND_AUTOLOAD", "0")
os.environ.setdefault("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")

import torch

log = logging.getLogger(__name__)

_ASSERT_TARGET = getattr(torch.ops.aten, "_assert_tensor_metadata").default
_EQ_TARGET = torch.ops.aten.eq.Tensor

_INT_DTYPES = {
    torch.int8,
    torch.int16,
    torch.int32,
    torch.int64,
    torch.uint8,
    torch.uint16,
    torch.uint32,
    torch.uint64,
}


def remove_assert_tensor_metadata(ep: torch.export.ExportedProgram) -> int:
    """移除 aten._assert_tensor_metadata guard 节点 (无计算语义, GE/torchair 拒绝)。"""
    removed = 0
    for node in list(ep.graph.nodes):
        if node.op == "call_function" and node.target is _ASSERT_TARGET:
            ep.graph.erase_node(node)
            removed += 1
    if removed:
        ep.graph.lint()
        ep.graph_module.recompile()
    return removed


def fix_eq_dtype_mismatch(ep: torch.export.ExportedProgram) -> int:
    """修复 aten.eq.Tensor 两输入 dtype 不一致 (torchair eq 转换器要求两边同 dtype)。"""
    graph = ep.graph
    fixed = 0
    for node in list(graph.nodes):
        if node.op != "call_function" or node.target is not _EQ_TARGET:
            continue
        a, b = node.args[0], node.args[1]
        av, bv = a.meta.get("val"), b.meta.get("val")
        if av is None or bv is None or av.dtype == bv.dtype:
            continue
        if av.dtype in _INT_DTYPES and bv.dtype in _INT_DTYPES:
            tgt = torch.int32
        else:
            tgt = torch.result_type(av, bv)
        with graph.inserting_before(node):
            if av.dtype != tgt:
                na = graph.call_function(torch.ops.aten.to.dtype, (a, tgt))
                na.meta["val"] = av.to(tgt)
                a = na
            if bv.dtype != tgt:
                nb = graph.call_function(torch.ops.aten.to.dtype, (b, tgt))
                nb.meta["val"] = bv.to(tgt)
                b = nb
        node.args = (a, b)
        fixed += 1
    if fixed:
        graph.lint()
        ep.graph_module.recompile()
    return fixed


def normalize(ep: torch.export.ExportedProgram) -> tuple[int, int]:
    """返回 (移除的 assert 节点数, 修复的 eq 数)。"""
    return remove_assert_tensor_metadata(ep), fix_eq_dtype_mismatch(ep)


def count_issues(ep: torch.export.ExportedProgram) -> tuple[int, int]:
    """只统计不修改, 供 convert_pt2_to_epair.py 做转换前体检。"""
    n_assert = sum(
        1
        for n in ep.graph.nodes
        if n.op == "call_function" and n.target is _ASSERT_TARGET
    )
    n_eq = 0
    for n in ep.graph.nodes:
        if n.op != "call_function" or n.target is not _EQ_TARGET:
            continue
        a, b = n.args[0], n.args[1]
        av, bv = a.meta.get("val"), b.meta.get("val")
        if av is not None and bv is not None and av.dtype != bv.dtype:
            n_eq += 1
    return n_assert, n_eq


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    argv = argv or sys.argv[1:]
    if len(argv) < 1:
        log.error(__doc__)
        return 1
    in_path = argv[0]
    out_path = (
        argv[1] if len(argv) > 1 else (os.path.splitext(in_path)[0] + "_norm.pt2")
    )

    log.info("[normalize] load: %s", in_path)
    ep = torch.export.load(in_path)

    n_assert, n_eq = normalize(ep)
    log.info("[normalize] removed %d _assert_tensor_metadata node(s)", n_assert)
    if n_eq:
        log.info("[normalize] fixed %d eq dtype mismatch (统一为 int32)", n_eq)
        log.info("[normalize]   ^ 正解是在模型源码里把两侧 id 列 dtype 统一")
    if n_assert == 0 and n_eq == 0:
        log.info("[normalize] 图已规范化, 无需改动")

    torch.export.save(ep, out_path)
    log.info("[normalize] saved: %s (%d bytes)", out_path, os.path.getsize(out_path))
    return 0


if __name__ == "__main__":
    sys.exit(main())
