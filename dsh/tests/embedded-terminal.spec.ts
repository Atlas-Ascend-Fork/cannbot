// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import { afterEach, expect, it, vi } from 'vitest'
import type { Context } from '@deepseek-ai/cordis'
import type { WorkspaceModes } from '../plugin/frontend/workspace-modes.ts'
import { mountWorkspaceTerminal } from '../plugin/frontend/embedded-terminal.ts'

afterEach(() => vi.unstubAllGlobals())
it('opens a native shell only for the mounted workspace session and reuses its existing terminal', () => {
  let tick: (() => void) | undefined
  vi.stubGlobal('requestAnimationFrame', (callback: () => void) => { tick = callback; return 1 })
  vi.stubGlobal('cancelAnimationFrame', () => { tick = undefined })
  const listeners = new Set<() => void>()
  const subscribe = (listener: () => void) => { listeners.add(listener); return () => listeners.delete(listener) }
  const converge = () => { for (const notify of listeners) notify(); tick?.() }
  const state = { selectedWorkspaceId: 'A', activeSessionId: 'a', restoringSession: true, workspaces: [
    { workspaceId: 'A', sessionIds: ['a'] }, { workspaceId: 'B', sessionIds: ['b'] },
  ] }
  let mounted = 'b'
  const tabs = new Map([['b', [{ kind: 'terminal', id: 'existing-b' }]]])
  const sidebar = { mounted: { getSnapshot: () => mounted, subscribe }, openTabs: { subscribe },
    tabsIn: (id: string) => tabs.get(id) ?? [], openTabIn: vi.fn((id: string, kind: string) => { tabs.set(id, [{ kind, id: 'new' }]) }), focus: vi.fn(), toggleExpanded: vi.fn(), isExpanded: () => false }
  const ctx = { sidebarRight: sidebar, sidebarRightTabs: { get: () => true, subscribe } }
  const dispose = mountWorkspaceTerminal(ctx as unknown as Context, { getSnapshot: () => state, subscribe } as unknown as WorkspaceModes)
  converge()
  state.restoringSession = false
  converge()
  expect(sidebar.openTabIn).not.toHaveBeenCalled()
  mounted = 'a'
  converge()
  converge()
  expect(sidebar.openTabIn).toHaveBeenCalledExactlyOnceWith('a', 'terminal')
  state.selectedWorkspaceId = 'B'
  converge()
  expect(sidebar.focus).not.toHaveBeenCalled()
  state.activeSessionId = mounted = 'b'
  converge()
  expect(sidebar.focus).toHaveBeenCalledExactlyOnceWith('existing-b')
  expect(sidebar.toggleExpanded).toHaveBeenCalledOnce()
  dispose()
  expect(listeners.size).toBe(0)
})
