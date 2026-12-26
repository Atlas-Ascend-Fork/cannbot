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
// 「新建 graph 运行」弹窗。表单主体在 RunForm.vue，本组件只保留外壳
//（Graph YAML 路径 / 项目配置初始化 / 启动逻辑）。
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { NModal, NButton, NFlex, NSpin, NInput } from 'naive-ui'
import { useRuns } from '../composables/useRuns'
import { useToast } from '../composables/useToast'
import { useAuth } from '../composables/useAuth'
import { useProjectPaths } from '../composables/useProjectPaths'
import RunForm, { type RunFormState } from './RunForm.vue'
import { resolveReviewerThinking } from '../utils/reviewerConfig'

const router = useRouter()
const show = ref(false)
const starting = ref(false)

const { startRun } = useRuns()
const toast = useToast()
const { authReady } = useAuth()
const { projectDir } = useProjectPaths()

// graph 程序路径：默认取项目配置的 graph_yaml，可在弹窗里改
const graphYamlPath = ref('')

// graph 运行的成员会话默认值：项目配置未给出时生效
const DEFAULT_REVIEWER_ENABLED = false
const DEFAULT_EVALUATOR = 'always_complete'
const DEFAULT_MAX_ITERATIONS = 3

function initialForm(): RunFormState {
  return {
    runtime: undefined,
    cliWrapper: '',
    prompt: '',
    sessionModel: '',
    reviewerModel: '',
    reviewerEnabled: DEFAULT_REVIEWER_ENABLED,
    reviewerThinkingMode: 'disabled',
    reviewerThinkingBudget: 2048,
    reviewerMaxTokens: 2048,
    systemPrompt: '',
    evaluator: DEFAULT_EVALUATOR,
    maxIterations: DEFAULT_MAX_ITERATIONS,
    reviewerTaskGoal: '',
  }
}

// form 状态：父组件持有 reactive 对象，传给 RunForm 作 v-model。
const form = ref<RunFormState>(initialForm())

// projectConfig 加载状态（控制 RunForm 高级设置的「加载中…」占位）。
const projectConfigLoaded = ref(false)
// 配置是否成功解析（仅成功时为 true）。thinking 覆盖只在解析成功后才下发，
// 否则加载完成前/失败时会把内置默认值（false/2048）当作显式覆盖发送，绕过项目>全局解析。
const configResolved = ref(false)

// 递增序号防旧项目延迟响应覆盖当前项目：仅接受最新一次 load 的结果。
let configRequestSeq = 0

// RunForm 实例引用，用于调其暴露的提交前方法。
const runFormRef = ref<InstanceType<typeof RunForm> | null>(null)

async function loadProjectConfig() {
  const seq = ++configRequestSeq
  try {
    const dir = projectDir.value
    const url = dir ? `/api/v1/project-config?dir=${encodeURIComponent(dir)}` : '/api/v1/project-config'
    const [projectResponse, globalResponse] = await Promise.all([fetch(url), fetch('/api/v1/config')])
    const [cfg, globalConfig] = await Promise.all([projectResponse.json(), globalResponse.json()])
    if (seq !== configRequestSeq) return
    configResolved.value = true
    const thinking = resolveReviewerThinking(cfg?.reviewer, globalConfig?.reviewer)
    form.value.reviewerThinkingMode = thinking.mode
    form.value.reviewerThinkingBudget = thinking.budgetTokens
    form.value.reviewerMaxTokens = thinking.maxTokens
    form.value.runtime = cfg?.runtime || undefined
    form.value.cliWrapper = cfg?.cli_wrapper || ''
    form.value.systemPrompt = cfg?.system_prompt ?? ''
    form.value.evaluator = cfg?.loop?.evaluator ?? DEFAULT_EVALUATOR
    form.value.maxIterations = cfg?.loop?.max_iterations ?? DEFAULT_MAX_ITERATIONS
    form.value.reviewerTaskGoal = cfg?.reviewer?.task_goal ?? ''
    form.value.reviewerEnabled = cfg?.reviewer?.enabled ?? DEFAULT_REVIEWER_ENABLED
    graphYamlPath.value = cfg?.graph_yaml ?? ''
    // 仅在用户尚未编辑提示词时填充 starting_prompt，避免 fetch 期间覆盖用户输入。
    if (!form.value.prompt) form.value.prompt = cfg?.starting_prompt || ''
  } catch {
    // projectConfig 加载失败：留空（form 仍是有效初值，用户可手填）。
  } finally {
    if (seq === configRequestSeq) projectConfigLoaded.value = true
  }
}

function open() {
  show.value = true
  graphYamlPath.value = ''
  // 重置 form（避免上次输入残留）。
  form.value = initialForm()
  projectConfigLoaded.value = false
  configResolved.value = false
  void loadProjectConfig()
}

// graph 变量从提示词解析：每行 `key: value` / `key=value` 一组；
// 只有一行且未命中键值格式时整体当作 OP 变量的值
function parseGraphVars(prompt: string): Record<string, string> {
  const vars: Record<string, string> = {}
  const lines = prompt.split('\n').filter(l => l.trim())
  for (const line of lines) {
    const m = line.match(/^(\w+)\s*[:=]\s*(.+)/)
    if (m) vars[m[1]] = m[2].trim()
  }
  // 只有一行且没被解析 → 当作 OP 值
  if (!Object.keys(vars).length && lines.length === 1) {
    vars.OP = lines[0].trim()
  }
  return vars
}

// runtime 未选择时不覆盖项目默认；显式 runtime 下发空值表示关闭。
function effectiveCliWrapper(runtime: string | null | undefined, cliWrapper: string | null | undefined) {
  if (runtime == null) return undefined
  return ['claude_cli', 'opencode', 'codex_cli'].includes(runtime) ? cliWrapper || '' : ''
}

// 启动 graph run：经 Runs API 提交 graph-yaml@1 程序，params 携带变量与成员会话配置；
// 成功后跳转 Run 视图
async function startGraphRun(yamlPath: string): Promise<string | null> {
  const f = form.value
  const sessionModelName = runFormRef.value?.getSelectedModelName('session')
  const reviewerModelName = runFormRef.value?.getSelectedModelName('reviewer')
  const providerIndex = runFormRef.value?.getSelectedProviderIndex('session')
  const reviewerProviderIndex = runFormRef.value?.getSelectedProviderIndex('reviewer')

  const params: Record<string, unknown> = {
    variables: JSON.stringify(parseGraphVars(f.prompt || '')),
  }
  const subscription = runFormRef.value?.selectedSubscription
  if (subscription || f.runtime) params.runtime = subscription ? 'codex_cli' : f.runtime
  const cliWrapper = subscription ? '' : effectiveCliWrapper(f.runtime, f.cliWrapper)
  if (cliWrapper !== undefined) params.cli_wrapper = cliWrapper
  if (sessionModelName) params.model = sessionModelName
  if (providerIndex !== undefined && providerIndex !== null) params.provider_index = providerIndex
  if (f.reviewerEnabled && reviewerModelName) params.reviewer_model = reviewerModelName
  if (f.reviewerEnabled && reviewerProviderIndex !== undefined && reviewerProviderIndex !== null) {
    params.reviewer_provider_index = reviewerProviderIndex
  }
  params.reviewer_enabled = f.reviewerEnabled
  if (configResolved.value) {
    // graph 驱动接收布尔型 thinking 开关与预算（见 graph 插件 driver/activity.py）
    params.reviewer_thinking_enabled = f.reviewerThinkingMode === 'enabled'
    if (f.reviewerThinkingBudget != null) params.reviewer_thinking_budget_tokens = f.reviewerThinkingBudget
    if (f.reviewerMaxTokens != null) params.reviewer_max_tokens = f.reviewerMaxTokens
  }
  if (f.evaluator) params.evaluator = f.evaluator
  if (f.maxIterations) params.max_iterations = f.maxIterations
  if (f.systemPrompt) params.system_prompt = f.systemPrompt
  if (f.reviewerEnabled && f.reviewerTaskGoal) params.reviewer_task_goal = f.reviewerTaskGoal
  if (f.prompt) params.starting_prompt = f.prompt

  const label = yamlPath.split('/').pop()?.replace(/\.ya?ml$/i, '') || ''
  return startRun({
    format: 'graph-yaml@1',
    program_path: yamlPath,
    work_dir: projectDir.value,
    label,
    params,
  })
}

async function doStart() {
  const yamlPath = graphYamlPath.value.trim()
  if (!yamlPath) { toast.error('请填写 Graph YAML 路径'); return }
  starting.value = true
  try {
    const runId = await startGraphRun(yamlPath)
    if (!runId) return // 错误已由 useRuns 的统一请求出口提示
    toast.success('工作流已启动')
    show.value = false
    await router.push(`/run/${runId}`)
  } catch (e: any) {
    toast.error(`启动失败: ${e}`)
  } finally {
    starting.value = false
  }
}

defineExpose({ open })
</script>

<template>
  <n-modal v-model:show="show" preset="card" title="新建 graph 运行" style="width:700px" :segmented="true">
    <n-flex vertical :size="16">
      <n-flex vertical :size="4">
        <span class="field-label">Graph YAML</span>
        <n-input
          v-model:value="graphYamlPath"
          placeholder="默认取 workflow-controller.yaml 的 graph_yaml"
          :input-props="{ spellcheck: false }"
        />
      </n-flex>
      <run-form
        ref="runFormRef"
        v-model="form"
        :project-config-loaded="projectConfigLoaded"
      />
      <n-flex>
        <n-button :disabled="!projectDir || !authReady || starting" @click="doStart">
          <template #icon><n-spin v-if="starting" :size="12" /></template>
          启动运行
        </n-button>
        <n-button @click="show = false">取消</n-button>
      </n-flex>
    </n-flex>
  </n-modal>
</template>

<style scoped>
.field-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--workflow-controller-text, #cbd5e1);
}
</style>

<style>
/* Naive UI 把 select 菜单 teleport 到 body，选项态需跟随当前主题（scoped 样式无法命中）。 */
.n-base-select-menu .n-base-select-option,
.n-base-select-menu .n-base-select-option--selected,
.n-base-select-menu .n-base-select-option--pending {
  background: var(--workflow-controller-modal) !important;
  color: var(--workflow-controller-text) !important;
}
.n-base-select-menu .n-base-select-option--selected,
.n-base-select-menu .n-base-select-option--pending {
  background: color-mix(in srgb, var(--workflow-controller-primary) 22%, var(--workflow-controller-modal)) !important;
  color: var(--workflow-controller-text) !important;
}
.n-base-select-menu .n-base-select-option__check { color: var(--workflow-controller-primary) !important; }
</style>
