// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import type { ClaudeEvent } from '../types/api'

export type WaitingInputKind = 'manual' | 'question' | 'unanswered_question'

// 最近一次等待输入事件之后没有人工回复（log_manual），即仍在等人。
export function waitingInputKind(events: ClaudeEvent[]): WaitingInputKind | null {
  let latestWait = ''
  let kind: WaitingInputKind | null = null
  for (const e of events) {
    const data = e.data as Record<string, unknown> | null
    const ts = e.timestamp || ''
    if (data?.hook === 'pretool_hook_deny_manual' && ts > latestWait) {
      latestWait = ts
      kind = 'question'
    }
    if (data?.decision === 'waiting_for_input' && ts > latestWait) {
      latestWait = ts
      if (data.reason === 'manual_mode') kind = 'manual'
      else if (data.reason === 'unanswered_question') kind = 'unanswered_question'
      else kind = 'question'
    }
  }
  if (kind === null) return null
  for (const e of events) {
    if (e.event_type === 'log_manual' && (e.timestamp || '') > latestWait) return null
  }
  return kind
}
