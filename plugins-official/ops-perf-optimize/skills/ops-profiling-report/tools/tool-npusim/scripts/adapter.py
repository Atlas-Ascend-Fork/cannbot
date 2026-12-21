# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Bind NPUSim only for simulation diagnostics."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from npusim_tools import model_soc
from npusim_report import (
    PROTOCOL,
    check_report_output as check_report_output,
    validate_report as validate_report,
)


ROOT = Path(__file__).resolve().parents[1]


def prepare(context=None):
    data = context or {}
    if (
        not isinstance(data, dict)
        or any(k in data for k in ("case_dir", "ktest"))
        or data.get("chip", 1) != 1
    ):
        raise ValueError("NPUSim accepts single-chip application diagnostics only")
    target = data.get("target_soc")
    return {
        "provider": "npusim",
        "execution_mode": "skill",
        "protocol": dict(PROTOCOL),
        "report_context": {
            "tool_skill": str(ROOT / "TOOL.md"),
            "tool_script": str(ROOT / "scripts/npusim_tools.py"),
            "target_soc": target,
            "sim_soc": model_soc(target) if target is not None else None,
        },
    }
