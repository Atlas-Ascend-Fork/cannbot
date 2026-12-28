# ----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# ----------------------------------------------------------------------------------------------------------

"""公共 fixture：把 ``utils/*.py`` 加载成模块。

``utils/`` 不是包，测试只能先把该目录挂到 ``sys.path`` 再按顶层模块名导入；
模块内部的 ``from _common import ...`` 也依赖这一点。
"""

import importlib
import os
import sys

import pytest


def _load_utils_module(module_name):
    """导入 ``utils/<module_name>.py``，返回模块对象。"""
    utils_dir = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "utils"
    )
    if utils_dir not in sys.path:
        sys.path.insert(0, utils_dir)
    return importlib.import_module(module_name)


@pytest.fixture(scope="module")
def bvo():
    """``utils/batch_verify_ops.py``。"""
    return _load_utils_module("batch_verify_ops")


@pytest.fixture(scope="module")
def gbe():
    """``utils/gen_batch_excel.py``。"""
    return _load_utils_module("gen_batch_excel")


@pytest.fixture(scope="module")
def bt():
    """``utils/batch_test_triton_ops.py``。"""
    return _load_utils_module("batch_test_triton_ops")
