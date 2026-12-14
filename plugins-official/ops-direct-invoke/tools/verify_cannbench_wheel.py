#!/usr/bin/env python3
# ----------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# ----------------------------------------------------------------------------

"""Verify that the active Python loads the CANNBench files from the named wheel."""

import argparse
import hashlib
import json
import logging
from pathlib import Path
import sys
from zipfile import ZipFile


def digest(stream):
    result = hashlib.sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        result.update(block)
    return result.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    args = parser.parse_args()

    import torch_npu  # Load the NPU runtime before importing the candidate extension.
    import cann_bench
    from cann_bench import _C

    paths = [Path(module.__file__).resolve(strict=True) for module in (cann_bench, _C)]
    evidence = {}
    with ZipFile(args.wheel) as archive:
        for path in paths:
            entry = "cann_bench/" + path.name
            with path.open("rb") as installed, archive.open(entry) as member:
                actual, expected = digest(installed), digest(member)
            evidence[entry] = {"path": str(path), "loaded_sha256": actual, "wheel_sha256": expected}
    output = logging.Logger("cannbench.wheel", level=logging.INFO)
    output.addHandler(logging.StreamHandler(sys.stdout))
    output.info("%s", json.dumps({"wheel": str(args.wheel.resolve()), "files": evidence}, indent=2))
    return int(any(value["loaded_sha256"] != value["wheel_sha256"] for value in evidence.values()))


if __name__ == "__main__":
    raise SystemExit(main())
