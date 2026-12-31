# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Use the same configured profiling adapters as the installed plugin."""

import re
import sys
from pathlib import Path

import pytest

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "skills/ops-profiling-report/scripts")
)
sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "skills/ops-profiling-report/tests")
)
for path in sorted(
    (Path(__file__).resolve().parents[1] / "skills/ops-profiling-report/tools").glob(
        "*/tests"
    )
):
    sys.path.insert(0, str(path))


@pytest.fixture
def mock_device_lease(tmp_path, monkeypatch):
    """Keep synthetic devices' real flock operations private to this test."""
    import device_lease

    lock_dir = tmp_path / "device-locks"
    lock_dir.mkdir()

    def local_path(value):
        candidate_path = Path(value)
        if re.fullmatch(
            r"/tmp/ops-perf-device-[0-9]+\.lock", str(candidate_path)
        ):
            return lock_dir / candidate_path.name
        return candidate_path

    monkeypatch.setattr(device_lease, "Path", local_path)
    monkeypatch.setattr(device_lease, "observe", lambda device: {"device": device})
    return lock_dir
