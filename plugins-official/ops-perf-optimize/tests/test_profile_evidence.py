# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Exercise registered captures with synthetic local process receipts."""

import csv
import json
import os
import statistics
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills/ops-perf-optimize-workflow/scripts"
sys.path.insert(0, str(SCRIPTS))
import profile_evidence as evidence
from prepare_case_sets import code_identity, identity as file_identity
from device_fixture import bind_plan, process_receipt
from msopprof_fixture import backend
import report_common


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))
    return evidence.receipt(path)


def text(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value)
    return evidence.receipt(path)


def raw_csv(root, variant, pid, duration, frequency=1650, **updates):
    info = {
        "Op Name": variant,
        "Op Type": "mix",
        "Task Duration(us)": duration,
        "Device Id": 0,
        "Pid": pid,
        "Block Dim": 32,
        "Current Freq": frequency,
        "Rated Freq": 1650,
    }
    info.update(updates)
    with (root / "OpBasicInfo.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=info)
        writer.writeheader()
        writer.writerow(info)


def fake_capture(monkeypatch, plan, frequency=1650):
    """Simulate only the CLI and device. Use production capture, validation and recovery."""
    calls = []
    import device_lease

    monkeypatch.setattr(device_lease, "observe", lambda device: {"device": device})
    monkeypatch.setattr(
        backend.device_context, "probe", lambda *args: plan["device_binding"]
    )

    def run(command, cwd, environment, log):
        calls.append(command)
        root = report_common.output_path({"command": command})
        variant = Path(cwd).name
        pid = 10000 + len(calls)
        runner_start = command.index("--") + 1
        process_receipt(root.parent, plan, command[runner_start:], pid)
        raw_csv(root, variant, pid, 100 if variant == "baseline" else 90, frequency)
        log.write_text("captured")
        return 0

    monkeypatch.setattr(report_common, "run_capture", run)
    return calls


def sample(plan, row, folder, **changes):
    root = folder / "output"
    root.mkdir(parents=True, exist_ok=True)
    identity = plan["identities"][row["variant"]]
    target = process_receipt(
        folder, plan, identity["runner"], int(changes.get("Pid", 1000 + row["slot"]))
    )
    value = (100 if row["variant"] == "baseline" else 90) + row["sample_index"] / 100
    raw_csv(root, row["variant"], 1000 + row["slot"], value, **changes)
    issued = datetime(2025, 1, 1, tzinfo=timezone.utc)
    attempt = {
        "schema_version": 1,
        **row,
        "protocol": plan["protocol"],
        "physical_device": 0,
        "logical_device": 0,
        "device_binding": plan["device_binding"],
        "device_binding_file": write(
            folder / "device-binding.json", plan["device_binding"]
        ),
        "target_process": target,
        "effect_case_id": plan["effect_case_id"],
        "status": "valid",
        "returncode": 0,
        "environment": plan["environment"],
        "started_at": (issued + timedelta(seconds=1 + row["slot"] * 2)).isoformat(),
        "ended_at": (issued + timedelta(seconds=2 + row["slot"] * 2)).isoformat(),
        "command": backend.command(plan, identity, root),
        "comparison_identity": identity,
        "run_log": text(folder / "run.log", "captured"),
    }
    backend.extract_attempt(plan, identity, attempt, folder)
    return write(folder / "attempt.json", attempt), value


def screening(paths, case="case", snapshot=None, candidate_input=None):
    plan = json.loads(paths[0].read_text())
    root = paths[0].parent / ("different-input" if candidate_input else "screen") / case
    plan["effect_case_id"] = case
    result = {}
    for side in ("baseline", "candidate"):
        plan["identities"][side]["input_snapshot"] = (
            candidate_input
            if side == "candidate" and candidate_input
            else snapshot or plan["snapshot"]
        )
    plan_path = root / "plan.json"
    write(plan_path, plan)
    for slot, side in enumerate(("baseline", "candidate")):
        ref, _ = sample(plan, plan["order"][slot], root / side)
        out = root / side / "report"
        backend.build_bound_report(plan_path, Path(ref["path"]), out)
        result[side] = evidence.receipt(out / "profile-report.json")
    return result


def fixture(tmp_path, *, external_comparator=False, samples=True, count=3):
    original = tmp_path / "original"
    original.mkdir()
    (original / "operator.cpp").write_text("int operator_body() { return 1; }")
    comparator_root = tmp_path / "test-framework" if external_comparator else original
    comparator = text(
        comparator_root / "compare.py",
        "# synthetic original comparator\n",
    )
    candidate = tmp_path / "optimized"
    candidate.mkdir()
    (candidate / "operator.cpp").write_text("int operator_body() { return 2; }")
    snapshot = write(
        tmp_path / "snapshot.json",
        {str(tmp_path / "input.bin"): text(tmp_path / "input.bin", "input")["sha256"]},
    )
    policy = write(
        tmp_path / "precision-policy.json",
        {"basis": "original_comparator", "comparator": comparator},
    )
    identities = {}
    for variant, source in [("baseline", original), ("candidate", candidate)]:
        folder = tmp_path / variant
        binary = text(folder / "runner", "synthetic test executable " + variant)
        source_id = code_identity(source)
        build_log = text(
            folder / "build.log", source_id["sha256"] + " " + binary["sha256"]
        )
        probe = text(folder / "probe.log", binary["path"])
        runtime = write(
            folder / "runtime.json",
            {
                "method": "synthetic process map",
                "source_artifacts": [probe],
                "loaded_artifacts": [binary],
            },
        )
        identity = write(
            folder / "execution.json",
            {
                "schema_version": 1,
                "source": source_id,
                "targets": [
                    {
                        "target_soc": "Ascend950",
                        "build": {
                            "command": "synthetic build",
                            "log": build_log,
                            "artifacts": [binary],
                        },
                        "runtime": {
                            "evidence": runtime,
                            "source_artifacts": [probe],
                            "loaded_artifacts": [binary],
                        },
                    }
                ],
            },
        )
        precision = write(
            folder / "precision.json",
            {
                "status": "strict_pass",
                "case_id": "case",
                "source": source_id,
                "input_snapshot": snapshot,
                "execution_identity": identity,
                "policy": policy,
                "returncode": 0,
                "comparison_log": text(folder / "compare.log", "PASS"),
                "actual_output": text(folder / "output.bin", "output"),
            },
        )
        identities[variant] = {
            "execution_identity": identity,
            "precision": precision,
            "report_op_name": variant,
            "block_dim": 32,
            "generated": [],
            "runner": [binary["path"], "--dry-run"],
            "cwd": str(folder),
        }
    inventory = text(tmp_path / "cases.csv", "case_id\ncase\n")
    manifest = write(
        tmp_path / "manifest.json",
        {
            "configuration": {
                "target_socs": ["Ascend950"],
                "performance_standard": {"samples_per_variant": count},
            },
            "inputs": {"code": code_identity(original)},
            "collections": {"performance": inventory},
        },
    )
    order = []
    for pair in range(count):
        variants = (
            ["baseline", "candidate"] if pair % 2 == 0 else ["candidate", "baseline"]
        )
        order += [
            {"slot": pair * 2 + i, "variant": v, "sample_index": pair}
            for i, v in enumerate(variants)
        ]
    tool = text(tmp_path / "msopprof", "synthetic tool fixture")
    plan = {
        "schema_version": 1,
        "kind": evidence.KIND,
        "manifest": manifest,
        "collection": "performance",
        "effect_case_id": "case",
        "soc": "Ascend950",
        "physical_device": 0,
        "logical_device": 0,
        "rated_frequency_mhz": 1650,
        "protocol": backend.PROTOCOL,
        "samples_per_variant": count,
        "snapshot": snapshot,
        "precision_policy": policy,
        "baseline_variant": "baseline",
        "candidate_variant": "candidate",
        "identities": identities,
        "order": order,
        "tool": tool,
        "report_context": {"capabilities": {"tool": tool}},
        "retry_policy": "failed_without_published_report_only",
    }
    bind_plan(plan, environment={**os.environ, "ASCEND_HOME_PATH": "/example/cann"})
    plan_path = tmp_path / "plan.json"
    plan_ref = write(plan_path, plan)
    issued = datetime(2025, 1, 1, tzinfo=timezone.utc)
    registration = tmp_path / "registration.json"
    write(registration, {"artifacts": [plan_ref], "issued_at": issued.isoformat()})
    rows = []
    values = {}
    for row in order if samples else []:
        ref, value = sample(plan, row, tmp_path / "captures" / str(row["slot"]))
        values.setdefault(row["variant"], []).append(value)
        rows.append({**row, "attempts": [ref]})
    collection = tmp_path / "collection.json"
    write(
        collection,
        {"schema_version": 1, "kind": evidence.KIND, "plan": plan_ref, "samples": rows},
    )
    baseline = tmp_path / "baseline.csv"
    candidate_csv = tmp_path / "candidate.csv"
    for variant, times in values.items():
        path = tmp_path / f"{variant}.csv"
        text(path, f"case_id,total_us\ncase,{statistics.median(times)}\n")
    return plan_path, registration, collection, baseline, candidate_csv


def replay(paths):
    """Run both sides through actual collection and reparse all their raw data."""
    import collect_profile

    plan = json.loads(paths[0].read_text())
    plan["reuse"] = {
        side: {"collection": evidence.receipt(paths[2]), "variant": side}
        for side in plan["identities"]
    }
    out = paths[0].parent / "replayed"
    plan_path = paths[0].with_name("replay-plan.json")
    registration = paths[1].with_name("replay-registration.json")
    write(
        registration,
        {"artifacts": [write(plan_path, plan)], "issued_at": "2025-01-02T00:00:00Z"},
    )
    collect_profile.collect(plan_path, registration, out)
    return out


def edit_sample(paths, index, **changes):
    collection = json.loads(paths[2].read_text())
    row = collection["samples"][index]
    plan = json.loads(paths[0].read_text())
    metadata = {k: row[k] for k in ("slot", "variant", "sample_index")}
    ref, _ = sample(
        plan, metadata, paths[0].parent / "captures" / str(index), **changes
    )
    row["attempts"] = [ref]
    write(paths[2], collection)


def test_replay_uses_each_independent_process_once(tmp_path):
    paths = fixture(tmp_path)
    out = replay(paths)
    collection = json.loads((out / "collection.json").read_text())
    assert collection["timing"]["reused_count"] == 6
    assert collection["timing"]["capture_count"] == 0
    assert (out / "baseline.csv").read_text() == paths[3].read_text()
    assert (out / "candidate.csv").read_text() == paths[4].read_text()


def test_external_original_comparator(tmp_path):
    replay(fixture(tmp_path, external_comparator=True))


def test_registration_consumes_file_receipt_in_frozen_manifest(tmp_path):
    paths = fixture(tmp_path)
    plan = json.loads(paths[0].read_text())
    manifest_path = Path(plan["manifest"]["path"])
    manifest = json.loads(manifest_path.read_text())
    request_path = tmp_path / "optimization-request.json"
    write(request_path, manifest["configuration"])
    manifest["request"] = file_identity(request_path)
    assert manifest["request"]["kind"] == "file"
    plan["manifest"] = write(manifest_path, manifest)
    write(paths[0], plan)
    evidence.validate_plan(paths[0])
    request_path.write_text("changed")
    with pytest.raises(ValueError, match="changed"):
        evidence.validate_plan(paths[0])


@pytest.mark.parametrize(
    "metadata",
    [
        {"kind": "directory"},
        {"kind": None},
        {"kind": "file", "unreviewed": True},
    ],
)
def test_receipt_rejects_nonfile_and_unknown_metadata(tmp_path, metadata):
    item = text(tmp_path / "artifact.json", "{}")
    with pytest.raises(ValueError, match="canonical absolute artifact receipt"):
        evidence.bind({**item, **metadata})


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"Current Freq": None}, "frequency"),
        ({"Current Freq": 1600}, "frequency"),
        ({"Device Id": 1}, "DEVICE_ID_MISMATCH"),
        ({"Op Name": "unrelated"}, "comparison target ambiguous/missing"),
        ({"Task Duration(us)": None}, "Duration"),
    ],
)
def test_raw_identity_and_unavailable_values_cannot_be_hidden_by_rehashing(
    tmp_path, changes, message
):
    paths = fixture(tmp_path)
    with pytest.raises(ValueError, match=message):
        edit_sample(paths, 1, **changes)
        replay(paths)


def test_replaying_or_copying_a_capture_does_not_create_an_independent_sample(tmp_path):
    paths = fixture(tmp_path)
    edit_sample(paths, 1, Pid=1000)
    with pytest.raises(ValueError, match="independent"):
        replay(paths)


def test_replay_recomputes_headline_from_all_registered_samples(tmp_path):
    paths = fixture(tmp_path)
    text(paths[4], "case_id,total_us\ncase,89\n")
    out = replay(paths)
    assert (out / "candidate.csv").read_text().splitlines()[-1] == "case,90.01"


def test_missing_capture_is_pending_not_an_improvement(tmp_path):
    paths = fixture(tmp_path)
    data = json.loads(paths[2].read_text())
    data["samples"].pop()
    write(paths[2], data)
    with pytest.raises(ValueError, match="complete side"):
        replay(paths)


def test_archive_tampering_invalidates_reuse(tmp_path):
    paths = fixture(tmp_path)
    (tmp_path / "captures/0/capture-manifest.json").write_text("changed")
    with pytest.raises(ValueError, match="changed"):
        replay(paths)


def add_failed_attempt(paths, published=False, present=False):
    collection = json.loads(paths[2].read_text())
    row = collection["samples"][0]
    success = json.loads(Path(row["attempts"][0]["path"]).read_text())
    failed = {
        k: v
        for k, v in success.items()
        if k not in ["archive", "summary", "import_log", "import_returncode"]
    }
    failed.update(
        status="failed",
        started_at="2025-01-01T00:00:00.100000+00:00",
        ended_at="2025-01-01T00:00:00.500000+00:00",
        returncode=0,
    )
    archive = paths[0].parent / "failure/output"
    plan = json.loads(paths[0].read_text())
    failed["command"] = backend.command(plan, failed["comparison_identity"], archive)
    failed["run_log"] = text(archive.parent / "run.log", "child failed before launch")
    if published:
        failed["archive"] = text(archive.parent / "capture-manifest.json", "published")
    if present:
        text(archive / "OpBasicInfo.csv", "a previous output needs review")
    row["attempts"].insert(0, write(archive.parent / "attempt.json", failed))
    write(paths[2], collection)


def test_wrapper_zero_without_archive_can_be_retained_then_retried(tmp_path):
    paths = fixture(tmp_path)
    add_failed_attempt(paths)
    replay(paths)


@pytest.mark.parametrize("published,present", [(True, False), (False, True)])
def test_published_or_existing_archive_cannot_be_discarded_for_resampling(
    tmp_path, published, present
):
    paths = fixture(tmp_path)
    add_failed_attempt(paths, published, present)
    with pytest.raises(ValueError, match="partial/published"):
        replay(paths)


def test_source_change_invalidates_reused_precision(tmp_path):
    paths = fixture(tmp_path)
    (tmp_path / "optimized/operator.cpp").write_text("new unverified operator body")
    with pytest.raises(ValueError, match="source|changed"):
        replay(paths)


def test_statistic_change_replays_independent_samples_without_collection(tmp_path):
    paths = fixture(tmp_path)
    plan = json.loads(paths[0].read_text())
    write(
        tmp_path / "workflow-state.json",
        {
            "manifest": plan["manifest"],
            "operator": {"performance_overrides": {"statistic": "min"}},
        },
    )
    frozen = paths[2].read_bytes()
    out = replay(paths)
    result = json.loads((out / "collection.json").read_text())
    assert result["statistic"] == "min"
    assert result["timing"]["capture_count"] == 0
    assert result["timing"]["reused_count"] == 6
    assert float((out / "candidate.csv").read_text().split(",")[-1]) == 90
    assert paths[2].read_bytes() == frozen
