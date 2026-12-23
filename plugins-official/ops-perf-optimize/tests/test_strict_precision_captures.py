# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# SPDX-License-Identifier: CANN-2.0
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# the CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You should not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Run the strict gate CLI on independent offline capture bundles."""

import csv
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest


SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "skills/ops-perf-optimize-workflow/scripts/strict_precision_gate.py"
)
ORIGINAL = "a" * 40
CANDIDATE = "b" * 40
SOC = "Ascend950"


def _write_json(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


def write_bundle(path, commit):
    path.parent.mkdir()
    rows = []
    for inventory, slots in (
        (
            "functional",
            [
                ("float32", [1.00015], [1.00010], [1.0]),
                ("float16", [], [], []),
                ("int32", [7], [7], [7]),
            ],
        ),
        ("performance", [("float32", [10.0], [10.0], [10.0])]),
    ):
        row = {
            "case_id": "shared",
            "soc": SOC,
            "inventory": inventory,
            "outputs": [],
        }
        row["runtime"] = f"{inventory}-runtime.json"
        _write_json(
            path.parent / row["runtime"],
            {"implementation": commit, "status": "PASS"},
        )
        row["inputs"] = [f"{inventory}-input.npy"]
        np.save(path.parent / row["inputs"][0], np.array([1.0], dtype=np.float32))
        for idx, (dtype, candidate, baseline, golden) in enumerate(slots):
            slot = {"dtype": dtype, "actual": f"{inventory}-{idx}-actual.npy"}
            np.save(
                path.parent / slot["actual"],
                np.array(baseline if commit == ORIGINAL else candidate, dtype=dtype),
            )
            if commit == ORIGINAL:
                slot["golden"] = f"{inventory}-{idx}-golden.npy"
                np.save(path.parent / slot["golden"], np.array(golden, dtype=dtype))
            row["outputs"].append(slot)
        rows.append(row)
    doc = {"implementation": commit, "cases": rows}
    _write_json(path, doc)


def make_captures(tmp_path):
    collections = {}
    for name in ("functional_acceptance", "functional_full", "performance_full"):
        path = tmp_path / (name + ".csv")
        declared = (
            ("float32", "float16", "int32")
            if name.startswith("functional")
            else ("float32",)
        )
        with path.open("w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(
                ["case_id", "output_dtypes", "is_enabled", "expected_error"]
            )
            writer.writerow(["shared", repr(declared), "true", ""])
            writer.writerow(
                ["expected-error", repr(declared), "false", "invalid argument"]
            )
        collections[name] = {
            "path": str(path),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
    manifest_path = tmp_path / "case-set-manifest.json"
    manifest = {
        "configuration": {
            "target_socs": [SOC],
            "strict_precision_mode": True,
            "strict_precision_level": "L2",
        },
        "inputs": {"code": {"git": {"head_commit": ORIGINAL}}},
        "collections": collections,
    }
    _write_json(manifest_path, manifest)

    baseline_path = tmp_path / "baseline" / "strict-baseline.json"
    candidate_path = tmp_path / "candidate" / "capture.json"
    write_bundle(baseline_path, ORIGINAL)
    write_bundle(candidate_path, CANDIDATE)
    return manifest_path, baseline_path, candidate_path


@pytest.fixture
def captures(tmp_path):
    return make_captures(tmp_path)


def _run(captures, scope="round"):
    manifest, _, candidate = captures
    completed = subprocess.run(
        (
            sys.executable,
            str(SCRIPT),
            "--manifest",
            str(manifest),
            "--candidate",
            str(candidate),
            "--scope",
            scope,
        ),
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.stdout, completed.stderr
    return completed.returncode, json.loads(completed.stdout)


def test_level_gates_and_mixed_inventory(captures):
    manifest_path, baseline_path, candidate_path = captures
    manifest = json.loads(manifest_path.read_text())
    candidate = json.loads(candidate_path.read_text())
    array = np.load(
        candidate_path.parent / candidate["cases"][0]["outputs"][0]["actual"]
    )
    # An ordinary permissive relative-tolerance run would pass.
    np.testing.assert_allclose(array, [1.0], rtol=2e-4)
    original = {p.name: p.read_bytes() for p in baseline_path.parent.iterdir()}
    code, report = _run(captures)
    assert code == 1
    assert report["level"] == "L2" and not report["passed"]
    first, empty, integer = report["results"]
    assert not first["passed"]
    assert first["diagnosis"]["evidence"]["worst_index"] == [0]
    assert "diagnosis" not in empty and "diagnosis" not in integer
    assert 1.2 < first["result"]["mare"] < 1.5
    assert empty["passed"] and empty["result"]["large_count"] == 0
    assert integer["applicable"] is False and integer["standard"] == "original"

    manifest["configuration"]["strict_precision_level"] = "L1"
    _write_json(manifest_path, manifest)
    code, report = _run(captures, "final")
    assert code == 0
    assert report["passed"]
    assert all("diagnosis" not in row for row in report["results"])
    assert {(r["inventory"], r["case_id"]) for r in report["results"]} == {
        ("functional", "shared"),
        ("performance", "shared"),
    }
    assert {p.name: p.read_bytes() for p in baseline_path.parent.iterdir()} == original


@pytest.mark.parametrize(
    "corruption,reason",
    [
        ("missing-case", "missing captured case"),
        ("missing-slot", "differ from frozen declaration"),
        ("missing-runtime", "runtime"),
        ("missing-golden", "golden"),
        ("changed-input", "inputs differ"),
        ("wrong-output-dtype", "conflicts with declaration"),
        ("same-golden", "independent candidate capture"),
    ],
)
def test_fail_closed_on_incomplete_or_aliased_evidence(captures, corruption, reason):
    _, baseline_path, candidate_path = captures
    baseline = json.loads(baseline_path.read_text())
    candidate = json.loads(candidate_path.read_text())
    row = candidate["cases"][0]
    if corruption == "missing-case":
        candidate["cases"].pop(0)
    elif corruption == "missing-slot":
        row["outputs"].pop()
    elif corruption == "missing-runtime":
        (candidate_path.parent / row["runtime"]).unlink()
    elif corruption == "missing-golden":
        (baseline_path.parent / baseline["cases"][0]["outputs"][0]["golden"]).unlink()
    elif corruption == "changed-input":
        np.save(
            candidate_path.parent / row["inputs"][0], np.array([2.0], dtype=np.float32)
        )
    elif corruption == "wrong-output-dtype":
        np.save(
            candidate_path.parent / row["outputs"][0]["actual"],
            np.array([1], dtype=np.int32),
        )
    elif corruption == "same-golden":
        row["outputs"][0]["actual"] = str(
            baseline_path.parent / baseline["cases"][0]["outputs"][0]["golden"]
        )
    _write_json(candidate_path, candidate)
    code, report = _run(captures)
    assert code == 2
    assert reason in report["error"]


def test_custom_limits_drive_real_capture_gate(captures):
    path, _, _ = captures
    manifest = json.loads(path.read_text())
    level = manifest["configuration"]
    level["strict_precision_level"] = "L2"
    _write_json(path, manifest)
    code, preset = _run(captures)
    level.update(
        strict_precision_level="CUSTOM",
        strict_precision_limits={"mare_ratio": 2, "mere_ratio": 1.2, "rmse_ratio": 1.2},
    )
    _write_json(path, manifest)
    custom_code, custom = _run(captures)
    assert code == custom_code == 1
    assert custom["results"][0]["config"] == preset["results"][0]["config"]
    assert custom["results"][0]["result"] == preset["results"][0]["result"]
    level["strict_precision_limits"] = dict.fromkeys(
        level["strict_precision_limits"], 2
    )
    _write_json(path, manifest)
    assert _run(captures)[0] == 0
