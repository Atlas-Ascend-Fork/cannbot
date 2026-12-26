// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import { describe, expect, it } from 'vitest'
import { resolveRunPanel } from '../plugin-components'
import RunDagPanel from '../plugins/graph/ui/RunDagPanel.vue'

// 面板槽位协议：(format, 投影 schema_version) → 面板组件
describe('plugin-components', () => {
  const declarations = [
    { format: 'graph-yaml@1', component: 'graph.RunDagPanel', schema_version: 2 },
  ]

  it('format 命中声明且投影版本不超上限时解析出面板组件', () => {
    expect(resolveRunPanel(declarations, 'graph-yaml@1', 2)).toBe(RunDagPanel)
    expect(resolveRunPanel(declarations, 'graph-yaml@1', 1)).toBe(RunDagPanel)
  })

  it('format 未声明时不渲染（插件禁用即无声明）', () => {
    expect(resolveRunPanel(declarations, 'other@1', 2)).toBeNull()
    expect(resolveRunPanel([], 'graph-yaml@1', 2)).toBeNull()
  })

  it('投影版本超出声明上限或缺版本时不渲染（形状不兼容防呆）', () => {
    expect(resolveRunPanel(declarations, 'graph-yaml@1', 3)).toBeNull()
    expect(resolveRunPanel(declarations, 'graph-yaml@1', null)).toBeNull()
    expect(resolveRunPanel(declarations, '', 2)).toBeNull()
  })
})
