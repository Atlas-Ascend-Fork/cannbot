# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""人读 API 文档同步校验 —— manifest 更新后未重跑生成脚本即红。"""

from __future__ import annotations

from .manifest import API_CONTRACT_DOC_PATH, render_manifest_markdown


def test_api_contract_doc_matches_manifest() -> None:
    """docs/api-contract.md 的内容必须与清单渲染结果一致。"""
    assert API_CONTRACT_DOC_PATH.read_text(encoding="utf-8") == render_manifest_markdown()
