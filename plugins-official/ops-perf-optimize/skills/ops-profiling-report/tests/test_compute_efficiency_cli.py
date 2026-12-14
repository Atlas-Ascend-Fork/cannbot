# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Verify that the roofline CLI can run with only its common helpers."""

import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


def test_efficiency_cli_without_profiling_backends(tmp_path):
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    for filename in ("compute_efficiency.py", "report_common.py"):
        shutil.copy2(scripts / filename, tmp_path / filename)
    cli = [sys.executable, "-E", "-s", "-B", str(tmp_path / "compute_efficiency.py")]
    subprocess.run([*cli, "--help"], cwd=tmp_path, capture_output=True, check=True)
    output = subprocess.check_output(
        [
            *cli,
            "--duration-us",
            "10",
            "--bytes",
            "1000",
            "--peak-bw",
            "1e9",
            "--flops",
            "20000",
            "--peak-flops",
            "1e10",
            "--json",
        ],
        cwd=tmp_path,
    )
    metrics = json.loads(output)
    assert metrics["roofline_complete"] and metrics["cost_bound"] == "Compute-Bound"
    assert metrics["ceiling_us"] == pytest.approx(2.0)
    assert metrics["MBU"] == pytest.approx(0.1)
    assert metrics["MFU"] == pytest.approx(0.2)
