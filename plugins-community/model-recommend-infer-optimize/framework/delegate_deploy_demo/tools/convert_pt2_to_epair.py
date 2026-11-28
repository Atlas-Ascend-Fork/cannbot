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
"""pt2 → epair 纯转换: 不修图, 未规范化的 pt2 直接报错并指向 normalize_pt2.py。"""

from __future__ import annotations

import logging
import os
import sys

os.environ.setdefault("TORCH_DEVICE_BACKEND_AUTOLOAD", "0")
os.environ.setdefault("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")

# ---- torchair 自动探测 (torch_delegate 的 TorchAirGEConverter 依赖) ----
try:
    import torchair
except ImportError:
    _torchair_path = os.environ.get("TORCHAIR_PATH")
    if _torchair_path:
        sys.path.insert(0, _torchair_path)
    else:
        import torch_npu

        _dynamo_dir = os.path.join(os.path.dirname(torch_npu.__file__), "dynamo")
        if os.path.isdir(os.path.join(_dynamo_dir, "torchair")):
            sys.path.insert(0, _dynamo_dir)
    import torchair  # noqa: F401

import torch
import torch_delegate as td

import normalize_pt2

log = logging.getLogger(__name__)


def check_normalized(ep: torch.export.ExportedProgram, pt2_path: str) -> str | None:
    """转换前体检: 未规范化的 pt2 返回错误说明, 已规范化返回 None。

    不在这里帮忙修图 —— 修图属于导出阶段的职责; 提前报错是为了避免把问题
    拖到 torchair 深处, 变成难懂的 "Inputs data type mismatch" 之类报错。
    """
    n_assert, n_eq = normalize_pt2.count_issues(ep)
    if n_assert == 0 and n_eq == 0:
        return None
    msg = [f"[convert] 错误: {pt2_path} 未规范化, 拒绝转换"]
    if n_assert:
        msg.append(
            f"          - {n_assert} 个 aten._assert_tensor_metadata guard 节点"
            " (GE/torchair 不接受)"
        )
    if n_eq:
        msg.append(
            f"          - {n_eq} 个 aten.eq.Tensor 两边 dtype 不一致"
            " (torchair 要求同 dtype)"
        )
    msg.append("          请先执行:")
    msg.append(
        f"            python3 normalize_pt2.py {pt2_path} "
        f"{os.path.splitext(pt2_path)[0]}_norm.pt2"
    )
    msg.append("          再用规范化后的 pt2 转换。")
    return "\n".join(msg)


def convert(pt2_path: str, epair_path: str) -> bool:
    log.info("[convert] load pt2: %s", pt2_path)
    ep = torch.export.load(pt2_path)

    err = check_normalized(ep, pt2_path)
    if err:
        log.error("%s", err)
        return False
    log.info("[convert] 体检通过: 图已规范化")

    log.info("[convert] export_to_epair ...")
    epair = td.export_to_epair(ep)
    td.epair_save(epair, epair_path)
    log.info(
        "[convert] epair saved: %s (%d bytes)", epair_path, os.path.getsize(epair_path)
    )
    return True


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    argv = argv or sys.argv[1:]
    if len(argv) < 1:
        log.error(__doc__)
        return 1
    pt2_path = argv[0]
    epair_path = argv[1] if len(argv) > 1 else os.path.splitext(pt2_path)[0] + ".epair"
    return 0 if convert(pt2_path, epair_path) else 1


if __name__ == "__main__":
    sys.exit(main())
