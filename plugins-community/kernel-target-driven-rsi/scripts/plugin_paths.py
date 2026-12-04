# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Make the bundled Python packages importable from standalone plugin scripts."""

from pathlib import Path
import sys


def _configure_plugin_paths():
    root = Path(__file__).resolve().parents[1]
    paths = (str(root), str(root / "evo_optimization" / "src"))
    sys.path[:0] = [path for path in paths if path not in sys.path]
    return root


PLUGIN_ROOT = _configure_plugin_paths()
