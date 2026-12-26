// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

// 运行记录状态 → 中文标签 / 标签底色（首页运行列表与 RunView 共用）

export const RUN_STATUS_META: Record<string, { label: string; color: string }> = {
  pending: { label: '待运行', color: '#999999' },
  running: { label: '运行中', color: '#f0a020' },
  paused: { label: '已暂停', color: '#0891b2' },
  completed: { label: '已完成', color: '#52c41a' },
  failed: { label: '失败', color: '#f5222d' },
  stopped: { label: '已停止', color: '#bfbfbf' },
}

export function runStatusLabel(status: string): string {
  return RUN_STATUS_META[status]?.label || status
}

export function runStatusColor(status: string): string {
  return RUN_STATUS_META[status]?.color || '#999999'
}
