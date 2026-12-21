# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Collector integration with a synthetic CLI boundary; never accesses an NPU."""

import json

import pytest

from test_profile_evidence import evidence, fixture, write, fake_capture, screening
import collect_profile as collector
import report_common


@pytest.mark.parametrize("samples", [1, 3])
def test_registered_collector_preserves_captures_on_resume(
    tmp_path, monkeypatch, samples
):
    from summarize_performance_effects import summarize

    paths = fixture(tmp_path, samples=False, count=samples)
    plan = json.loads(paths[0].read_text())
    plan["frequency_policy"] = "record_only"
    plan.pop("rated_frequency_mhz")
    registration = json.loads(paths[1].read_text())
    registration["artifacts"] = [write(paths[0], plan)]
    write(paths[1], registration)
    monkeypatch.setenv("ASCEND_HOME_PATH", "/example/cann")
    calls = fake_capture(monkeypatch, plan, 1600)
    out = tmp_path / "fresh-collection"
    collector.collect(paths[0], paths[1], out)
    assert len(calls) == samples * 2
    summary = summarize(out / "baseline.csv", out / "candidate.csv")
    assert summary["cases"][0]["classification"] == "improvement"
    collector.collect(paths[0], paths[1], out)
    assert len(calls) == samples * 2
    # A fresh registration cannot re-label previously collected samples.
    registration = json.loads(paths[1].read_text())
    registration["issued_at"] = "2025-01-02T00:00:00+00:00"
    write(paths[1], registration)
    with pytest.raises(ValueError, match="another plan or registration"):
        collector.collect(paths[0], paths[1], out)
    assert len(calls) == samples * 2


def test_outer_zero_with_no_report_is_a_retained_failure_not_success(
    tmp_path, monkeypatch
):
    paths = fixture(tmp_path, samples=False)
    monkeypatch.setenv("ASCEND_HOME_PATH", "/example/cann")
    fake_capture(monkeypatch, json.loads(paths[0].read_text()))

    def failed(command, cwd, environment, log):
        log.write_text("real outer exit 0; target failed before report creation")
        return 0

    monkeypatch.setattr(report_common, "run_capture", failed)
    out = tmp_path / "failed-collection"
    with pytest.raises(ValueError, match="retained failed"):
        collector.collect(paths[0], paths[1], out)
    attempt = json.loads((out / "sample-00/attempt-00/attempt.json").read_text())
    assert attempt["returncode"] == 0 and attempt["status"] == "failed"
    assert attempt["capture_seconds"] + attempt["parse_seconds"] == pytest.approx(
        attempt["tool_elapsed_seconds"]
    )
    assert attempt["wall_seconds"] >= attempt["tool_elapsed_seconds"]
    assert not (out / "collection.json").exists()


def test_screened_search_can_select_a_provisional_reference(
    tmp_path,
):
    import search_policy as search
    from summarize_performance_effects import summarize

    from test_profile_identity import git_fixture

    paths, plan, manifest, identities = git_fixture(tmp_path)
    paths[3].write_text("case_id,total_us\ncase,100\n")
    paths[4].write_text("case_id,total_us\ncase,90\n")
    summary = summarize(paths[3], paths[4])
    reports = screening(paths)
    result = {
        "outcome": "screened",
        "provisional": True,
        "screening_evidence": {"case": reports},
        "scheme_id": "candidate",
        "effect_summary": evidence.receipt(paths[3]),
    }
    contract = {"case_ids": ["case"], "target_socs": ["Ascend950"]}
    search.checked_screening(result, manifest, contract, identities, summary, [])
    # Selection only changes the working reference.
    record = {
        "performance": {
            "selected_candidate": "candidate",
            "round_summary": str(paths[3]),
        }
    }
    classification, _ = search.candidate_selection(
        record, result, summary, identities["candidate"], manifest, {"baseline"}
    )
    assert classification == "provisional_improvement"

    # Each case has its own input snapshot; only its two sides must agree.
    snapshot = write(tmp_path / "second-inputs.json", {"input": "second case"})
    second = screening(paths, "second", snapshot)
    result["screening_evidence"]["second"] = second
    contract["case_ids"].append("second")
    summary["cases"].append({**summary["cases"][0], "case_id": "second"})
    search.checked_screening(result, manifest, contract, identities, summary, [])
    result["screening_evidence"]["second"] = screening(
        paths, "second", snapshot, plan["snapshot"]
    )
    with pytest.raises(ValueError, match="inputs differ within case"):
        search.checked_screening(result, manifest, contract, identities, summary, [])
