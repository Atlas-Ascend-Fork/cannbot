# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

import math

from campaign_foundation.cost_model import (
    ArchitecturePlan,
    BufferSpec,
    CaseCostPrediction,
    NormalizedCase,
    check_ub_budget,
    estimate_case_time,
    get_default_platform_params,
    normalize_case,
    predict_campaign_score,
)


def test_platform_defaults_and_records():
    platform = get_default_platform_params("ascend910b", "9.1.0")
    assert platform.soc == "ascend910b"
    assert platform.ub_capacity_bytes == 196608
    assert platform.platform_ub_bytes == 262144
    assert platform.aiv_cores == 24
    assert platform.effective_bandwidth_bytes_per_us == 800000.0

    records = platform.to_parameter_records()
    names = {r["name"] for r in records}
    assert "ub_bytes" in names
    assert "aiv_cores" in names
    assert "effective_bandwidth_bytes_per_us" in names
    for r in records:
        assert "value" in r and "unit" in r and "source" in r


def test_ub_budget_alignment_and_limit():
    # 4096 fp16 elements = 8192 bytes (already aligned to 32)
    buffers = [
        BufferSpec("inQueue", 4096, 2, slots=2),  # 8192 * 2 = 16384
        BufferSpec("outQueue", 4096, 2, slots=2),  # 8192 * 2 = 16384
        BufferSpec("workA", 4096, 4, slots=1),  # 16384
        BufferSpec("workB", 4096, 4, slots=1),  # 16384
    ]
    result = check_ub_budget(buffers, 196608)
    assert result["fits"] is True
    assert result["peak_bytes"] == 65536
    assert math.isclose(result["utilization_ratio"], 65536 / 196608, rel_tol=1e-4)

    # Test alignment on non-multiple of 32
    odd_buffers = [BufferSpec("odd", 33, 1, slots=1)]  # 33 bytes -> aligned to 64
    odd_result = check_ub_budget(odd_buffers, 1024)
    assert odd_result["peak_bytes"] == 64

    # Overflow case: 8192 elements with depth 2 and fp32 work buffers
    huge_buffers = [
        BufferSpec("inQueue", 8192, 4, slots=2),  # 32768 * 2 = 65536
        BufferSpec("outQueue", 8192, 4, slots=2),  # 32768 * 2 = 65536
        BufferSpec("workA", 8192, 4, slots=1),  # 32768
        BufferSpec("workB", 8192, 4, slots=1),  # 32768
        BufferSpec("workC", 8192, 4, slots=1),  # 32768
    ]
    huge_result = check_ub_budget(huge_buffers, 196608)
    assert huge_result["fits"] is False
    assert huge_result["peak_bytes"] == 229376


def test_normalize_case():
    spec = {
        "input_shape": [[1024, 1024]],
        "dtype": ["float16"],
        "attrs": {"scale": 1.0, "shift": 0.0},
    }
    perf = {"c1": {"baseline_perf_us": 25.0, "t_hw_us": 5.0}}
    case = normalize_case(spec, "c1", perf)
    assert case.case_id == "c1"
    assert case.total_elements == 1048576
    assert case.dtype == "float16"
    assert case.dtype_bytes == 2
    assert case.rank == 2
    assert case.shape == [1024, 1024]
    assert case.baseline_perf_us == 25.0
    assert case.t_hw_us == 5.0


def test_estimate_case_time_and_bounds():
    platform = get_default_platform_params()
    case = NormalizedCase(
        case_id="exp_1",
        total_elements=1048576,
        dtype="float16",
        dtype_bytes=2,
        shape=[1048576],
        rank=1,
        baseline_perf_us=20.0,
        t_hw_us=2.0,
    )
    arch = ArchitecturePlan(
        name="ping_pong_4096",
        tile_size=4096,
        buffering="ping_pong",
        in_queue_depth=2,
        out_queue_depth=2,
        work_buffers=(
            BufferSpec("workA", 4096, 4, slots=1),
            BufferSpec("workB", 4096, 4, slots=1),
        ),
    )
    pred = estimate_case_time(case, arch, platform)
    assert pred.fits_ub is True
    assert 0 < pred.time_us_low <= pred.time_us_high
    assert pred.active_cores == platform.aiv_cores
    assert pred.gm_bytes == 1048576 * 2 * 2  # 1 read + 1 write
    assert pred.score_status == "estimated"
    assert pred.predicted_score_low is not None
    assert pred.predicted_score_high is not None
    assert pred.predicted_score_low <= pred.predicted_score_high
    assert (
        "gm_bandwidth" in pred.dominant_terms
        or "special_transcendental" in pred.dominant_terms
    )


def test_predict_campaign_score():
    preds = [
        CaseCostPrediction(
            case_id="c1",
            time_us_low=5.0,
            time_us_high=10.0,
            dominant_terms=["gm"],
            uncertainties=[],
            score_status="estimated",
            predicted_score_low=0.6,
            predicted_score_high=0.8,
            fits_ub=True,
        ),
        CaseCostPrediction(
            case_id="c2",
            time_us_low=8.0,
            time_us_high=15.0,
            dominant_terms=["gm"],
            uncertainties=[],
            score_status="estimated",
            predicted_score_low=0.5,
            predicted_score_high=0.7,
            fits_ub=True,
        ),
    ]
    low, high = predict_campaign_score(preds)
    assert math.isclose(low, 77.5, abs_tol=1e-3)
    assert math.isclose(high, 87.5, abs_tol=1e-3)
