// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.


// watchdog 告警事件 → 告警记录。会话页头部徽标与告警面板共用同一份筛选口径。

import type { ClaudeEvent } from '../types/api'

export interface WatchdogAlert {
  alert_id: string
  rule: string
  severity: 'info' | 'warning' | 'error'
  session_id: string
  message: string
  agent_id?: string
  agent_type?: string
  started_at?: string
  elapsed_seconds?: number
  threshold_seconds?: number
  file_path?: string
  stall_count?: number
  keyword?: string
  timestamp: string
}

/** 从事件流里筛出 watchdog 告警（fault.* 事件，data 是 Alert.to_dict()），按时间升序。 */
export function collectWatchdogAlerts(events: ClaudeEvent[]): WatchdogAlert[] {
  return events
    .filter(e => e.event_type.startsWith('fault.'))
    .map(e => (e.data as any) as WatchdogAlert)
    .filter(a => a && a.alert_id && a.rule)
    .sort((a, b) => (a.timestamp || '').localeCompare(b.timestamp || ''))
}
