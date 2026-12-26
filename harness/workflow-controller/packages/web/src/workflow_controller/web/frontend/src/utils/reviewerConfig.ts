// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

export interface ReviewerThinkingConfig {
  thinking_mode?: string | null
  thinking_budget_tokens?: number | null
  max_tokens?: number | null
}

export function resolveReviewerThinking(
  project?: ReviewerThinkingConfig | null,
  global?: ReviewerThinkingConfig | null,
) {
  return {
    mode: project?.thinking_mode ?? global?.thinking_mode ?? 'disabled',
    budgetTokens: project?.thinking_budget_tokens ?? global?.thinking_budget_tokens ?? 2048,
    maxTokens: project?.max_tokens ?? global?.max_tokens ?? 2048,
  }
}
