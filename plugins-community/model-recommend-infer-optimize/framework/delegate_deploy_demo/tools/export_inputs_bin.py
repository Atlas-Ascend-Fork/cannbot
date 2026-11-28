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
"""inputs.npz + input_name_mapping.json 打包为单文件 .bin, 供 main.cpp --input_dir 加载 (多余输入按名字忽略)。"""

import argparse
import json
import logging
import os
import struct
import sys

import numpy as np

log = logging.getLogger(__name__)


def main() -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument(
        "--pack",
        default="input_pack",
        help="真实输入包目录 (含 inputs.npz + input_name_mapping.json)",
    )
    p.add_argument("--out", default="input_pack/inputs.bin", help="输出文件路径")
    a = p.parse_args()

    with open(os.path.join(a.pack, "input_name_mapping.json")) as f:
        mapping = json.load(f)
    npz = np.load(os.path.join(a.pack, "inputs.npz"))

    n, total = 0, 0
    with open(a.out, "wb") as f:
        for e in mapping:
            pt2_name, sem = e["pt2_name"], e["semantic_name"]
            raw = npz[sem].tobytes(order="C")
            name_bytes = pt2_name.encode("utf-8")
            f.write(struct.pack("<I", len(name_bytes)))
            f.write(name_bytes)
            f.write(struct.pack("<I", len(raw)))
            f.write(raw)
            n += 1
            total += len(raw)
            log.info(
                "%-24s %-8s %s\t%d bytes",
                pt2_name,
                str(npz[sem].dtype),
                npz[sem].shape,
                len(raw),
            )

    log.info("")
    log.info("[OK] %d 条记录已写入 %s (数据共 %.1f KiB)", n, a.out, total / 1024)
    log.info("[提示] 运行: ./run.sh <epair> --input_dir=%s ...", a.out)
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    sys.exit(main())
