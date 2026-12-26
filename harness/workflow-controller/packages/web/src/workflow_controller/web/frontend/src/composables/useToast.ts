// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import type { MessageApi, DialogApi } from 'naive-ui'

// Naive UI 全局桥接。
// NaiveBridge.vue 在 providers 内部设置 window.$message / window.$dialog;
// 非 setup 上下文（如 useAuth.ts 的函数内部）也能通过全局变量发送通知/弹框。

declare global {
  interface Window {
    $message?: MessageApi
    $dialog?: DialogApi
  }
}

export function useToast() {
  const msg = (): MessageApi | undefined => window.$message

  return {
    success: (s: string) => msg()?.success(s),
    error: (s: string) => msg()?.error(s),
    warning: (s: string) => msg()?.warning(s),
    info: (s: string) => msg()?.info(s),
  }
}
