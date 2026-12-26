// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import { computed } from 'vue'
import { useSSE } from './useSSE'

// 当前项目目录指针 —— 后端单一来源、SSE config.project_dir 驱动。
// 后端 /api/v1/config 已是权威（PUT → config_update SSE 回推），刷新即由首帧覆盖。
const { config } = useSSE()

const projectDir = computed<string>({
  get: () => config.value?.project_dir ?? '',
  // 本地 setter 仅作乐观更新后备：实际权威是 PUT /api/v1/config → SSE 回推。
  // 调用方改项目时应直接 PUT /api/v1/config（SSE 首帧到达即覆盖）。
  set: (val: string) => {
    if (config.value) config.value.project_dir = val
  },
})

export function useProjectPaths() {
  return { projectDir }
}
