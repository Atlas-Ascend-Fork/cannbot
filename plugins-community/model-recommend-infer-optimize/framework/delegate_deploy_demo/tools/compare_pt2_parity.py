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
"""两个 pt2 的逐位对拍: 真实输入在 NPU eager 运行, 验证图改写前后输出逐位一致 (已处理 CPU 导出 pt2 上 NPU 的 device 适配)。"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time

os.environ.setdefault("TORCH_DEVICE_BACKEND_AUTOLOAD", "0")
os.environ.setdefault("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np
import torch
import torch_npu  # noqa: F401  (注册 npu device)

from normalize_pt2 import remove_assert_tensor_metadata

log = logging.getLogger(__name__)


def pick_device(req: str | None) -> torch.device:
    if req:
        return torch.device(req)
    best, best_free = 0, -1
    for i in range(torch.npu.device_count()):
        free, _ = torch.npu.mem_get_info(i)
        if free > best_free:
            best_free, best = free, i
    return torch.device(f"npu:{best}")


def load_for_npu(path: str, dev: torch.device):
    """加载 pt2 并改写成可在 NPU 上 eager 执行的形式。"""
    ep = torch.export.load(path)
    n_assert = remove_assert_tensor_metadata(ep)
    n_kw = n_arg = 0
    for n in ep.graph.nodes:
        if n.op != "call_function":
            continue
        kw = dict(n.kwargs)  # 坑 2: factory op 的 device kwarg
        if isinstance(kw.get("device"), torch.device) and kw["device"].type == "cpu":
            kw["device"] = dev
            n.kwargs = kw
            n_kw += 1
        args = list(n.args)  # 坑 3: to.device(x, cpu, dt)
        hit = False
        for i, v in enumerate(args):
            if isinstance(v, torch.device) and v.type == "cpu":
                args[i] = dev
                hit = True
        if hit:
            n.args = tuple(args)
            n_arg += 1
    ep.graph.lint()
    ep.graph_module.recompile()

    sig = ep.graph_signature
    w = dict(sig.inputs_to_parameters)  # 坑 4: 走 lifted graph_module
    w.update(sig.inputs_to_buffers)
    ph = [n.name for n in ep.graph.nodes if n.op == "placeholder"]
    log.info(
        "  [%s] assert -%d, factory device %d, to.device(cpu) %d, "
        "placeholder %d (权重/常量 %d)",
        os.path.basename(path),
        n_assert,
        n_kw,
        n_arg,
        len(ph),
        len(w),
    )
    return ep, ph, w, list(sig.user_inputs), list(sig.user_outputs)


def build_args(ph, w, ep, npz, sem, dev):
    out = []
    for n in ph:
        if n in w:
            out.append(ep.state_dict[w[n]].to(dev))
        else:
            out.append(torch.from_numpy(npz[sem[n]]).to(dev))
    return out


def run(ep, args, tag, dev):
    torch.npu.synchronize(dev)
    t0 = time.perf_counter()
    with torch.no_grad():
        out = ep.graph_module(*args)
    torch.npu.synchronize(dev)
    dt = (time.perf_counter() - t0) * 1000
    log.info("  [%s] NPU eager 单次 %.1f ms", tag, dt)
    flat = list(out) if isinstance(out, (tuple, list)) else [out]
    return [t.detach().clone().cpu() for t in flat], dt


def report(name, a, b) -> bool:
    """逐位对拍单个输出, 返回是否一致。"""
    log.info("\n[%s] shape=%s dtype=%s", name, tuple(a.shape), a.dtype)
    if a.shape != b.shape or a.dtype != b.dtype:
        log.info(
            "  ✗ shape/dtype 不一致: %s/%s vs %s/%s",
            tuple(a.shape),
            a.dtype,
            tuple(b.shape),
            b.dtype,
        )
        return False
    if a.dtype in (torch.int64, torch.int32, torch.bool):
        return _report_int(a, b)
    return _report_float(a, b)


def _report_int(a, b) -> bool:
    neq = int((a == b).sum())
    bit = bool(torch.equal(a, b))
    log.info("  逐位相同   : %s", bit)
    log.info("  相同元素   : %d/%d  (%.2f%%)", neq, a.numel(), 100 * neq / a.numel())
    if bit:
        return bit
    d = (a != b).nonzero().flatten()[:8]
    log.info("  差异位置   : %s", d.tolist())
    log.info("    A: %s", a.flatten()[d].tolist())
    log.info("    B: %s", b.flatten()[d].tolist())
    sa, sb = set(a.flatten().tolist()), set(b.flatten().tolist())
    log.info("  集合相同   : %s  Jaccard=%.6f", sa == sb, len(sa & sb) / len(sa | sb))
    return bit


def _report_float(a, b) -> bool:
    af, bf = a.float(), b.float()
    ad = (af - bf).abs()
    bit = bool(torch.equal(a, b))
    log.info("  逐位相同   : %s", bit)
    log.info("  max|abs|   : %.6e   mean|abs|: %.6e", ad.max().item(), ad.mean().item())
    log.info("  max|rel|   : %.6e", (ad / af.abs().clamp_min(1e-12)).max().item())
    log.info("  值域 A     : [%.6f, %.6f]", af.min().item(), af.max().item())
    log.info("  值域 B     : [%.6f, %.6f]", bf.min().item(), bf.max().item())
    return bit


def _compare_outputs(oa, ob, uo_a, orig: str, patched: str) -> bool:
    log.info("\n%s", "=" * 74)
    log.info("逐位对拍 (%s  vs  %s)", os.path.basename(orig), os.path.basename(patched))
    log.info("%s", "=" * 74)
    ok = all(
        report(uo_a[i] if i < len(uo_a) else f"out{i}", x, y)
        for i, (x, y) in enumerate(zip(oa, ob))
    )
    log.info("\n%s", "=" * 74)
    log.info("结论: %s", "OK 逐位完全一致 (bit-exact)" if ok else "FAIL 存在差异, 见上")
    log.info("%s", "=" * 74)
    return ok


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("orig", help="原模型 pt2")
    p.add_argument("patched", help="改写后 pt2")
    p.add_argument(
        "--pack",
        default="input_pack",
        help="真实输入目录 (含 inputs.npz + input_name_mapping.json)",
    )
    p.add_argument("--device", default=None, help="NPU 设备 (默认自动选最空闲)")
    a = p.parse_args(argv)

    dev = pick_device(a.device)
    torch.npu.set_device(dev.index)
    free, total = torch.npu.mem_get_info(dev.index)
    log.info("device=%s (free=%.1fGiB/%.1fGiB)", dev, free / 1024**3, total / 1024**3)

    with open(os.path.join(a.pack, "input_name_mapping.json")) as f:
        mapping = json.load(f)
    npz = np.load(os.path.join(a.pack, "inputs.npz"))
    sem = {e["pt2_name"]: e["semantic_name"] for e in mapping}

    log.info("\n=== 加载 ===")
    ep_a, ph_a, w_a, ui_a, uo_a = load_for_npu(a.orig, dev)
    ep_b, ph_b, w_b, ui_b, uo_b = load_for_npu(a.patched, dev)
    if ui_a != ui_b or uo_a != uo_b or ph_a != ph_b:
        log.error("[FAIL] 两个 pt2 的输入/输出签名不一致, 无法对拍")
        return 1

    args_a = build_args(ph_a, w_a, ep_a, npz, sem, dev)
    args_b = build_args(ph_b, w_b, ep_b, npz, sem, dev)
    log.info(
        "输入: %d 个真实张量 (%s/inputs.npz) + %d 个权重/常量",
        len(ui_a),
        a.pack,
        len(w_a),
    )

    log.info("\n=== 运行 A (orig) ===")
    oa, ta = run(ep_a, args_a, "A", dev)
    log.info("=== 运行 B (patched) ===")
    ob, tb = run(ep_b, args_b, "B", dev)
    log.info(
        "\n  eager 墙钟: A %.1f ms vs B %.1f ms  (%.2fx)", ta, tb, ta / max(tb, 1e-9)
    )
    log.info("  输出节点: %s", uo_a)

    ok = _compare_outputs(oa, ob, uo_a, a.orig, a.patched)
    return 0 if ok else 2


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    sys.exit(main())
