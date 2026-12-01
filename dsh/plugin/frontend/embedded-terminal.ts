// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import type { Context } from '@deepseek-ai/cordis'
import type {} from '@deepseek-ai/dsh-client-ui-sidebar-right/client'
import type { WorkspaceModes } from './workspace-modes.ts'

/** Run in the remote Web profile. The native terminal inherits the remote session's cwd. */
export function mountWorkspaceTerminal(ctx: Context, modes: WorkspaceModes): () => void {
  const sidebar = ctx.sidebarRight, types = ctx.sidebarRightTabs
  if (!sidebar.mounted?.subscribe || !sidebar.openTabs?.subscribe || !types.subscribe ||
    typeof sidebar.openTabIn !== 'function' || typeof sidebar.tabsIn !== 'function') return () => {}
  let opened = '', frame = 0
  let retry: ReturnType<typeof setTimeout> | undefined
  const sync = () => {
    frame = 0
    const state = modes.getSnapshot(), session = sidebar.mounted.getSnapshot()
    if (!session || state.restoringSession || state.creating || state.navigationError || session !== state.activeSessionId) return
    const workspace = state.workspaces.find(item => item.workspaceId === state.selectedWorkspaceId)
    if (!workspace || !workspace.sessionIds.includes(session) || !types.get('terminal')) return
    if (opened === session) return
    const existing = sidebar.tabsIn(session).find(tab => tab.kind === 'terminal')
    if (existing) {
      if (!sidebar.isExpanded()) sidebar.toggleExpanded()
      sidebar.focus(existing.id)
    } else {
      // A fresh sidebar has no active tab. Its session store may be adopted one render later.
      sidebar.openTabIn(session, 'terminal')
      if (!sidebar.tabsIn(session).some(tab => tab.kind === 'terminal')) {
        clearTimeout(retry)
        retry = setTimeout(schedule, 150)
        return
      }
    }
    opened = session
  }
  const schedule = () => { if (!frame) frame = requestAnimationFrame(sync) }
  const stops = [modes.subscribe(schedule), sidebar.mounted.subscribe(schedule), sidebar.openTabs.subscribe(schedule), types.subscribe(schedule)]
  schedule()
  return () => { for (const stop of stops) stop(); cancelAnimationFrame(frame); clearTimeout(retry) }
}
