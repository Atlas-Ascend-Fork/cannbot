// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import { ref } from 'vue'
import { useToast } from './useToast'

// 全局单例 —— Dashboard 与 Settings 共享同一份 auth 验证状态。
// 模块级 ref（函数外）保证所有组件实例看到同一状态。默认只读缓存，避免页面
// 启动时触发真实 driver 调用；force=true 仅用于用户显式要求重测。
const authReady = ref(false)
const authChecking = ref(true)

async function checkAuth(force: boolean = false) {
  authChecking.value = true
  try {
    const r = await fetch(force ? '/api/v1/auth/test' : '/api/v1/auth/status', {
      method: force ? 'POST' : 'GET',
    })
    const d = await r.json()
    const subscriptionReady = !force && d.providers?.some((provider: any) =>
      provider.type === 'chatgpt_subscription'
      && ['unused', 'active'].includes(provider.status)
      && provider.worker_validation?.status === 'valid',
    )
    const ready = force ? d.success : d.has_api_key || subscriptionReady
    authReady.value = ready
  } catch {
    authReady.value = false
  }
  authChecking.value = false
}

async function activateProvider(index: number) {
  const toast = useToast()
  try {
    const r = await fetch('/api/v1/auth/activate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ index }),
    })
    const d = await r.json()
    if (d.ok) {
      toast.success('Provider switched')
      await checkAuth(true)
    } else {
      toast.error(d.error || 'Failed to switch provider')
    }
  } catch (e: any) {
    toast.error(`Failed to switch: ${e}`)
  }
}

export function useAuth() {
  return { authReady, authChecking, checkAuth, activateProvider }
}
