# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""工作区作用域树：私有仓、基线导入与作用域工作区的文件态基座。"""

from workflow_controller.core.workspace.repository import (
    INNER_GIT_RESERVED_PATH,
    ROOT_INTEGRATION_REF,
    ROOT_SEED_REF,
    RootRefs,
    ScopeWorkspace,
    WorkspaceRepository,
    WorkspaceRepositoryError,
)

__all__ = [
    "INNER_GIT_RESERVED_PATH",
    "ROOT_INTEGRATION_REF",
    "ROOT_SEED_REF",
    "RootRefs",
    "ScopeWorkspace",
    "WorkspaceRepository",
    "WorkspaceRepositoryError",
]
