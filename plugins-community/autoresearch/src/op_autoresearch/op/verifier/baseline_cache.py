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

"""Reload complete per-case baseline profiles from the data cache."""

import logging
import math
from typing import Any, Dict, Optional

from op_autoresearch.op.verifier.data_cache import (
    delete_baseline_result_from_cache,
    extract_baseline_time_us,
)
from op_autoresearch.op.verifier.profiler_utils import make_profile_section

logger = logging.getLogger(__name__)


def _valid_case_time(value: Any) -> bool:
    if not isinstance(value, (int, float)):
        return False
    if isinstance(value, bool):
        return False
    return math.isfinite(value) and value > 0


def _per_case_times(cache_entry: Dict[str, Any], average: float) -> list[float]:
    raw_per_case = cache_entry.get("per_case_us")
    if raw_per_case is None:
        # Legacy single-case cache entries remain valid. A multi-case
        # candidate is rejected by the aggregate's alignment check.
        return [average]
    if not isinstance(raw_per_case, list):
        return []
    if any(not _valid_case_time(value) for value in raw_per_case):
        return []
    return [float(value) for value in raw_per_case]


def load_baseline_profile_section(
    cache_cfg,
    *,
    op_name: str,
    cache_key: str,
    cache_file: str,
    cache_entry: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Build a complete baseline section or discard an invalid cache entry."""
    if not cache_entry:
        return None

    average = extract_baseline_time_us(cache_entry)
    if average is None:
        per_case_us = []
    else:
        per_case_us = _per_case_times(cache_entry, average)
    if not per_case_us:
        logger.warning(
            "[%s] Verifier Data Cache baseline 结果无效，删除旧缓存: "
            "cache_file=%s, cache_key=%s",
            op_name,
            cache_file,
            cache_key,
        )
        delete_baseline_result_from_cache(
            cache_cfg,
            op_name=op_name,
            cache_key=cache_key,
        )
        return None

    logger.info(
        "[%s] Verifier Data Cache 命中：baseline=%.2f us, cases=%d, "
        "cache_file=%s, cache_key=%s",
        op_name,
        average,
        len(per_case_us),
        cache_file,
        cache_key,
    )
    return make_profile_section(
        average,
        per_case_us=per_case_us,
        method=cache_entry.get("method") or "override",
    )
