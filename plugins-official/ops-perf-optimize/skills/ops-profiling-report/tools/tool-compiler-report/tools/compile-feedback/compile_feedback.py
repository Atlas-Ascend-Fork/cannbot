#!/usr/bin/env python3
# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Show a unified text diff of two files."""

import argparse
from difflib import unified_diff
from pathlib import Path
import logging
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path, help="original UTF-8 text file")
    parser.add_argument("after", type=Path, help="new UTF-8 text file")
    args = parser.parse_args()

    try:
        with args.before.open(encoding="utf-8", newline="") as stream:
            before = stream.readlines()
        with args.after.open(encoding="utf-8", newline="") as stream:
            after = stream.readlines()
    except (OSError, UnicodeError) as exc:
        logging.basicConfig(format="error: %(message)s")
        logging.error("%s", exc)
        return 2

    sys.stdout.reconfigure(newline="")
    for line in unified_diff(
        before, after, fromfile=str(args.before), tofile=str(args.after)
    ):
        suffix = "" if line.endswith("\n") else "\n\\ No newline at end of file\n"
        sys.stdout.writelines((line, suffix))
    return int(before != after)


if __name__ == "__main__":
    sys.exit(main())
