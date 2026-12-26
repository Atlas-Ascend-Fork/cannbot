<!--
  Copyright (c) 2026 Huawei Technologies Co., Ltd.
  This program is free software, you can redistribute it and/or modify it under the terms and conditions of
  CANN Open Software License Agreement Version 2.0 (the "License").
  Please refer to the License for details. You may not use this file except in compliance with the License.
  THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
  INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
  See LICENSE in the root of the software repository for the full text of the License.
-->

<script setup lang="ts">
import { useMessage, useDialog } from 'naive-ui'

// 桥接到全局 — 非 setup 上下文（如 useAuth.ts 的函数内部）也能通过 window.$message 发送通知
const message = useMessage()
const dialog = useDialog()
window.$message = message
window.$dialog = dialog
</script>

<template>
  <slot />
</template>
