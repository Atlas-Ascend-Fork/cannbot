#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Check the live status of a kernel-target-driven-rsi campaign run root.

Prints one compact status line per invocation. With ``--watch`` it polls at a
fixed interval, so a long-running campaign (whose explore/implement roles can
take many minutes per cycle, and whose CostModel-free ``code_first`` runs spend
the whole budget on device measurement) can be monitored without re-invoking the
script by hand.

Signals reported:
  - PENDING        the run root has no status.json yet
  - RUNNING        the active stage, candidate count, last candidate state/score
  - STALL?         no file under the run root changed for ``--stall-minutes``
  - COMPLETE       optimization-result.json exists (status / stop_reason / score)
"""

from __future__ import annotations
import logging
import sys

import argparse
import json
import time
from pathlib import Path


def _summary(root: Path, stall_minutes: int) -> str:
    result = root / "optimization-result.json"
    if result.is_file():
        data = json.loads(result.read_text(encoding="utf-8"))
        return (
            "COMPLETE "
            f"status={data.get('status')} "
            f"stop_reason={data.get('stop_reason')} "
            f"official_score={data.get('official_score')} "
            f"winner_restored={data.get('winner_restored')}"
        )

    status_path = root / "status.json"
    if not status_path.is_file():
        return "PENDING (no status.json yet)"

    status = json.loads(status_path.read_text(encoding="utf-8"))
    active = status.get("active_process") or {}
    stage = active.get("stage", "-")
    candidates = status.get("candidates", [])
    last = candidates[-1] if candidates else None

    newest = max(
        (p.stat().st_mtime for p in root.rglob("*") if p.is_file()), default=0.0
    )
    idle_min = (time.time() - newest) / 60.0
    stall = (
        f" STALL?({idle_min:.0f}min idle)"
        if idle_min > stall_minutes and stage not in (None, "-")
        else ""
    )
    return (
        f"RUNNING stage={stage} "
        f"complete={status.get('complete')} "
        f"candidates={len(candidates)} "
        f"last=({last.get('state') if last else '-'}, "
        f"score={last.get('score') if last else '-'}) "
        f"idle={idle_min:.1f}min{stall}"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "root", type=Path, help="campaign run root (contains status.json)"
    )
    parser.add_argument(
        "--watch",
        action="store_true",
        help="poll until optimization-result.json appears",
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=600,
        help="poll interval in seconds with --watch (default 600 = 10 min)",
    )
    parser.add_argument(
        "--stall-minutes",
        type=int,
        default=15,
        help="warn after this many minutes without any file activity",
    )
    args = parser.parse_args()

    logger = logging.Logger(__name__, level=logging.INFO)
    logger.addHandler(logging.StreamHandler(sys.stdout))
    while True:
        logger.info(
            f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {_summary(args.root, args.stall_minutes)}"
        )
        if not args.watch or (args.root / "optimization-result.json").is_file():
            break
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
