# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Unit tests for pipeline_diff A/B attribution."""

import json

import pytest

from pipeline_diff import diff_pipelines, format_text, main
from pipeline_metrics import analyze


def _event(pid, tid, name, start, duration):
    return dict(pid=pid, tid=tid, name=name, ts=start, dur=duration, args={}, ph="X")


def _meta(pid, label, tid=None):
    return dict(
        pid=pid,
        tid=tid,
        name="thread_name" if tid is not None else "process_name",
        ph="M",
        args={"name": label},
    )


def _write_trace(path, events):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(dict(traceEvents=events, displayTimeUnit="ns")), encoding="utf-8"
    )
    return path


def _summary(
    *,
    kind="msopprof",
    source="Simulation",
    time_unit="cycles",
    clock_scope="core",
    cores=(0,),
    pipelines=(),
    overlaps=(),
    sync=None,
    status="available",
):
    return {
        "kind": kind,
        "source": source,
        "status": status,
        "time_unit": time_unit,
        "clock_scope": clock_scope,
        "cores": list(cores),
        "event_count": sum(item["event_count"] for item in pipelines),
        "synchronization_counts": sync or {},
        "pipelines": list(pipelines),
        "overlaps": list(overlaps),
        "limitations": [],
    }


def _lane(core, subcore, pipe, busy, gap=0.0, events=1, first=0.0, last=None):
    return {
        "core": core,
        "subcore": subcore,
        "pipeline": pipe,
        "event_count": events,
        "first": first,
        "last": first + busy + (gap or 0.0) if last is None else last,
        "busy_time": busy,
        "internal_gap_time": gap,
        "samples": [],
    }


def _ov(core, left, right, lbusy, rbusy, inter):
    union = lbusy + rbusy - inter
    return {
        "core": core,
        "left": left,
        "right": right,
        "left_busy": lbusy,
        "right_busy": rbusy,
        "intersection": inter,
        "union": union,
        "left_coverage": inter / lbusy,
        "right_coverage": inter / rbusy,
        "left_uncovered": lbusy - inter,
        "right_uncovered": rbusy - inter,
        "overlap_ratio": inter / union,
    }


def test_double_buffer_overlap_and_gap_improvement():
    base = _summary(
        pipelines=[
            _lane(0, "AIV0", "MTE2", 100, gap=60, events=4),
            _lane(0, "AIV0", "VECTOR", 100, gap=60, events=4),
            _lane(0, "AIV0", "SCALAR", 40, gap=None, events=8),
        ],
        overlaps=[_ov(0, "AIV0.MTE2", "AIV0.VECTOR", 100, 100, 10)],
        sync={"SET_FLAG": 4, "WAIT_FLAG": 4},
    )
    cand = _summary(
        pipelines=[
            _lane(0, "AIV0", "MTE2", 100, gap=15, events=4),
            _lane(0, "AIV0", "VECTOR", 100, gap=15, events=4),
            _lane(0, "AIV0", "SCALAR", 20, gap=None, events=4),
        ],
        overlaps=[_ov(0, "AIV0.MTE2", "AIV0.VECTOR", 100, 100, 80)],
        sync={"SET_FLAG": 2, "WAIT_FLAG": 2},
    )
    diff = diff_pipelines(base, cand)
    tags = {item["tag"] for item in diff["findings"]}
    assert {
        "overlap_improved",
        "internal_gap_reduced",
        "scalar_overhead_reduced",
        "sync_markers_reduced",
    } <= tags
    assert diff["overlaps"][0]["overlap_ratio_delta"] == pytest.approx(
        80 / 120 - 10 / 190
    )
    assert diff["totals"]["max_core_span_delta"] == pytest.approx(-45.0)
    assert diff["synchronization"]["delta"] == -4
    text = format_text(diff)
    assert "overlap_improved [AIV0.MTE2<->AIV0.VECTOR]" in text


def test_tail_core_skew_worsened_and_group_msprof_schema():
    base = _summary(
        kind="msprof",
        source="Board",
        time_unit="syscnt",
        clock_scope="group",
        pipelines=[
            {**_lane(0, "AIC", "CUBE", 100), "group": 0},
            {**_lane(1, "AIC", "CUBE", 100), "group": 1},
        ],
    )
    cand = _summary(
        kind="msprof",
        source="Board",
        time_unit="syscnt",
        clock_scope="group",
        pipelines=[
            {**_lane(0, "AIC", "CUBE", 80), "group": 0},
            {**_lane(1, "AIC", "CUBE", 160), "group": 1},
        ],
    )
    for report in (base, cand):
        report["groups"] = report.pop("cores")
        for row in report["pipelines"]:
            row.pop("core")
    diff = diff_pipelines(base, cand)
    assert diff["skew"][0]["baseline_skew"] == pytest.approx(1.0)
    assert diff["skew"][0]["candidate_skew"] == pytest.approx(160 / 120)
    assert diff["skew"][0]["candidate_max_core"] == 1
    assert any(item["tag"] == "tail_core_skew_worsened" for item in diff["findings"])
    assert "tail_core_skew_worsened [AIC.CUBE]" in format_text(diff)


def test_wrapped_npusim_launch_report_and_index_selection():
    s0 = _summary(
        pipelines=[_lane(0, "AIV0", "VECTOR", 100)],
        overlaps=[],
    )
    s1 = _summary(
        pipelines=[_lane(0, "AIV0", "VECTOR", 70)],
        overlaps=[],
    )
    base = {
        "diagnostics": {
            "launches": [{"pipeline_metrics": [s0]}, {"pipeline_metrics": [s0]}]
        }
    }
    cand = {
        "diagnostics": {
            "launches": [{"pipeline_metrics": [s0]}, {"pipeline_metrics": [s1]}]
        }
    }
    with pytest.raises(ValueError, match="launch-index"):
        diff_pipelines(base, cand)
    diff = diff_pipelines(base, cand, launch_index=1)
    assert diff["totals"]["busy_delta"] == pytest.approx(-30.0)
    assert any(item["tag"] == "busy_time_reduced" for item in diff["findings"])


def test_multicore_npusim_merge_subcore_span_and_unit_mismatch_guard():
    core0 = _summary(
        cores=[0], pipelines=[_lane(0, "AIV0", "VECTOR", 100)], overlaps=[]
    )
    core1 = _summary(
        cores=[1], pipelines=[_lane(1, "AIV0", "VECTOR", 100)], overlaps=[]
    )
    core1_fast = _summary(
        cores=[1], pipelines=[_lane(1, "AIV0", "VECTOR", 60)], overlaps=[]
    )
    base_multi = {"diagnostics": {"launches": [{"pipeline_metrics": [core0, core1]}]}}
    cand_multi = {
        "diagnostics": {"launches": [{"pipeline_metrics": [core0, core1_fast]}]}
    }
    merged = diff_pipelines(base_multi, cand_multi)
    assert merged["totals"]["baseline_busy"] == pytest.approx(200.0)
    assert merged["totals"]["candidate_busy"] == pytest.approx(160.0)
    assert any(item["tag"] == "busy_time_reduced" for item in merged["findings"])

    dup = {"diagnostics": {"launches": [{"pipeline_metrics": [core0, core0]}]}}
    with pytest.raises(ValueError, match="overlapping cores"):
        diff_pipelines(dup, dup)

    # Independent subcore clocks must not merge spans across subcores of the same core.
    sub_base = _summary(
        clock_scope="subcore",
        pipelines=[
            {**_lane(0, "AIC", "CUBE", 100), "first": 0, "last": 100},
            {**_lane(0, "AIV0", "VECTOR", 100), "first": 1000, "last": 1100},
        ],
        overlaps=[],
    )
    sub_diff = diff_pipelines(sub_base, sub_base)
    assert sub_diff["totals"]["baseline_max_core_span"] == pytest.approx(100.0)

    # Unequal observed core counts warn and suppress misleading aggregate busy-time tags.
    one_core = _summary(
        cores=[0], pipelines=[_lane(0, "AIV0", "VECTOR", 100)], overlaps=[]
    )
    mismatch = diff_pipelines(
        core0, {"diagnostics": {"launches": [{"pipeline_metrics": [core0, core1]}]}}
    )
    assert any("count differs" in w for w in mismatch["warnings"])
    assert not any(
        item["tag"] in ("busy_time_reduced", "busy_time_increased")
        for item in mismatch["findings"]
    )
    assert (
        diff_pipelines(one_core, one_core)["findings"][0]["tag"] == "no_material_change"
    )


def test_wrapped_report_and_non_comparable_rejection():
    base = {"diagnostics": _summary(time_unit="ticks", source="Simulation")}
    cand = {"diagnostics": _summary(time_unit="syscnt", source="Board")}
    with pytest.raises(ValueError, match="non-comparable"):
        diff_pipelines(base, cand)
    same = diff_pipelines(
        base, {"diagnostics": _summary(time_unit="ticks", source="Simulation")}
    )
    assert same["findings"][0]["tag"] == "no_material_change"


def test_cli_reads_real_pipeline_metrics_traces(tmp_path, capsys):
    base_events = [
        _meta(1, "AIV0_MTE2"),
        _meta(2, "AIV0_VECTOR"),
        _event(1, 1, "MOV_GM_TO_UB", 0, 100),
        _event(2, 1, "VADD", 100, 100),
    ]
    cand_events = [
        _meta(1, "AIV0_MTE2"),
        _meta(2, "AIV0_VECTOR"),
        _event(1, 1, "MOV_GM_TO_UB", 0, 100),
        _event(2, 1, "VADD", 20, 100),
    ]
    b_path = _write_trace(tmp_path / "base" / "trace_core0.json", base_events)
    c_path = _write_trace(tmp_path / "cand" / "trace_core0.json", cand_events)
    rc_raw = main(
        ["--baseline", str(b_path), "--candidate", str(c_path), "--format", "json"]
    )
    assert rc_raw == 0
    raw_payload = json.loads(capsys.readouterr().out)
    assert any(item["tag"] == "overlap_improved" for item in raw_payload["findings"])
    assert raw_payload["overlaps"][0]["baseline_overlap_ratio"] == pytest.approx(0.0)
    assert raw_payload["overlaps"][0]["candidate_overlap_ratio"] == pytest.approx(
        80 / 120
    )

    b_json = tmp_path / "base_summary.json"
    c_json = tmp_path / "cand_summary.json"
    b_json.write_text(json.dumps(analyze(b_path, kind="npusim")), encoding="utf-8")
    c_json.write_text(json.dumps(analyze(c_path, kind="npusim")), encoding="utf-8")
    rc = main(
        ["--baseline", str(b_json), "--candidate", str(c_json), "--format", "json"]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["findings"] == raw_payload["findings"]
    assert payload["overlaps"] == raw_payload["overlaps"]
