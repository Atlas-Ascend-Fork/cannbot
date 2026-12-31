# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Regression cases for issue 1 using local captures and a synthetic profiler."""

import json
from pathlib import Path

import pytest

from test_profile_evidence import evidence, fixture, text, write, fake_capture
import collect_profile as collector
from msopprof_fixture import backend
import report_common


def load(path):
    return json.loads(Path(path).read_text())


def register(path, plan):
    registration = path.with_name(path.stem + "-registration.json")
    write(
        registration,
        {"artifacts": [write(path, plan)], "issued_at": "2025-01-01T00:00:00+00:00"},
    )
    return registration


@pytest.fixture
def measurement(tmp_path, monkeypatch, mock_device_lease):
    paths = fixture(tmp_path, samples=False, count=1)
    plan = load(paths[0])
    register(paths[0], plan)
    monkeypatch.setenv("ASCEND_HOME_PATH", "/example/cann")
    calls = fake_capture(monkeypatch, plan)
    return paths[0], paths[0].with_name("plan-registration.json"), plan, calls


def test_plain_build_log_and_frozen_interpreter_preserve_artifact_checks(tmp_path):
    paths = fixture(tmp_path)
    plan = load(paths[0])
    entry = plan["identities"]["candidate"]
    execution_path = entry["execution_identity"]["path"]
    execution = load(execution_path)
    build = execution["targets"][0]["build"]
    build["log"] = text(Path(build["log"]["path"]), "Build completed successfully.\n")
    entry["execution_identity"] = write(Path(execution_path), execution)
    precision = load(entry["precision"]["path"])
    precision["execution_identity"] = entry["execution_identity"]
    entry["precision"] = write(Path(entry["precision"]["path"]), precision)
    entry["launcher"] = text(tmp_path / "python", "synthetic interpreter")
    entry["runner"] = [entry["launcher"]["path"], "run.py", "--dry-run"]
    write(paths[0], plan)
    evidence.validate_plan(paths[0])
    Path(entry["launcher"]["path"]).write_text("changed interpreter")
    with pytest.raises(ValueError, match="changed"):
        evidence.validate_plan(paths[0])
    text(Path(entry["launcher"]["path"]), "synthetic interpreter")
    Path(build["artifacts"][0]["path"]).write_text("changed operator")
    with pytest.raises(ValueError, match="artifact identity changed"):
        evidence.validate_plan(paths[0])


def test_extraction_recovery_uses_same_raw_capture(measurement, tmp_path, monkeypatch):
    plan_path, registration, _, calls = measurement
    extract = backend.extract_attempt

    def fail_once(plan, identity, attempt, directory):
        report_common.capture_manifest(attempt, directory / "output", directory)
        monkeypatch.setattr(backend, "extract_attempt", extract)
        raise ValueError("temporary parser failure")

    monkeypatch.setattr(backend, "extract_attempt", fail_once)
    out = tmp_path / "collection"
    with pytest.raises(ValueError, match="retained needs_review"):
        collector.collect(plan_path, registration, out)
    path = out / "sample-00/attempt-00/attempt.json"
    before = load(path)
    assert "temporary parser failure" in before["error"]
    recovery = collector.collect(plan_path, registration, out)
    assert recovery["capture_count"] == recovery["reused_count"] == 1
    assert recovery["retry_count"] == 0
    after = load(path)
    assert after["status"] == "valid"
    assert after["archive"] == before["archive"]
    assert load(after["recovery_history"][0]["path"]) == before
    collector.collect(plan_path, registration, out)
    assert len(calls) == 2


@pytest.mark.parametrize("bad_target", [False, True])
def test_old_report_failure_recovers_only_verified_timing(
    measurement, tmp_path, bad_target
):
    plan_path, registration, _, calls = measurement
    out = tmp_path / "collection"
    collector.collect(plan_path, registration, out)
    path = out / "sample-00/attempt-00/attempt.json"
    attempt = load(path)
    attempt.update(status="needs_review", error="optional report parser failed")
    if bad_target:
        raw = path.parent / "output/OpBasicInfo.csv"
        raw.write_text(raw.read_text().replace("baseline", "unrelated"))
    write(path, attempt)
    if bad_target:
        with pytest.raises(ValueError, match="needs review"):
            collector.collect(plan_path, registration, out)
        assert load(path)["status"] == "needs_review"
    else:
        collector.collect(plan_path, registration, out)
        assert load(path)["status"] == "valid"
    assert len(calls) == 2


def next_plan(plan, old, destination):
    plan = json.loads(json.dumps(plan))
    plan["identities"]["candidate"]["runner"].append("--new-candidate")
    plan["reuse"] = {
        "baseline": {
            "collection": evidence.receipt(old / "collection.json"),
            "variant": "baseline",
        }
    }
    return plan, register(destination, plan)


def test_prepare_reuse_matches_full_side_before_registration(measurement, tmp_path):
    plan_path, registration, plan, calls = measurement
    old = tmp_path / "first"
    collector.collect(plan_path, registration, old)
    source = old / "collection.json"
    draft = tmp_path / "draft.json"
    destination = tmp_path / "reusable.json"
    plan["identities"]["candidate"]["runner"].append("--change")
    write(draft, plan)
    before = draft.read_bytes()
    result = collector.prepare_reuse(draft, source, destination)
    assert result["reused_count"] == 1
    assert draft.read_bytes() == before
    with pytest.raises(FileExistsError):
        collector.prepare_reuse(draft, source, destination)
    bound = load(destination)
    assert set(bound["reuse"]) == {"baseline"}
    collector.collect(destination, register(destination, bound), tmp_path / "second")
    assert len(calls) == 3
    plan["identities"]["baseline"]["runner"].append("--changed")
    write(draft, plan)
    rejected = tmp_path / "invalid.json"
    with pytest.raises(ValueError, match="identical reference"):
        collector.prepare_reuse(draft, source, rejected)
    assert not rejected.exists()


def test_formal_collection_waits_for_screening_and_rechecks_inputs(
    measurement, tmp_path, monkeypatch, mock_device_lease
):
    import fcntl
    import device_lease

    plan_path, registration, plan, calls = measurement
    with (mock_device_lease / "ops-perf-device-0.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)

        def switch(_):
            fcntl.flock(lock, fcntl.LOCK_UN)
            write(plan_path, {**plan, "effect_case_id": "other"})

        # Exercise the polling fallback on hosts without flock(1).
        lookup = device_lease.shutil.which
        monkeypatch.setattr(
            device_lease.shutil,
            "which",
            lambda name: None if name == "flock" else lookup(name),
        )
        monkeypatch.setattr(device_lease.time, "sleep", switch)
        with pytest.raises(ValueError, match="plan changed while queued"):
            collector.collect(plan_path, registration, tmp_path / "out", wait_seconds=5)
    assert calls == []


def test_new_candidate_reuses_baseline_and_keeps_original_receipts(
    measurement, tmp_path
):
    plan_path, registration, plan, calls = measurement
    old, new = tmp_path / "first", tmp_path / "second"
    collector.collect(plan_path, registration, old)
    old_row = load(old / "collection.json")["samples"][0]
    destination = tmp_path / "next.json"
    _, registered = next_plan(plan, old, destination)
    totals = collector.collect(destination, registered, new)
    assert totals["capture_count"] == totals["reused_count"] == 1
    assert totals["wall_seconds"] >= totals["tool_elapsed_seconds"] > 0
    before = (new / "collection.json").read_bytes()
    assert load(new / "collection.json")["timing"]["capture_count"] == 1
    rows = load(new / "collection.json")["samples"]
    assert rows[0]["attempts"] == old_row["attempts"]
    assert rows[0]["reused_from"]["collection"] == evidence.receipt(
        old / "collection.json"
    )
    assert len(calls) == 3  # two original captures, then only the new candidate
    hot = collector.collect(destination, registered, new)
    assert hot["reused_count"] == 2
    assert hot["tool_elapsed_seconds"] == hot["capture_count"] == 0
    assert before == (new / "collection.json").read_bytes()
    assert len(calls) == 3


@pytest.mark.parametrize(
    "change",
    ["runner", "device", "frequency", "environment", "archive", "sample_coverage"],
)
def test_reuse_rejects_changed_conditions_or_evidence_before_capture(
    measurement, tmp_path, change
):
    plan_path, registration, plan, calls = measurement
    old = tmp_path / "first"
    collector.collect(plan_path, registration, old)
    destination = tmp_path / "next.json"
    plan, _ = next_plan(plan, old, destination)
    if change == "runner":
        plan["identities"]["baseline"]["runner"].append("--changed")
    elif change == "device":
        plan["physical_device"] = 1
    elif change == "frequency":
        plan["frequency_policy"] = "record_only"
    elif change == "environment":
        plan["environment"]["ASCEND_HOME_PATH"] = "/different/cann"
    elif change == "archive":
        (old / "sample-00/attempt-00/capture-manifest.json").write_text("tampered")
    else:
        collection = load(old / "collection.json")
        collection["samples"] = collection["samples"][1:]
        plan["reuse"]["baseline"]["collection"] = write(
            old / "collection.json", collection
        )
    registered = register(destination, plan)
    with pytest.raises(ValueError, match="differ|changed|complete"):
        collector.collect(destination, registered, tmp_path / "second")
    assert len(calls) == 2


def test_resume_rechecks_execution_artifacts(measurement, tmp_path):
    plan_path, registration, _, calls = measurement
    out = tmp_path / "captures"
    collector.collect(plan_path, registration, out)
    (tmp_path / "candidate/runner").write_text("changed after collection")
    with pytest.raises(ValueError, match="changed"):
        collector.collect(plan_path, registration, out)
    assert len(calls) == 2


@pytest.mark.parametrize("side", ["candidate", "baseline"])
def test_baseline_only_then_extend_one_side(measurement, tmp_path, side, monkeypatch):
    _, _, plan, calls = measurement

    def collect(name, data):
        path = tmp_path / f"{name}.json"
        out = tmp_path / name
        collector.collect(path, register(path, data), out)
        return evidence.receipt(out / "collection.json")

    single = json.loads(json.dumps(plan))
    del single["candidate_variant"], single["identities"]["candidate"]
    single["order"] = single["order"][:1]
    original = collect("initial-captures", single)
    assert len(calls) == 1
    assert not (tmp_path / "initial-captures/candidate.csv").exists()

    plan["reuse"] = {"baseline": {"collection": original, "variant": "baseline"}}
    comparison = collect("comparison", plan)
    assert len(calls) == 2
    plan["reuse"] = {
        v: {"collection": comparison, "variant": v} for v in plan["identities"]
    }
    for i in (1, 2):
        plan["order"].append(dict(slot=i + 1, variant=side, sample_index=i))

    samples = []
    reduce_samples = collector.report_contract.reduce_samples

    def record(values, statistic):
        samples.append(len(values))
        return reduce_samples(values, statistic)

    monkeypatch.setattr(collector.report_contract, "reduce_samples", record)
    extended = collect("extended", plan)
    assert len(calls) == 4
    assert samples == ([1, 3] if side == "candidate" else [3, 1])
    assert load(extended["path"])["timing"]["reused_count"] == 2
    plan["reuse"][side]["collection"] = extended
    collect("again", plan)
    assert len(calls) == 4
    plan["order"] = plan["order"][:2]
    with pytest.raises(ValueError, match="complete side"):
        collect("subset", plan)
