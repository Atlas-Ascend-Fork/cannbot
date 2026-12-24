# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Launch identity fields shared by PMU and PC sample views."""

import re

_LAUNCH_FIELDS = (
    "op_name",
    "launch_id",
    "launch_index",
    "device_id",
    "pid",
    "task_id",
    "stream_id",
    "module",
    "module_name",
    "kernel_name",
)
_LAUNCH_KEYS = {name.replace("_", ""): name for name in _LAUNCH_FIELDS}


def launch_key(name):
    """Map SQL, CSV and JSON spellings of an identity field to one key."""
    return _LAUNCH_KEYS.get(re.sub(r"[ _-]", "", name).lower())
