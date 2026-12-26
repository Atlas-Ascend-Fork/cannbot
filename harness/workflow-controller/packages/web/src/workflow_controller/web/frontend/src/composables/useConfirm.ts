// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import { useDialog } from 'naive-ui'

// 确认对话框工具。在 setup 上下文中调用（如 view 的 script setup）。
// 非 setup 上下文可通过 window.$dialog 访问。

export function useConfirm() {
  const dialog = useDialog()

  return {
    confirmDelete: (label: string) =>
      new Promise<boolean>((resolve) => {
        dialog.warning({
          title: '确认删除',
          content: `确定要删除「${label}」吗？此操作不可恢复`,
          positiveText: '删除',
          negativeText: '取消',
          onPositiveClick: () => resolve(true),
          onNegativeClick: () => resolve(false),
        })
      }),

    confirmAction: (title: string, content: string) =>
      new Promise<boolean>((resolve) => {
        dialog.warning({
          title,
          content,
          positiveText: '确定',
          negativeText: '取消',
          onPositiveClick: () => resolve(true),
          onNegativeClick: () => resolve(false),
        })
      }),
  }
}
