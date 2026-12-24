# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Diagnostic-only provider binding for the profiling contract."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from npu_compute_tools import (
    capture_sections,
    tool_dir,
    upstream_skill,
    check_report_output as check_report_output,
    validate_report as validate_report,
)


UPSTREAM_HINT = (
    "分析需要 npu-compute 时，可按需加载 cannbot-skills 的完整 tool-npu-compute Skill"
    "（upstream_skill），查询采集选项、指标定义、报告解包和高级诊断。"
    "本地 TOOL.md 介绍 prof 封装。"
)


def prepare(context=None):
    capture_sections(context or {})
    root = tool_dir()
    return {
        "provider": "npu-compute",
        "execution_mode": "skill",
        "protocol": {"profiler": "npu-compute", "purpose": "simt_diagnostics"},
        "report_context": {
            "tool_skill": str(root / "TOOL.md"),
            "tool_script": str(root / "scripts/npu_compute_tools.py"),
            "capture_script": str(root / "scripts/capture.py"),
            "upstream_skill": str(upstream_skill()),
            "upstream_hint": UPSTREAM_HINT,
        },
    }
