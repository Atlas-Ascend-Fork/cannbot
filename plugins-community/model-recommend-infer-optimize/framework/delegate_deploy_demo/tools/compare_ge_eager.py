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
"""GE 落盘输出 vs pt2 eager (NPU) 对拍: 精度门禁第二层, 整型看逐位/集合一致率, 浮点看 max|abs|。"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys

import numpy as np
import torch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from compare_pt2_parity import build_args, load_for_npu, pick_device

log = logging.getLogger(__name__)


def _cmp_int(ea, ge) -> bool:
    neq = int((ea == ge).sum())
    sa, sb = set(ea.flatten().tolist()), set(ge.flatten().tolist())
    jac = len(sa & sb) / max(len(sa | sb), 1)
    bit = bool(np.array_equal(ea, ge))
    log.info("  逐位相同   : %s  (%d/%d)", bit, neq, ea.size)
    log.info("  集合 Jaccard: %.6f", jac)
    return bit or jac >= 0.999


def _cmp_float(ea, ge) -> bool:
    d = np.abs(ea.astype(np.float64) - ge.astype(np.float64))
    bit = bool(np.array_equal(ea, ge))
    log.info("  逐位相同   : %s", bit)
    log.info("  max|abs|   : %.6e   mean|abs|: %.6e", d.max(), d.mean())
    log.info(
        "  排序后 max|abs|: %.6e",
        np.abs(np.sort(ea, axis=None) - np.sort(ge, axis=None)).max(),
    )
    log.info(
        "  值域 eager : [%.4f, %.4f]  GE: [%.4f, %.4f]",
        ea.min(),
        ea.max(),
        ge.min(),
        ge.max(),
    )
    return bool(d.max() <= 1e-3)


def _compare_one(t, bpath: str, name: str) -> bool:
    ea = t.numpy()
    ge = np.fromfile(bpath, dtype=ea.dtype)
    log.info("\n[%s] shape=%s dtype=%s", name, ea.shape, ea.dtype)
    if ge.size != ea.size:
        log.info(
            "  [FAIL] 元素数不符: eager %d vs %s %d (文件字节 %d)",
            ea.size,
            bpath,
            ge.size,
            ge.nbytes,
        )
        return False
    ge = ge.reshape(ea.shape)
    ok = _cmp_int(ea, ge) if ea.dtype.kind in "iu" else _cmp_float(ea, ge)
    log.info("  → %s", "OK" if ok else "FAIL")
    return ok


def main() -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("pt2", help="pt2 路径 (与 GE 侧 epair 同源, 如 model_norm.pt2)")
    p.add_argument(
        "bins", nargs="+", help="GE 落盘输出 (按序: output_0.bin output_1.bin ...)"
    )
    p.add_argument("--pack", default="input_pack", help="真实输入包目录")
    a = p.parse_args()

    dev = pick_device(None)
    torch.npu.set_device(dev.index)
    free, total = torch.npu.mem_get_info(dev.index)
    log.info("device=%s (free=%.1fGiB/%.1fGiB)", dev, free / 1024**3, total / 1024**3)

    log.info("\n=== 加载 pt2 + 真实输入 ===")
    ep, ph, w, ui, uo = load_for_npu(a.pt2, dev)
    with open(os.path.join(a.pack, "input_name_mapping.json")) as f:
        mapping = json.load(f)
    npz = np.load(os.path.join(a.pack, "inputs.npz"))
    sem = {e["pt2_name"]: e["semantic_name"] for e in mapping}
    args = build_args(ph, w, ep, npz, sem, dev)
    log.info(
        "输入: %d 个真实张量 (%s/inputs.npz) + %d 个权重/常量", len(ui), a.pack, len(w)
    )

    log.info("\n=== 运行 pt2 eager (NPU) ===")
    with torch.no_grad():
        outs = ep.graph_module(*args)
    outs = list(outs) if isinstance(outs, (tuple, list)) else [outs]
    outs = [t.detach().clone().cpu() for t in outs]

    if len(outs) != len(a.bins):
        log.error("[FAIL] 输出个数不符: eager %d vs GE 落盘 %d", len(outs), len(a.bins))
        return 1

    log.info("\n%s", "=" * 74)
    log.info("逐位/趋势对拍 (eager vs GE 落盘输出)")
    log.info("%s", "=" * 74)
    all_ok = all(
        _compare_one(t, bpath, uo[i] if i < len(uo) else f"out{i}")
        for i, (t, bpath) in enumerate(zip(outs, a.bins))
    )
    log.info("\n%s", "=" * 74)
    log.info(
        "结论: %s",
        "OK — GE 与 pt2 eager 数值打通" if all_ok else "FAIL — 存在差异, 见上",
    )
    log.info("%s", "=" * 74)
    return 0 if all_ok else 2


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    raise SystemExit(main())
