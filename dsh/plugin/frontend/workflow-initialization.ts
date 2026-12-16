// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import type { Context } from '@deepseek-ai/cordis'
import type { InitializationOperation, InitializationRequest, InitializationSnapshot } from '../contracts/initialization-contract.ts'
import { createRequestId } from './request-id.ts'
import { CANNBOT_WORKSPACES_PATH } from '../contracts/workspace-mode-types.ts'

export const INITIALIZATION_PANEL = 'cannbot-workflow-terminal'

export async function terminalRequest(endpoint: string, body: InitializationRequest): Promise<InitializationSnapshot> {
  const response = await fetch(new URL(endpoint, document.baseURI), { method: 'POST', credentials: 'same-origin',
    cache: 'no-store', signal: AbortSignal.timeout(15000), headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) })
  const value = await response.json()
  if (!response.ok) throw new Error(value.message || '无法读取初始化任务，请检查连接后重试。')
  return value
}

export interface TerminalTask {
  operation: InitializationOperation
  endpoint: string
  started: Promise<InitializationSnapshot>
  finish(result: unknown): void
  fail(error: Error): void
}

export function createWorkflowInitialization(layout: Context['layout']) {
  let active: TerminalTask | undefined
  const listeners = new Set<() => void>()
  const notify = () => { for (const listener of listeners) listener() }
  let leave: (() => void) | undefined
  return {
    getSnapshot: () => active,
    subscribe(listener: () => void) { listeners.add(listener); return () => { listeners.delete(listener) } },
    run(operation: InitializationOperation, endpoint = CANNBOT_WORKSPACES_PATH): Promise<unknown> {
      if (active) return Promise.reject(new Error('请先完成当前工作流初始化。'))
      const previous = layout.panelInfo.getSnapshot().activePanelId
      const panelId = INITIALIZATION_PANEL as NonNullable<typeof previous>
      return new Promise((resolve, reject) => {
        const body = { action: 'start-initialization', requestId: createRequestId(), operation } as const
        // Navigation can fail before the host has accepted any operation.
        layout.selectPanel(panelId)
        const started = terminalRequest(endpoint, body).catch(() => terminalRequest(endpoint, body))
        const release = () => {
          if (active !== task) return false
          unsubscribe(); leave = undefined; active = undefined; notify()
          if (layout.panelInfo.getSnapshot().activePanelId === panelId) layout.selectPanel(previous)
          return true
        }
        const task: TerminalTask = { operation, endpoint, started,
          finish: result => { if (release()) resolve(result) },
          fail: error => { if (release()) reject(error) },
        }
        leave = () => {
          void started.then(async job => { if (job.phase === 'running') await terminalRequest(endpoint, { action: 'cancel-initialization', jobId: job.jobId, offset: 0 }) }).catch(() => {})
          task.fail(new DOMException('初始化已取消。', 'AbortError'))
        }
        const unsubscribe = layout.panelInfo.subscribe(() => { if (layout.panelInfo.getSnapshot().activePanelId !== panelId) leave?.() })
        active = task; notify()
        void started.catch(error => task.fail(error))
      })
    },
    dispose() { leave?.(); listeners.clear() },
  }
}
export type WorkflowInitialization = ReturnType<typeof createWorkflowInitialization>
