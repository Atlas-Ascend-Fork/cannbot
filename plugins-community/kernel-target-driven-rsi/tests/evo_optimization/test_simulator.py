# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

import json

import pytest

from campaign_foundation.simulator import (
    SimulatorPlan,
    _trace_summary,
    _proxy_size,
    _sha256,
    collect,
)


def test_simulator_plan_requires_bounded_unique_cases():
    with pytest.raises(ValueError):
        SimulatorPlan(("level1/exp_1", "level1/exp_1"))
    with pytest.raises(ValueError):
        SimulatorPlan(("level1/exp_1",), max_kernel_s=float("inf"))
    assert SimulatorPlan(("level1/exp_1",), max_kernel_s=6.0).max_kernel_s == 6.0
    with pytest.raises(ValueError):
        SimulatorPlan(("level1/exp_1",), max_proxy_elements=-1)


def test_proxy_size_preserves_vector_tail(tmp_path):
    cases = tmp_path / "cases.csv"
    cases.write_text(
        'operator,case_id,input_shape\nExp,4,"[[8192,8192]]"\n'
        'Exp,9,"[[1023,1023]]"\n'
        'Gelu,4,"[[256,256]]"\n'
    )
    assert _proxy_size(cases, "level1/exp_4", 1048576, "Exp") == (67108864, 1048576)
    original, sample = _proxy_size(cases, "level1/exp_9", 1000000, "Exp")
    assert sample <= 1000000 and sample % 128 == original % 128
    assert _proxy_size(cases, "level1/gelu_4", 0, "Gelu") == (65536, 65536)


def test_trace_summary_uses_union_of_overlapping_pipe_events(tmp_path):
    core = tmp_path / "OPPROF_1" / "simulator" / "core0.veccore0"
    core.mkdir(parents=True)
    (core / "trace.json").write_text(
        json.dumps(
            {
                "traceEvents": [
                    {
                        "ph": "M",
                        "name": "process_name",
                        "pid": 1,
                        "args": {"name": "MTE2"},
                    },
                    {
                        "ph": "M",
                        "name": "process_name",
                        "pid": 2,
                        "args": {"name": "VECTOR"},
                    },
                    {"ph": "X", "pid": 1, "ts": 0, "dur": 5},
                    {"ph": "X", "pid": 1, "ts": 3, "dur": 4},
                    {"ph": "X", "pid": 2, "ts": 6, "dur": 4},
                ]
            }
        )
    )
    (core / "core0_instr_exe.csv").write_text(
        "instr,pipe,call_count,running_time(us),detail\n"
        "MOV,MTE2,2,7,copy\nEXP,VECTOR,1,4,exp\n"
    )
    result = _trace_summary(tmp_path)
    assert result["core_count"] == 1
    assert result["critical_core"]["span_us"] == 10
    assert result["critical_core"]["pipe_busy_us"]["MTE2"] == 7
    assert result["top_instructions_critical_core"][0]["name"] == "MOV"


def test_trace_summary_requires_real_events(tmp_path):
    with pytest.raises(RuntimeError, match="no per-core trace"):
        _trace_summary(tmp_path)


def test_simulator_manifest_survives_new_full_report_for_same_source(tmp_path):
    import hashlib
    from test_foundation import source_fixture, valid_report, FakeSteps
    from campaign_foundation.state import Campaign

    cfg = source_fixture(tmp_path)
    source = tmp_path / "source"
    source.mkdir()
    (source / "kernel.cpp").write_text("same source")
    campaign = Campaign(tmp_path / "campaign", cfg)
    cid = campaign.submit(source)
    campaign.run_next(FakeSteps(valid_report(cfg)))
    first = campaign.candidates()[0]
    plan = SimulatorPlan(("level1/exp_1",), 6.0, 1200, 1048576)
    plan_record = {
        "case_ids": list(plan.case_ids),
        "max_kernel_s": plan.max_kernel_s,
        "timeout_s": plan.timeout_s,
        "max_proxy_elements": plan.max_proxy_elements,
    }
    plan_id = hashlib.sha256(
        json.dumps(plan_record, sort_keys=True).encode()
    ).hexdigest()[:16]
    directory = campaign.root / "simulator" / cid / plan_id
    directory.mkdir(parents=True)
    summary = directory / "summary.json"
    summary.write_text("{}")
    manifest = directory / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "candidate": cid,
                "source_sha256": first["sha256"],
                "official_report": first["report"],
                "official_report_sha256": _sha256(first["report"]),
                "plan": plan_record,
                "cases": [
                    {"summary_path": str(summary), "summary_sha256": _sha256(summary)}
                ],
            }
        )
    )
    second = valid_report(cfg)
    second["diagnostic_note"] = "fresh measurement"
    campaign.run_next(FakeSteps(second), remeasure_for=cid)
    assert campaign.candidates()[0]["report"] != first["report"]
    assert collect(campaign, cid, plan) == manifest
