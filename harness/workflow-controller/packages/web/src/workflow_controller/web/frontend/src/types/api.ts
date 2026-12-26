// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

export interface SessionInfo {
  id: string
  name: string
  role: string
  state: string
  loop_status: string
  stop_reason: string | null
  loop_hold: string | null
  current_iteration: number
  max_iterations: number
  progress: number
  elapsed_seconds: number
  created_at_iso: string
  error: string | null
  last_activity: Array<Record<string, unknown>>
  birth_handoff_doc: string | null
  result: string | null
  predecessor: { id: string; name: string } | null
  successors: Array<{ id: string; name: string }>
  native_session_id: string | null
  project_dir?: string
  run_id?: string | null
  plugin_metadata?: Record<string, unknown>
  reviewer_mode?: 'auto' | 'manual'
  waiting_for_auto_reply_fallback?: boolean
  /** 会话自身 reviewer 开关；null/undefined = 未配置（回落全局 config）。 */
  reviewer_enabled?: boolean | null
  /** 会话当前生效的 reviewer 任务目标（会话内可更新）；null = 旧快照缺字段。 */
  reviewer_task_goal?: string | null
  provider_index?: number | null
  reviewer_provider_index?: number | null
  context_threshold_pct?: number | null
  subagent_context_threshold_pct?: number | null
  context_window?: number | null
}

// 全局 web 配置(/api/v1/config,写 repo 根 workflow-controller.yaml)= web 基础设施 + project_dir 指针。
// 不含项目字段(那些来自项目目录下的 workflow-controller.yaml,控制台不读取)。
export interface ConfigInfo {
  brand_name: string
  project_dir: string
  skills_path: string
  agents_path: string
  hook_server: {
    enabled: boolean
    host: string
  }
  reviewer: {
    enabled: boolean
    model: string
    timeout_seconds: number
    mode: string
    thinking_mode: string
    thinking_budget_tokens: number
    max_tokens: number
  }
  sessions: Array<{ name: string; role: string }>
  recent_dirs: string[]
}

export interface ClaudeEvent {
  rowid: number
  session_id: string
  event_type: string
  iteration: number
  timestamp: string
  data: Record<string, unknown>
  // run 维度打戳（run 键事件有 run_id 无 session_id）
  run_id?: string | null
  context?: string | null
}

export interface PluginInfo {
  name: string
  version: string
  enabled: boolean
  path: string
  extra: Record<string, unknown> | null
  manifest: unknown[]
  run_panels?: RunPanelDeclaration[]
}

// run 详情驱动面板的贡献声明（/api/v1/plugins 对已装载插件下发）
export interface RunPanelDeclaration {
  format: string
  component: string
  schema_version: number
}
