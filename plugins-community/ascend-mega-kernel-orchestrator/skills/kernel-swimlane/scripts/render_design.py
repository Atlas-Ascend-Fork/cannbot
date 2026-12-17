# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Compatibility entry for existing Design workflows. Use swimlane.py for new work."""

__all__ = [
    "atomic_write",
    "build",
    "check_delivery_paths",
    "dumped",
    "expand",
    "parse_plan",
    "read_plan",
]

import sys

from swimlane_core.cli import main
from swimlane_core.plan import atomic_write, dumped, expand, parse_plan, read_plan
from swimlane_core.report import build, check_delivery_paths


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    args = sys.argv[1:]
    if args[:1] not in (["compare"], ["validate"]):
        args.insert(0, "render")
    sys.exit(main(args, legacy=True))
