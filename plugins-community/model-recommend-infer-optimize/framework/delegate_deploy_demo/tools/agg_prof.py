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
"""msprof 导出结果聚合: 读 op_summary*.csv, 输出各算子次数/累计耗时/占比与 Top 热点。"""

import argparse
import collections
import csv
import glob
import logging
import sys

log = logging.getLogger(__name__)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("prof_dir", help="msprof 导出目录 (PROF_*/ 下含 op_summary*.csv)")
    p.add_argument(
        "--iters",
        type=int,
        default=0,
        help="计时迭代数, 给出时额外输出单轮耗时列 MS/IT",
    )
    p.add_argument("-n", type=int, default=14, help="展示热点算子条数 (默认 14)")
    a = p.parse_args()

    f = max(glob.glob(a.prof_dir + "/op_summary*.csv"))
    with open(f) as fp:
        rows = list(csv.DictReader(fp))
    dur_key = next(k for k in rows[0] if "dur" in k.lower())
    agg = collections.defaultdict(lambda: [0, 0.0])
    total = 0.0
    for r in rows:
        t = r.get("Op Name") or r.get("op_name") or r.get("Name")
        v = float(r[dur_key] or 0)
        agg[t][0] += 1
        agg[t][1] += v
        total += v

    hdr = f"{'OP':<24} {'N':>8} {'TOTms':>10} {'PCT':>8}"
    row = "%-24s %8d %10.1f %7.1f%%"
    if a.iters:
        hdr += f" {'MS/IT':>10}"
        row += " %10.3f"
    log.info(hdr)
    log.info("TOTAL %.0f us", total)
    for t, (c, s) in sorted(agg.items(), key=lambda x: -x[1][1])[: a.n]:
        extra = (s / a.iters / 1000,) if a.iters else ()
        log.info(row, t, c, s / 1000, 100.0 * s / total, *extra)
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    sys.exit(main())
