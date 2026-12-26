// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import { describe, expect, it } from 'vitest'
import { resolveReviewerThinking } from '../utils/reviewerConfig'

describe('reviewer thinking defaults', () => {
  it('prefers explicit project settings', () => {
    expect(resolveReviewerThinking(
      { thinking_mode: 'disabled', thinking_budget_tokens: 4096, max_tokens: 3072 },
      { thinking_mode: 'enabled', thinking_budget_tokens: 8192, max_tokens: 8192 },
    )).toEqual({ mode: 'disabled', budgetTokens: 4096, maxTokens: 3072 })
  })

  it('falls back through global config to built-in defaults', () => {
    expect(resolveReviewerThinking(
      { thinking_mode: null, thinking_budget_tokens: null, max_tokens: null },
      { thinking_mode: 'adaptive', thinking_budget_tokens: 8192, max_tokens: 8192 },
    )).toEqual({ mode: 'adaptive', budgetTokens: 8192, maxTokens: 8192 })
    expect(resolveReviewerThinking()).toEqual({
      mode: 'disabled',
      budgetTokens: 2048,
      maxTokens: 2048,
    })
  })
})
