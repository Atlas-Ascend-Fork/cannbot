# Copyright 2026 Huawei Technologies Co., Ltd
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Regressions for per-case baseline cache reload and speedup aggregation."""

from types import SimpleNamespace

import pytest
from op_autoresearch.core.worker.local_worker import (
    ProfileSections,
    _profile_measurements,
)
from op_autoresearch.op.verifier.aggregate import geomean_ratio
from op_autoresearch.op.verifier.baseline_cache import (
    load_baseline_profile_section,
)
from op_autoresearch.op.verifier.profiler_utils import make_profile_section


def _cache_kwargs(entry):
    return {
        "cache_cfg": SimpleNamespace(),
        "op_name": "demo",
        "cache_key": "baseline-key",
        "cache_file": "/tmp/baseline-key.json",
        "cache_entry": entry,
    }


def test_cache_hit_preserves_per_case_baseline_and_method():
    section = load_baseline_profile_section(
        **_cache_kwargs(
            {
                "avg_time_us": 150,
                "per_case_us": [100, 200],
                "method": "kernelbench_base_profiler_npu",
            }
        )
    )

    assert section["per_case_us"] == [100.0, 200.0]
    assert section["avg_us"] == 150.0
    assert section["method"] == "kernelbench_base_profiler_npu"

    measurements = _profile_measurements(
        ProfileSections(
            section,
            make_profile_section(55, per_case_us=[10, 100], method="profile"),
        )
    )
    assert measurements.base_per_shape == [100.0, 200.0]
    assert measurements.generation_per_shape == [10.0, 100.0]
    assert measurements.speedup == pytest.approx((10 * 2) ** 0.5)


def test_legacy_average_only_cache_remains_single_case():
    section = load_baseline_profile_section(
        **_cache_kwargs({"avg_time_us": 150, "method": "legacy"})
    )

    assert section["per_case_us"] == [150.0]
    assert section["method"] == "legacy"


def test_invalid_per_case_cache_is_rejected_and_deleted(monkeypatch):
    deleted = []

    def record_delete(*args, **kwargs):
        deleted.append("baseline-key")

    monkeypatch.setattr(
        "op_autoresearch.op.verifier.baseline_cache.delete_baseline_result_from_cache",
        record_delete,
    )

    section = load_baseline_profile_section(
        **_cache_kwargs({"avg_time_us": 150, "per_case_us": [100, 0]})
    )

    assert section is None
    assert deleted == ["baseline-key"]


def test_case_count_mismatch_is_rejected_instead_of_truncated():
    with pytest.raises(ValueError, match="case count mismatch"):
        geomean_ratio([150], [10, 100])
