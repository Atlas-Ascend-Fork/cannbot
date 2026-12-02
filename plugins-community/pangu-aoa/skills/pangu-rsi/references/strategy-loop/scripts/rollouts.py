# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Identify student attempts within one frozen version of a strategy round."""

import re


def attempt_ids(ledger, primary):
    if primary is None:
        return []
    return (
        [primary, f"{primary}.b"]
        if ledger.get("student_parallelism") == 2
        else [primary]
    )


def current_attempt_ids(ledger):
    rows = ledger["applications"]
    if not rows or rows[-1]["outcome"] != "pending":
        return []
    row = rows[-1]
    version = len(row.get("revisions", [])) + 1
    primary = row["id"] if version == 1 else f"{row['id']}.r{version}"
    return attempt_ids(ledger, primary)


def attempt_lock_path(root, attempt):
    if not isinstance(attempt, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.-]*", attempt
    ):
        raise ValueError("invalid student attempt ID")
    return root / f".rollout-{attempt}.lock"


def held(ledger, attempt):
    return attempt in ledger.get("teacher_holds", {})


def version_assessments(version):
    if "assessment" in version:
        return [version["assessment"]]
    return list(version.get("assessments", {}).values())


def attempt_assessment(row, attempt):
    return next(
        (item for item in version_assessments(row) if item["attempt"] == attempt), None
    )
