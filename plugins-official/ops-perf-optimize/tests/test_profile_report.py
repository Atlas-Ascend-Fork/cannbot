# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Behavioral checks for result selection and incomplete performance evidence."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import report_common as report


def test_partial_roofline_does_not_establish_convergence_or_compute_peak():
    item = report.roofline(10, hbm_bytes=1000, peak_bw=1e9, flops=10000)
    assert item["MBU"] == pytest.approx(0.1)
    assert item["MFU"] is None
    assert item["memory_lower_bound_us"] == pytest.approx(1)
    assert item["ceiling_us"] is None
    assert item["headroom_us"] is None
    assert item["roofline_complete"] is False


def test_explicit_complete_roofline_uses_both_cost_terms():
    item = report.roofline(
        10, hbm_bytes=1000, peak_bw=1e9, flops=20000, peak_flops=1e10
    )
    assert item["MFU"] == pytest.approx(0.2)
    assert item["ceiling_us"] == pytest.approx(2)
    assert item["cost_bound"] == "Compute-Bound"


def test_measured_zero_is_distinct_from_unknown_cost():
    item = report.roofline(10, hbm_bytes=0, peak_bw=1e9, flops=20000, peak_flops=1e10)
    assert item["MBU"] == 0
    assert item["memory_lower_bound_us"] == 0
    assert item["roofline_complete"] is True


@pytest.mark.parametrize("bad", [0, -1, float("nan"), float("inf"), True])
def test_invalid_explicit_peaks_are_rejected(bad):
    with pytest.raises(ValueError):
        report.roofline(10, peak_bw=bad)


def test_report_skill_runs_outside_plugin_without_workflow_state(tmp_path):
    isolated = tmp_path / "standalone-report"
    shutil.copytree(
        Path(report.__file__).parent.parent,
        isolated,
        ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"),
    )
    roofline = subprocess.run(
        [
            sys.executable,
            "-E",
            "-s",
            "-B",
            str(isolated / "scripts/compute_efficiency.py"),
            "--duration-us",
            "10",
            "--bytes",
            "1000",
            "--peak-bw",
            "1000000000",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert roofline.returncode == 0, roofline.stderr
    metrics = json.loads(roofline.stdout)
    assert metrics["MBU"] == pytest.approx(0.1)
    assert metrics["MFU"] is None and metrics["roofline_complete"] is False
