// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

// 会话控制接口（/api/v1/sessions 与 /api/v1/runs 下的成员操作）。
// 控制台里的会话都是 run 的成员：带 run_id 时走 run 级接口（run 平面是唯一写者），
// 否则回落到会话级接口。

// 受理型操作：非 2xx 抛出后端 detail，成功无返回
async function postAccepted(url: string, body?: Record<string, unknown>): Promise<void> {
  const res = await fetch(url, {
    method: 'POST',
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  })
  if (res.ok) return
  const data = await res.json().catch(() => ({}))
  throw new Error(data.detail || data.error || `HTTP ${res.status}`)
}

export function useSessions() {
  async function stop(id: string) {
    await postAccepted(`/api/v1/sessions/${encodeURIComponent(id)}/stop`)
  }

  async function stopAll() {
    await postAccepted('/api/v1/sessions/stop-all')
  }

  // 成员地址：run 成员走 run 级前缀，否则走会话级接口
  function memberUrl(runId: string | null | undefined, id: string, action: string): string {
    const session = encodeURIComponent(id)
    return runId
      ? `/api/v1/runs/${encodeURIComponent(runId)}/sessions/${session}/${action}`
      : `/api/v1/sessions/${session}/${action}`
  }

  async function pause(id: string, runId?: string | null) {
    await postAccepted(memberUrl(runId, id, 'pause'))
  }

  async function resume(id: string, runId?: string | null) {
    await postAccepted(memberUrl(runId, id, 'resume'))
  }

  // 定向注入：run 成员的字段名是 prompt，会话级接口是 text
  async function injectPrompt(id: string, text: string, runId?: string | null) {
    await postAccepted(memberUrl(runId, id, 'inject'), runId ? { prompt: text } : { text })
  }

  // 发送消息：返回后端是否已顺带恢复运行
  async function sendMessage(
    id: string, text: string, runId?: string | null, allowResume = true,
  ): Promise<boolean> {
    const res = await fetch(memberUrl(runId, id, 'send'), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(runId ? { prompt: text, allow_resume: allowResume } : { text }),
    })
    const data = await res.json().catch(() => ({}))
    if (!res.ok) throw new Error(data.detail || data.error || `HTTP ${res.status}`)
    return Boolean(data.resumed)
  }

  // 删除会话；失败时返回后端 detail
  async function removeSession(id: string): Promise<{ ok: boolean; error?: string }> {
    const res = await fetch(`/api/v1/sessions/${encodeURIComponent(id)}`, { method: 'DELETE' })
    if (res.ok) return { ok: true }
    const data = await res.json().catch(() => ({}))
    return { ok: false, error: data.detail || data.error || `HTTP ${res.status}` }
  }

  return { stop, stopAll, pause, resume, injectPrompt, sendMessage, removeSession }
}
