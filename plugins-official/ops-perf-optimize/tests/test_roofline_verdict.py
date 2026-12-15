# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Unit tests for dual-roofline verdicts, engine mapping, and case-verdict bridge."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
REPORT_SCRIPTS = ROOT / "skills/ops-profiling-report/scripts"
WORKFLOW_SCRIPTS = ROOT / "skills/ops-perf-optimize-workflow/scripts"
for path in (REPORT_SCRIPTS, WORKFLOW_SCRIPTS):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import case_ledger
import report_common as rc

CLI = REPORT_SCRIPTS / "compute_efficiency.py"
BW, PEAK_VEC, PEAK_CUBE = 1e12, 1e13, 2e14


def _cost(hbm_bytes, flops=None, peak_bw=BW, peak_flops=PEAK_VEC, **extra):
    out = {"hbm_bytes": hbm_bytes, "peak_bw": peak_bw, **extra}
    if flops is not None:
        out.update(flops=flops, peak_flops=peak_flops)
    return out


def _stage(name, engine, hbm_bytes=0, flops=0, peak_flops=None, **extra):
    out = {"name": name, "engine": engine, "hbm_bytes": hbm_bytes, "peak_bw": BW}
    if flops:
        out["flops"] = flops
    if peak_flops is not None:
        out["peak_flops"] = peak_flops
    return {**out, **extra}


@pytest.mark.parametrize(
    ("cost", "expected", "trap"),
    [
        (_cost(9.2e6, 1e7), "NEAR-BANDWIDTH-CEILING", False),
        (_cost(1e6, 7.5e7), "NEAR-COMPUTE-CEILING", False),
        (_cost(4e6, 1e7, mte2_util=0.93), "MEMORY-CEILING", True),
        (_cost(4e6, 1e7, mte2_util=0.50), "HEADROOM-OPEN", False),
        (_cost(4e6, mte2_util=0.95), "UNKNOWN", False),
    ],
)
def test_roofline_five_ceiling_verdicts_and_pipeline_trap(cost, expected, trap):
    res = rc.roofline(10.0, **cost)
    assert res["ceiling_verdict"] == expected
    assert res["pipeline_trap"] is trap
    if expected == "UNKNOWN":
        assert res["roofline_complete"] is False and res["headroom_pct"] is None
    elif expected == "NEAR-BANDWIDTH-CEILING":
        assert res["headroom_us"] == pytest.approx(0.8)
        assert res["headroom_pct"] == pytest.approx(8.0)


def test_roofline_validation_and_3way_bf16_effective_vs_execution_mfu():
    # 3-way BF16 split runs 3x FLOPs on Cube: execution_MFU >= 0.70 must NOT
    # inflate effective_MFU or falsely trigger NEAR-COMPUTE-CEILING.
    res = rc.roofline(
        35.0, **_cost(8e6, 2e9, peak_flops=PEAK_CUBE, execution_flops=6e9)
    )
    assert res["cost_bound"] == "Compute-Bound"
    assert res["effective_MFU"] == pytest.approx(2e9 / 35e-6 / PEAK_CUBE)
    assert res["MFU"] == pytest.approx(res["effective_MFU"])
    assert res["execution_MFU"] == pytest.approx(6e9 / 35e-6 / PEAK_CUBE)
    assert res["execution_MFU"] > 0.70 and res["effective_MFU"] < 0.70
    assert res["ceiling_verdict"] == "HEADROOM-OPEN"
    with pytest.raises(ValueError, match="mte2_util"):
        rc.roofline(10.0, mte2_util=1.2)
    with pytest.raises(ValueError, match="execution_flops"):
        rc.roofline(10.0, flops=100, execution_flops=50, peak_flops=PEAK_VEC)


def test_dual_roofline_two_level_gates_and_reference_lag():
    curr, intr_close = _cost(9.5e6, 1e7), _cost(7.5e6, 1e7)
    met = rc.dual_roofline(10.0, curr, intr_close, reference_us=10.5)
    assert met["two_level_ceiling_met"] is True
    assert met["structural_direction_required"] is False
    assert met["reasons"] == ["two_level_ceiling_met"]

    far = rc.dual_roofline(10.0, curr, _cost(5e6, 1e7))
    assert far["level1_current_ceiling_met"] is True
    assert far["level2_intrinsic_ceiling_met"] is False
    assert far["structural_direction_required"] is True
    assert far["intrinsic_ratio"] == pytest.approx(2.0)
    assert "exceeds_intrinsic_ceiling_ratio" in far["reasons"]

    lag = rc.dual_roofline(10.0, curr, intr_close, reference_us=8.0)
    assert lag["two_level_ceiling_met"] is False and lag["lags_reference"] is True
    assert lag["structural_direction_required"] is True
    assert "lags_reference_perf" in lag["reasons"]

    inc = rc.dual_roofline(10.0, curr, _cost(7.5e6))
    assert inc["two_level_ceiling_met"] is False
    assert "intrinsic_roofline_incomplete" in inc["reasons"]


def test_compare_engine_mapping_vector_to_cube_and_cv_pipeline():
    vp = 4e12
    vec = {"stages": [_stage("vec_dot", "vector", 16e6, 2e9, vp)]}
    cube = {
        "stages": [
            _stage("pack_cast", "vector", 4e6, 0, vp, kind="cast", overhead_flops=2e8),
            _stage("cube_mmad", "cube", 16e6, 2e9, PEAK_CUBE, execution_flops=6e9),
            _stage(
                "comp_vec",
                "vector",
                2e6,
                0,
                vp,
                kind="compensation",
                overhead_flops=1e8,
                sync_us=2.0,
            ),
        ]
    }
    res = rc.compare_engine_mapping(vec, cube)
    assert res["effective_work_preserved"] is True and res["net_benefit"] is True
    assert res["predicted_lower_bound_speedup"] == pytest.approx(500.0 / 107.0)
    assert res["overhead_ratio"] == pytest.approx(91.0 / 107.0)
    assert res["flops_overhead_ratio"] == pytest.approx(4.3e9 / 2e9)
    assert res["dominant_stage"] == "pack_cast"

    piped = rc.compare_engine_mapping(vec, {**cube, "overlap": "pipeline"})
    assert piped["candidate"]["lower_bound_us"] == pytest.approx(77.0)
    assert piped["predicted_lower_bound_speedup"] > res["predicted_lower_bound_speedup"]

    heavy = {
        "stages": [
            _stage("heavy_pad", "vector", 6e8, kind="pad"),
            _stage("cube_mmad", "cube", 16e6, 1e9, PEAK_CUBE),
        ]
    }
    bad = rc.compare_engine_mapping(vec, heavy)
    assert bad["effective_work_preserved"] is False and bad["net_benefit"] is False
    assert bad["predicted_lower_bound_speedup"] < 1.0
    assert bad["dominant_stage"] == "heavy_pad"


def test_build_case_verdict_matches_case_ledger_and_rejects_unconverged(tmp_path):
    proof = tmp_path / "profile.json"
    proof.write_text('{"ok": true}\n', encoding="utf-8")
    ev, curr, intr = [rc.receipt(proof)], _cost(4e6, 1e7), _cost(7e6, 1e7)

    dual_trap = rc.dual_roofline(10.0, curr, intr, mte2_util=0.92, reference_us=12.0)
    verdict = rc.build_case_verdict("case-1", dual_trap, "cand-1", ev)
    assert verdict["verdict"] == "MEMORY-CEILING"
    assert case_ledger.verdict_issues(verdict, "case-1", "cand-1") == []
    assert case_ledger.verdict_issues(verdict, "case-1", "cand-2") != []

    dual_open = rc.dual_roofline(10.0, curr, intr, mte2_util=0.40)
    dual_lag = rc.dual_roofline(10.0, curr, intr, mte2_util=0.92, reference_us=8.0)
    with pytest.raises(ValueError, match="current_headroom_open"):
        rc.build_case_verdict("case-1", dual_open, "cand-1", ev)
    with pytest.raises(ValueError, match="lags_reference_perf"):
        rc.build_case_verdict("case-1", dual_lag, "cand-1", ev)
    with pytest.raises(ValueError, match="absolute"):
        rc.build_case_verdict(
            "case-1", dual_trap, "cand-1", [{"path": "r", "sha256": "a"}]
        )


def test_compute_efficiency_cli_legacy_dual_and_emit_verdict(tmp_path):
    def run_cli(*args):
        return subprocess.run(
            [sys.executable, str(CLI), *args], capture_output=True, text=True
        )

    leg = run_cli("--duration-us", "10", "--bytes", "1000", "--peak-bw", "1e9")
    assert leg.returncode == 0
    leg_out = json.loads(leg.stdout)
    assert leg_out["MBU"] == pytest.approx(0.1) and leg_out["MFU"] is None
    assert leg_out["ceiling_verdict"] == "UNKNOWN"

    proof, out_v = tmp_path / "ev.txt", tmp_path / "case-verdict.json"
    proof.write_text("measured\n", encoding="utf-8")
    base = (
        f"--duration-us 10 --bytes 9.5e6 --flops 1e7 --peak-bw 1e12 --peak-flops 1e13 "
        f"--intrinsic-flops 1e7 --intrinsic-peak-bw 1e12 --intrinsic-peak-flops 1e13 "
        f"--case-id c1 --reference-identity cand-1 --evidence {proof}"
    ).split()
    f_args = f"--intrinsic-bytes 7.5e6 --reference-us 11 --emit-verdict {out_v}".split()
    emit_file = run_cli(*base, *f_args)
    assert emit_file.returncode == 0, emit_file.stderr
    assert json.loads(emit_file.stdout)["two_level_ceiling_met"] is True
    saved = json.loads(out_v.read_text(encoding="utf-8"))
    assert case_ledger.verdict_issues(saved, "c1", "cand-1") == []

    emit_out = run_cli(*base, "--intrinsic-bytes", "7.5e6", "--emit-verdict")
    assert emit_out.returncode == 0, emit_out.stderr
    assert case_ledger.verdict_issues(json.loads(emit_out.stdout), "c1", "cand-1") == []

    bad = run_cli(*base, "--intrinsic-bytes", "4e6", "--emit-verdict")
    assert bad.returncode == 2 and "exceeds_intrinsic_ceiling_ratio" in bad.stderr

    mapping_file = tmp_path / "mapping.json"
    mapping_file.write_text(
        json.dumps(
            {
                "current_dag": {"stages": [_stage("vec", "vector", 16e6, 2e9, 4e12)]},
                "candidate_dag": {
                    "stages": [_stage("cube", "cube", 16e6, 2e9, PEAK_CUBE)]
                },
            }
        ),
        encoding="utf-8",
    )
    cmp_res = run_cli("--compare-mapping", str(mapping_file), "--json")
    assert cmp_res.returncode == 0, cmp_res.stderr
    assert json.loads(cmp_res.stdout)["net_benefit"] is True
