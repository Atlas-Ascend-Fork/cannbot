# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

from pathlib import Path
import json
import sys
import pytest

sys.path.insert(
    0,
    str(
        Path(__file__).resolve().parents[1]
        / "skills/ops-perf-optimize-workflow/scripts"
    ),
)
import profile_payload
import profile_evidence
from receipts import receipt


def test_roundtrip_and_dedup(tmp_path):
    raw = tmp_path / "data.bin"
    raw.write_bytes(b"xy" * 1024 * 1024)
    store = tmp_path / "store"
    ref = profile_payload.pack(raw, store)
    assert ref == profile_payload.pack(raw, store)
    assert len(list(store.iterdir())) == 1
    dst = tmp_path / "replay"
    profile_payload.restore(ref, dst)
    assert dst.read_bytes() == raw.read_bytes()
    with pytest.raises(FileExistsError):
        profile_payload.restore(ref, dst)
    with pytest.raises(ValueError):
        profile_payload.restore(dict(ref, uncompressed_sha256="bad"), tmp_path / "bad")
    assert not (tmp_path / "bad").exists()
    Path(ref["path"]).write_text("tampered")
    with pytest.raises(ValueError):
        profile_payload.restore(ref)


def test_decision_is_used_for_collection(tmp_path):
    manifest = tmp_path / "run-manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "configuration": {
                    "performance_standard": {},
                }
            }
        )
    )
    p = {
        "manifest": receipt(manifest),
        "protocol": {"profiler": "msopprof", "warmup": 3},
        "samples_per_variant": 1,
    }
    assert profile_evidence.measurement_standard(p)["statistic"] == "median"

    def revise(**kw):
        (tmp_path / "workflow-state.json").write_text(
            json.dumps(
                {"operator": {"performance_overrides": kw}, "manifest": p["manifest"]}
            )
        )

    revise(statistic="mean")
    assert profile_evidence.measurement_standard(p)["statistic"] == "mean"
    revise(warmup=0)
    with pytest.raises(ValueError, match="warmup"):
        profile_evidence.measurement_standard(p)
    revise(samples_per_variant=5)
    with pytest.raises(ValueError, match="sample count"):
        profile_evidence.measurement_standard(p)


def test_baseline_drift_in_both_directions(tmp_path):
    from collect_profile import calibration

    ref, probe = tmp_path / "ref.csv", tmp_path / "probe.csv"
    ref.write_text("case_id,total_us\na,10\nb,10\nc,10\nd,3\n")
    probe.write_text("case_id,total_us\nc,10.5001\nb,10.5\na,9.499\n")
    result = calibration(ref, probe)
    assert (result["tested"], result["total"]) == (3, 4)
    assert [r["case_id"] for r in result["drift"]] == ["c", "b", "a"]
    assert [r["delta_percent"] for r in result["drift"]] == pytest.approx(
        [5.001, 5, -5.01]
    )
