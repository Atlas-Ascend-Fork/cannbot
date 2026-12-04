# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Shared host locks and result files for diagnostic captures."""

import hashlib
import json
from pathlib import Path


def passing_candidate(campaign, candidate_id, error):
    row = next(
        (
            item
            for item in campaign.candidates()
            if item["id"] == candidate_id and item["state"] == "succeeded"
        ),
        None,
    )
    if row is None or not row["report"]:
        raise ValueError(error)
    return row


def profiler_path(config):
    path = Path(
        f"/usr/local/Ascend/cann-{config.cann_version}/tools/profiler/bin/msprof"
    )
    if not path.is_file():
        raise FileNotFoundError(path)
    return path


def save_case_summary(case_id, output, summary):
    path = output / "summary.json"
    path.write_text(json.dumps(summary, indent=2))
    return {
        "case_id": case_id,
        "summary_path": str(path),
        "summary_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }
