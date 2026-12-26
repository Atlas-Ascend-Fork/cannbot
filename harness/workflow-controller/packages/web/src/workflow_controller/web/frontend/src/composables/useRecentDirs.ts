// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import { computed } from 'vue'
import { useSSE } from './useSSE'

// 侧边栏「最近项目」列表 —— 后端单一来源、SSE config.recent_dirs 驱动。
// 后端合并 recent_dirs.json（用户手选，recency 优先）+ events.db sessions 的
// config.cwd（补充），去重后随 config_update SSE 推送。目录存在性在后端校验，
// 根治 SSH 端口转发同 origin 下本地路径串台；删除即真删，无需黑名单防闪回。

const { config } = useSSE()

const dirs = computed<string[]>(() => config.value?.recent_dirs ?? [])

async function addDir(path: string): Promise<{ ok: boolean; error?: string }> {
  if (!path) return { ok: false }
  try {
    const r = await fetch('/api/v1/recent-dirs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ dir: path }),
    })
    const d = await r.json()
    // 后端校验存在性：路径在本机不存在 → error（前端据此 toast）
    return { ok: !d.error, error: d.error }
  } catch {
    return { ok: false }
  }
}

async function removeDir(path: string): Promise<void> {
  if (!path) return
  try {
    await fetch('/api/v1/recent-dirs', {
      method: 'DELETE',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ dir: path }),
    })
  } catch {}
}

export function useRecentDirs() {
  return {
    dirs,
    addDir,
    removeDir,
  }
}
