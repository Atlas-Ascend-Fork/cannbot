#!/usr/bin/env python3
# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""本目录脚本的共享日志与 CLI 入口样板，避免逐文件重复（G.LOG.02 / 重复代码）。"""

import logging
import sys

LOGGER = logging.getLogger(__name__)
# 数据输出专用 logger：CLI 结果走 stdout、诊断走 stderr；本目录脚本共享样板（G.LOG.02）。
DATA_LOGGER = logging.getLogger(__name__ + ".data")
DATA_LOGGER.addHandler(logging.StreamHandler(sys.stdout))
DATA_LOGGER.handlers[0].setFormatter(logging.Formatter("%(message)s"))
DATA_LOGGER.propagate = False
DATA_LOGGER.setLevel(logging.INFO)


def setup_logging():
    """配置诊断日志（stderr，裸消息格式）。"""
    logging.basicConfig(level=logging.INFO, format="%(message)s")


def run_cli(parse_args, run):
    """标准 CLI 入口：配置日志 → 解析参数 → 执行；ValueError 统一按退出码 1 处理。"""
    setup_logging()
    args = parse_args()
    try:
        return run(args)
    except ValueError as exc:
        LOGGER.error("%s", exc)
        return 1
