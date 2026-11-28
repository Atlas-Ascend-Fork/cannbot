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
"""从 pt2 提取 user_input 签名, 生成 main.cpp 的 kInputSpecs 数组文本。"""

import logging
import sys

import torch

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger(__name__)

ep = torch.export.load(sys.argv[1] if len(sys.argv) > 1 else "model.pt2")
g = ep.graph
uins = set(ep.graph_signature.user_inputs)
n_ui = 0
for n in g.nodes:
    if n.op != "placeholder" or n.name not in uins:
        continue
    n_ui += 1
    v = n.meta["val"]
    c = {torch.float32: "FLOAT32", torch.int64: "INT64", torch.bool: "BOOL"}.get(
        v.dtype, str(v.dtype)
    )
    shape_str = ",".join(str(int(d)) for d in v.shape)
    log.info('    {"%s", DType::%s, {%s}},', n.name, c, shape_str)
log.info("// total user_input: %d", n_ui)
uouts = list(ep.graph_signature.user_outputs)
for n in g.nodes:
    if n.name in uouts:
        v = n.meta["val"]
        log.info(
            "// output %s: dtype=%s shape=%s",
            n.name,
            v.dtype,
            tuple(int(d) for d in v.shape),
        )
