// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import type { ClaudeEvent } from '../types/api'

/** Reviewer 输出被 max_tokens 截断时，前端弹出的提醒文案。 */
export const REVIEWER_TRUNCATED_WARNING =
  'Reviewer 返回内容超出输出上限被截断。请调大「最大输出 tokens」配置后重启会话以生效。'

/** 判定事件是否为 reviewer 因 max_tokens 截断而 fallback 的 AUQ 判定。 */
export function isReviewerTruncated(ev: ClaudeEvent): boolean {
  if (ev.event_type !== 'log_auto') return false
  const data = ev.data as Record<string, unknown> | null
  return data?.hook === 'pretool_hook_llm' && data?.truncated === true
}
