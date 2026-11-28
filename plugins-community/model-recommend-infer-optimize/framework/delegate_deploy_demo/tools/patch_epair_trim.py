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
"""epair 后处理: 删守卫比较节点并补 NoOp 透传 mapping, 使产物通过 C++ 装载器 (EpairModelLoader)。"""

from __future__ import annotations

import json
import logging
import os
import sys
import zipfile

log = logging.getLogger(__name__)

_CMP = {"_operator.le", "_operator.ge", "_operator.gt"}
_ASSERT = "torch.ops.aten._assert_scalar.default"
_SYMC = "torch.ops.aten.sym_constrain_range_for_size.default"


def _drop_guard_nodes(nodes: list) -> list:
    kept = []
    for n in nodes:
        if n["target"] in _CMP or n["target"] == _ASSERT or n["target"] == _SYMC:
            continue
        kept.append(n)
    return kept


def _patch_item_mapping(g: dict, fx2ge: dict) -> int:
    patched = 0
    for n in g["nodes"]:
        if n["target"] != "torch.ops.aten.item.default":
            continue
        tin = n["inputs"][0]["arg"]["as_tensor"]["name"]
        src = fx2ge.get(tin)
        if src is None:
            raise KeyError(f"item 输入 {tin} 不在 fx2ge 映射中, 无法补写 NoOp 透传")
        out = n["outputs"][0]["as_sym_int"]["as_name"]
        n["ascend_ir"]["mapping"]["outputs"] = {out: src}
        patched += 1
    return patched


def _repack(
    src: str, dst: str, jname: str, mname: str, d: dict, manifest: dict
) -> None:
    with (
        zipfile.ZipFile(src) as zin,
        zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout,
    ):
        for item in zin.infolist():
            if item.filename == jname:
                zout.writestr(item, json.dumps(d, separators=(",", ":")).encode())
            elif item.filename == mname:
                zout.writestr(item, json.dumps(manifest, indent=1).encode())
            else:
                zout.writestr(item, zin.read(item.filename))


def trim(src: str, dst: str) -> int:
    with zipfile.ZipFile(src) as zin:
        prefix = "/".join(zin.namelist()[0].split("/")[:1])
        jname = f"{prefix}/extra/ep_json_with_ascend_ir.json"
        mname = f"{prefix}/extra/epair_manifest.json"

        d = json.loads(zin.read(jname))
        g = d["graph_module"]["graph"]
        nodes = g["nodes"]

        # 全局 fx tensor -> GE tensor 映射
        fx2ge = {}
        for n in nodes:
            ir = n.get("ascend_ir") or {}
            for k, v in (ir.get("mapping") or {}).get("outputs", {}).items():
                fx2ge[k] = v

        # 1) 删守卫比较/断言/sym_constrain 节点
        before = len(nodes)
        g["nodes"] = _drop_guard_nodes(nodes)
        g["sym_bool_values"] = {}
        log.info("[trim] 节点: %d -> %d", before, len(g["nodes"]))

        # 2) item 节点补 mapping.outputs
        patched = _patch_item_mapping(g, fx2ge)
        log.info("[trim] item mapping 补写: %d 处", patched)

        # 3) 重打包
        manifest = json.loads(zin.read(mname))
        manifest["total_nodes"] = len(g["nodes"])
        manifest["converted_nodes"] = len(g["nodes"])
    _repack(src, dst, jname, mname, d, manifest)
    log.info("[trim] saved: %s (%d bytes)", dst, os.path.getsize(dst))
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if len(sys.argv) != 3:
        log.error(__doc__)
        sys.exit(1)
    sys.exit(trim(sys.argv[1], sys.argv[2]))
