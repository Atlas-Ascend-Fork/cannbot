# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Project-local, bounded hints. Never consume history as performance evidence."""

import argparse
import fcntl
import hashlib
import json
import math
import os
import re
import time
from pathlib import Path

from report_common import emit_json


def cache():
    # An installed plugin lives in .cannbot. A source checkout is read-only by default.
    root = os.getenv("CANNBOT_PROJECT_ROOT")
    if root:
        return Path(root).resolve() / ".cannbot" / "profiling-history.jsonl"
    for parent in [Path.cwd(), *Path.cwd().parents]:
        if (parent / ".cannbot").is_dir():
            return parent / ".cannbot" / "profiling-history.jsonl"
    return None


def capability_fingerprint(info):
    fields = (
        info.get("tool", {}).get("sha256"),
        sorted(info.get("flags", [])),
        info.get("python_cannsim_version"),
    )
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()[:16]


def _matching_rows(stream, match):
    rows = []
    for line in stream:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and all(
            row.get(k) == v for k, v in match.items() if v
        ):
            rows.append(row)
    return rows


def recent(**match):
    path = cache()
    if not path:
        return []
    try:
        with path.open() as stream:
            fcntl.flock(stream, fcntl.LOCK_SH)
            rows = _matching_rows(stream, match)
    except (OSError, UnicodeError):
        return []
    return rows[-256:]


def remember(
    tool,
    operation,
    seconds,
    status,
    *,
    soc=None,
    fingerprint=None,
    model=None,
    cores=None,
    features=None,
    workload=None,
    size=None,
    failure=None,
):
    path = cache()
    if not path or seconds is None or not math.isfinite(seconds):
        return
    # Store no argv, logs, inputs, case IDs or source paths.
    fields = dict(
        tool=tool,
        operation=operation,
        status=status,
        soc=soc,
        fingerprint=fingerprint,
        model=model,
        cores=cores,
        features=features,
        workload=workload,
        size=size,
        failure=failure,
    )
    row = {
        k: v
        for k, v in fields.items()
        if isinstance(v, str) and re.fullmatch(r"[a-zA-Z0-9_.,+-]{0,128}", v)
    }
    row.update(seconds=round(seconds, 3), at=int(time.time()))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a+") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            if stream.tell() > 262144:
                stream.seek(0)
                tail = stream.readlines()[-256:]
                stream.seek(0)
                stream.truncate()
                stream.writelines(tail)
            stream.write(json.dumps(row) + "\n")
            stream.flush()
    except (OSError, UnicodeError):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in (
        "tool",
        "operation",
        "soc",
        "workload",
        "size",
        "failure",
        "cores",
        "features",
        "fingerprint",
    ):
        parser.add_argument("--" + field)
    parser.add_argument("--status")
    parser.add_argument("--seconds", type=float)
    options = vars(parser.parse_args())
    if options["seconds"] is not None:
        if not all(options[k] for k in ("tool", "operation", "status")):
            parser.error("recording requires --tool, --operation and --status")
        remember(**options)
    else:
        emit_json(recent(**options)[-12:], indent=2)


if __name__ == "__main__":
    main()
