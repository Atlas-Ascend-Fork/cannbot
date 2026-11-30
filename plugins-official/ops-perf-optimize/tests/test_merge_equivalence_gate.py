# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Both merge paths require per-SoC gates, including reused measurements."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "ops-perf-optimize-workflow" / "scripts"))
from workflow_state import check_phase_artifacts  # noqa: E402
from prepare_case_sets import identity  # noqa: E402
from validate_postprocess_performance import validate  # noqa: E402


def manifest(tmp_path: Path) -> Path:
    path = tmp_path / "run-manifest.json"
    inventory = tmp_path / "inventory.csv"
    inventory.write_text("case_id,is_enabled\nc1,true\n", encoding="utf-8")
    path.write_text(json.dumps({
        "schema_version": 2,
        "configuration": {
            "target_socs": ["Ascend950"],
            "backend": "ascendc",
            "tuning_mode": "standard",
            "precision_diagnosis_policy": "persistent",
            "performance_effect_policy": {"id": "legacy_jitter_v1", "version": 1},
        },
        "collections": {kind: identity(inventory) for kind in ("functional_full", "performance_full")},
        "inputs": {"code": None},
    }), encoding="utf-8")
    return path


def equivalence(tmp_path: Path, decision: str = "fast_forward", eligible: bool = True) -> Path:
    smoke = tmp_path / "smoke-report.json"
    smoke.write_text(json.dumps({"cases": 40, "result": "PASS"}), encoding="utf-8")
    path = tmp_path / "merge-equivalence.json"
    path.write_text(json.dumps({
        "schema_version": 1,
        "decision": decision,
        "evidence_reuse_eligible": eligible,
        "ff_check": {"target_head": "a" * 40, "candidate": "a" * 40, "merged": "a" * 40},
        "tree_identity": {"merged_tree": "t" * 40, "candidate_tree": "t" * 40,
                          "equal": decision == "fast_forward"},
        "blob_identity": {"files_checked": 3, "mismatches": []},
        "baseline_for_diff": "b" * 40,
        "rebuild": {"rebuild_sha256": hashlib.sha256(b"x").hexdigest(),
                     "accepted_sha256": hashlib.sha256(b"x").hexdigest(),
                     "matches_accepted": True},
        "smoke": {"path": str(smoke), "sha256": hashlib.sha256(smoke.read_bytes()).hexdigest()},
        "evidence_reuse": [] if not eligible else [
            {"kind": "performance-full", "soc": "Ascend950",
             "source": "final.performance", "identity": "a" * 40},
        ],
    }), encoding="utf-8")
    return path


def report(tmp_path: Path) -> Path:
    path = tmp_path / "VERIFY_REPORT.md"
    path.write_text("# synthetic verify report\n", encoding="utf-8")
    return path


def reused_gate(tmp_path: Path, manifest_path: Path, candidate_us: float = 100) -> str:
    baseline = tmp_path / "baseline.csv"
    baseline.write_text("case_id,total_us\nc1,100\n", encoding="utf-8")
    candidate = tmp_path / "candidate.csv"
    candidate.write_text(f"case_id,total_us\nc1,{candidate_us}\n", encoding="utf-8")
    gate_path = tmp_path / "postprocess-performance-Ascend950.json"
    paths = dict.fromkeys(("functional", "performance"), (baseline, candidate))
    gate_path.write_text(json.dumps(validate(manifest_path, "Ascend950", paths)), encoding="utf-8")
    return str(gate_path)


def test_fast_forward_rechecks_reused_measurements(tmp_path: Path) -> None:
    manifest_path = manifest(tmp_path)
    paths = [str(equivalence(tmp_path)), str(report(tmp_path))]
    with pytest.raises(ValueError, match="both full inventories"):
        check_phase_artifacts("integration", paths, manifest_path)
    with pytest.raises(ValueError, match="has regressions"):
        check_phase_artifacts("integration", paths + [reused_gate(tmp_path, manifest_path, 104)], manifest_path)
    extra = check_phase_artifacts("integration", paths + [reused_gate(tmp_path, manifest_path)], manifest_path)
    assert any("smoke-report.json" in item for item in extra)
    assert str(tmp_path / "candidate.csv") in extra


def test_selected_code_review_requires_registered_integration_report(tmp_path: Path) -> None:
    manifest_path = manifest(tmp_path)
    payload = json.loads(manifest_path.read_text())
    payload["configuration"]["code_review_skill"] = "ascendc-code-review"
    manifest_path.write_text(json.dumps(payload))
    paths = [str(equivalence(tmp_path)), str(report(tmp_path)), reused_gate(tmp_path, manifest_path)]
    review = tmp_path / "integration/code-review.md"
    review.parent.mkdir()
    review.write_text("Reviewed kernel.cpp at final, no findings.")
    with pytest.raises(ValueError, match="code-review.md"):
        check_phase_artifacts("integration", paths, manifest_path)
    assert str(review) in check_phase_artifacts("integration", paths + [str(review)], manifest_path)
    review.write_text("  ")
    with pytest.raises(ValueError, match="code-review.md"):
        check_phase_artifacts("integration", paths + [str(review)], manifest_path)


def test_concurrent_change_path_still_requires_per_soc_gates(tmp_path: Path) -> None:
    manifest_path = manifest(tmp_path)
    paths = [str(equivalence(tmp_path, decision="merge", eligible=False)), str(report(tmp_path))]
    with pytest.raises(ValueError, match="both full inventories"):
        check_phase_artifacts("integration", paths, manifest_path)


def test_ineligible_equivalence_requires_per_soc_gates(tmp_path: Path) -> None:
    manifest_path = manifest(tmp_path)
    paths = [str(equivalence(tmp_path, eligible=False)), str(report(tmp_path))]
    with pytest.raises(ValueError, match="both full inventories"):
        check_phase_artifacts("integration", paths, manifest_path)


def test_no_equivalence_and_no_gates_fails(tmp_path: Path) -> None:
    manifest_path = manifest(tmp_path)
    with pytest.raises(ValueError, match="both full inventories"):
        check_phase_artifacts("integration", [str(report(tmp_path))], manifest_path)
