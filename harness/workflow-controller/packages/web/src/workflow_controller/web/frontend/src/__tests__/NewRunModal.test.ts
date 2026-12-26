// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import { afterEach, describe, expect, it, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { ref } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { NButton, NInput } from 'naive-ui'

const mockStartRun = vi.fn().mockResolvedValue('run-1')
const mockAuthState = ref<{ providers: any[] }>({ providers: [] })
const mockProjectDir = ref('/proj')
const mockToastSuccess = vi.fn()
const mockToastError = vi.fn()

vi.mock('../composables/useRuns', () => ({
  useRuns: () => ({ startRun: mockStartRun }),
}))
vi.mock('../composables/useProjectPaths', () => ({
  useProjectPaths: () => ({ projectDir: mockProjectDir }),
}))
vi.mock('../composables/useAuth', () => ({
  useAuth: () => ({ authReady: ref(true) }),
}))
vi.mock('../composables/useSSE', () => ({
  useSSE: () => ({ authState: mockAuthState }),
}))
vi.mock('../composables/useToast', () => ({
  useToast: () => ({ success: mockToastSuccess, error: mockToastError }),
}))

async function mountModal(config: any, globalConfig: any = {}) {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ({
    ok: true, json: async () => url === '/api/v1/config' ? globalConfig : config,
  })))
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/', component: { template: '<div />' } },
      { path: '/run/:id', component: { template: '<div />' } }],
  })
  await router.push('/')
  const NewRunModal = (await import('../components/NewRunModal.vue')).default
  const RunForm = (await import('../components/RunForm.vue')).default
  const wrapper = mount(NewRunModal, { global: { plugins: [router] } })
  ;(wrapper.vm as any).open()
  await flushPromises()
  return { wrapper, RunForm, router }
}

// Graph YAML 路径输入框（弹窗里唯一带 graph_yaml 占位符的输入框）
function findGraphPathInput(wrapper: ReturnType<typeof mount>) {
  return wrapper.findAllComponents(NInput).find(input =>
    String(input.props('placeholder')).includes('graph_yaml'))!
}

async function fillGraphPath(wrapper: ReturnType<typeof mount>, path: string) {
  findGraphPathInput(wrapper).vm.$emit('update:value', path)
  await flushPromises()
}

function findStartButton(wrapper: ReturnType<typeof mount>) {
  return wrapper.findAllComponents(NButton).find(button => button.text().includes('启动运行'))!
}

describe('NewRunModal project defaults', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.clearAllMocks()
    mockAuthState.value = { providers: [] }
    mockProjectDir.value = '/proj'
    mockStartRun.mockResolvedValue('run-1')
  })

  it('uses graph defaults when YAML omits all three fields', async () => {
    const { wrapper, RunForm } = await mountModal({ loop: {}, reviewer: {} })
    const form = wrapper.findComponent(RunForm).props('modelValue') as any
    expect(form.reviewerEnabled).toBe(false)
    expect(form.evaluator).toBe('always_complete')
    expect(form.maxIterations).toBe(3)
    wrapper.unmount()
  })

  it('keeps explicit YAML values ahead of graph defaults', async () => {
    const { wrapper, RunForm } = await mountModal({
      loop: { evaluator: 'feedback', max_iterations: 8 },
      reviewer: { enabled: true },
    })
    const form = wrapper.findComponent(RunForm).props('modelValue') as any
    expect(form.reviewerEnabled).toBe(true)
    expect(form.evaluator).toBe('feedback')
    expect(form.maxIterations).toBe(8)
    wrapper.unmount()
  })

  it('defaults the Graph YAML path to the project config graph_yaml', async () => {
    const { wrapper } = await mountModal({
      graph_yaml: '/proj/workflow.yaml', loop: {}, reviewer: {},
    })
    expect(findGraphPathInput(wrapper).props('value')).toBe('/proj/workflow.yaml')
    wrapper.unmount()
  })

  it('keeps the Graph YAML path empty when the project config has no graph_yaml', async () => {
    const { wrapper } = await mountModal({ loop: {}, reviewer: {} })
    expect(findGraphPathInput(wrapper).props('value')).toBe('')
    wrapper.unmount()
  })

  it('lets the Graph YAML path be edited in the modal', async () => {
    const { wrapper } = await mountModal({
      graph_yaml: '/proj/workflow.yaml', loop: {}, reviewer: {},
    })
    await fillGraphPath(wrapper, ' /proj/other/flow.yml ')
    await findStartButton(wrapper).trigger('click')
    await flushPromises()
    expect(mockStartRun).toHaveBeenCalledWith(expect.objectContaining({
      program_path: '/proj/other/flow.yml',
      label: 'flow',
    }))
    wrapper.unmount()
  })

  it('starts a subscription Worker without the project cpx wrapper', async () => {
    mockAuthState.value = {
      providers: [{
        index: 0,
        type: 'chatgpt_subscription',
        runtime: 'codex_cli',
        model: 'gpt-5.3-codex',
        status: 'active',
        is_active: true,
        worker_validation: { status: 'valid' },
      }],
    }
    const { wrapper } = await mountModal({
      runtime: 'codex_cli', cli_wrapper: 'cpx', reviewer: { enabled: false },
    })
    await fillGraphPath(wrapper, '/proj/workflow.yaml')
    expect(wrapper.text()).not.toContain('通过 cpx 捕获')
    await findStartButton(wrapper).trigger('click')
    await flushPromises()

    expect(mockStartRun).toHaveBeenCalledTimes(1)
    expect(mockStartRun.mock.calls[0][0].params).toEqual(expect.objectContaining({
      runtime: 'codex_cli',
      model: 'gpt-5.3-codex',
      provider_index: 0,
      cli_wrapper: '',
    }))
    wrapper.unmount()
  })

  it('loads thinking defaults and sends them with the graph run', async () => {
    const { wrapper, RunForm } = await mountModal(
      { loop: {}, reviewer: { thinking_mode: null, thinking_budget_tokens: 4096, max_tokens: 4096 } },
      { reviewer: { thinking_mode: 'enabled', thinking_budget_tokens: 8192, max_tokens: 8192 } },
    )
    const form = wrapper.findComponent(RunForm).props('modelValue') as any
    expect(form.reviewerThinkingMode).toBe('enabled')
    expect(form.reviewerThinkingBudget).toBe(4096)
    expect(form.reviewerMaxTokens).toBe(4096)
    await fillGraphPath(wrapper, '/proj/workflow.yaml')
    await findStartButton(wrapper).trigger('click')
    await flushPromises()
    const runParams = mockStartRun.mock.calls[0][0].params as Record<string, unknown>
    // graph 驱动接收布尔型 thinking 开关，而不是会话接口的 thinking_mode
    expect(runParams.reviewer_thinking_mode).toBeUndefined()
    expect(runParams).toEqual(expect.objectContaining({
      reviewer_thinking_enabled: true,
      reviewer_thinking_budget_tokens: 4096,
      reviewer_max_tokens: 4096,
    }))
    wrapper.unmount()
  })

  it('constrains asynchronously loaded thinking defaults to provider support', async () => {
    mockAuthState.value = {
      providers: [{
        index: 1,
        model: 'always-thinking',
        runtime: 'claude_sdk',
        status: 'active',
        is_active: true,
        reviewer_validation: {
          status: 'valid',
          thinking_mode: 'adaptive',
          thinking_modes: ['adaptive', 'omitted'],
        },
      }],
    }
    const { wrapper, RunForm } = await mountModal(
      {
        loop: {},
        reviewer: { enabled: true, thinking_mode: 'disabled', thinking_budget_tokens: 4096 },
      },
      { reviewer: { thinking_mode: 'enabled', thinking_budget_tokens: 8192 } },
    )
    const form = wrapper.findComponent(RunForm).props('modelValue') as any

    expect(form.reviewerModel).toBe('1')
    expect(form.reviewerThinkingMode).toBe('omitted')
    expect(form.reviewerThinkingBudget).toBe(4096)
    wrapper.unmount()
  })

  it.each(['claude_cli', 'codex_cli'])('sends %s cpx capture through the workflow run params', async (runtime) => {
    const { wrapper, RunForm } = await mountModal({
      runtime, cli_wrapper: 'cpx', loop: {}, reviewer: { enabled: false },
    })
    await fillGraphPath(wrapper, '/proj/workflow.yaml')
    const form = wrapper.findComponent(RunForm).props('modelValue') as any
    form.reviewerEnabled = true
    expect(form.cliWrapper).toBe('cpx')
    await flushPromises()
    await findStartButton(wrapper).trigger('click')
    await flushPromises()
    const runParams = mockStartRun.mock.calls[0][0].params as Record<string, unknown>
    expect(runParams.reviewer_thinking_mode).toBeUndefined()
    expect(mockStartRun).toHaveBeenCalledWith(expect.objectContaining({
      format: 'graph-yaml@1',
      program_path: '/proj/workflow.yaml',
      work_dir: '/proj',
      label: 'workflow',
      params: expect.objectContaining({
        reviewer_enabled: true,
        reviewer_thinking_enabled: false,
        reviewer_thinking_budget_tokens: 2048,
        reviewer_max_tokens: 2048,
        cli_wrapper: 'cpx',
        evaluator: 'always_complete',
        max_iterations: 3,
      }),
    }))
    wrapper.unmount()
  })

  it('omits the CLI wrapper when runtime is not selected', async () => {
    const { wrapper, RunForm } = await mountModal({
      cli_wrapper: 'cpx', loop: {}, reviewer: { enabled: false },
    })
    await fillGraphPath(wrapper, '/proj/workflow.yaml')
    const form = wrapper.findComponent(RunForm).props('modelValue') as any
    expect(form.runtime).toBeUndefined()
    await flushPromises()
    await findStartButton(wrapper).trigger('click')
    await flushPromises()
    expect(mockStartRun).toHaveBeenCalledWith(expect.objectContaining({
      params: expect.not.objectContaining({ cli_wrapper: expect.anything() }),
    }))
    wrapper.unmount()
  })

  it('derives the run label from the YAML file name', async () => {
    const { wrapper } = await mountModal({ loop: {}, reviewer: {} })
    await fillGraphPath(wrapper, '/proj/graphs/review-loop.YAML')
    await findStartButton(wrapper).trigger('click')
    await flushPromises()
    expect(mockStartRun).toHaveBeenCalledWith(expect.objectContaining({
      program_path: '/proj/graphs/review-loop.YAML',
      label: 'review-loop',
    }))
    wrapper.unmount()
  })

  it('parses graph variables from the prompt and forwards it as the starting prompt', async () => {
    const { wrapper, RunForm } = await mountModal({ loop: {}, reviewer: {} })
    await fillGraphPath(wrapper, '/proj/workflow.yaml')
    const form = wrapper.findComponent(RunForm).props('modelValue') as any
    form.prompt = 'OP: 修复登录超时\nmax_rounds = 3\n这不是键值对的一行'
    await flushPromises()
    await findStartButton(wrapper).trigger('click')
    await flushPromises()
    const runParams = mockStartRun.mock.calls[0][0].params as Record<string, unknown>
    expect(JSON.parse(runParams.variables as string)).toEqual({
      OP: '修复登录超时',
      max_rounds: '3',
    })
    expect(runParams.starting_prompt).toBe('OP: 修复登录超时\nmax_rounds = 3\n这不是键值对的一行')
    wrapper.unmount()
  })

  it('treats a single plain prompt line as the OP variable', async () => {
    const { wrapper, RunForm } = await mountModal({ loop: {}, reviewer: {} })
    await fillGraphPath(wrapper, '/proj/workflow.yaml')
    const form = wrapper.findComponent(RunForm).props('modelValue') as any
    form.prompt = '修复登录超时'
    await flushPromises()
    await findStartButton(wrapper).trigger('click')
    await flushPromises()
    const runParams = mockStartRun.mock.calls[0][0].params as Record<string, unknown>
    expect(JSON.parse(runParams.variables as string)).toEqual({ OP: '修复登录超时' })
    wrapper.unmount()
  })

  it('navigates to the Run view after the graph run starts', async () => {
    mockStartRun.mockResolvedValue('run-42')
    const { wrapper, router } = await mountModal({ graph_yaml: '/proj/workflow.yaml', loop: {}, reviewer: {} })
    await findStartButton(wrapper).trigger('click')
    await flushPromises()
    expect(mockToastSuccess).toHaveBeenCalledWith('工作流已启动')
    expect(router.currentRoute.value.path).toBe('/run/run-42')
    wrapper.unmount()
  })

  it('does not send thinking overrides when project config fails to load', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => { throw new Error('network') }))
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/', component: { template: '<div />' } }],
    })
    await router.push('/')
    const NewRunModal = (await import('../components/NewRunModal.vue')).default
    const RunForm = (await import('../components/RunForm.vue')).default
    const wrapper = mount(NewRunModal, { global: { plugins: [router] } })
    ;(wrapper.vm as any).open()
    await flushPromises()
    await fillGraphPath(wrapper, '/proj/workflow.yaml')
    expect(wrapper.findComponent(RunForm).props('projectConfigLoaded')).toBe(true)
    await findStartButton(wrapper).trigger('click')
    await flushPromises()
    const runParams = mockStartRun.mock.calls[0][0].params as Record<string, unknown>
    expect(runParams.reviewer_enabled).toBe(false)
    expect(runParams.reviewer_thinking_mode).toBeUndefined()
    expect(runParams.reviewer_thinking_enabled).toBeUndefined()
    expect(runParams.reviewer_thinking_budget_tokens).toBeUndefined()
    expect(runParams.reviewer_max_tokens).toBeUndefined()
    wrapper.unmount()
  })

  it('reports a failed start and keeps the modal open', async () => {
    mockStartRun.mockRejectedValue(new Error('boom'))
    const { wrapper, router } = await mountModal({ graph_yaml: '/proj/workflow.yaml', loop: {}, reviewer: {} })
    await findStartButton(wrapper).trigger('click')
    await flushPromises()
    expect(mockToastError).toHaveBeenCalledWith('启动失败: Error: boom')
    expect(mockToastSuccess).not.toHaveBeenCalled()
    expect(router.currentRoute.value.path).toBe('/')
    wrapper.unmount()
  })

  it('stays on the current page when the Runs API returns no run id', async () => {
    mockStartRun.mockResolvedValue(null)
    const { wrapper, router } = await mountModal({ graph_yaml: '/proj/workflow.yaml', loop: {}, reviewer: {} })
    await findStartButton(wrapper).trigger('click')
    await flushPromises()
    expect(mockToastSuccess).not.toHaveBeenCalled()
    expect(mockToastError).not.toHaveBeenCalled()
    expect(router.currentRoute.value.path).toBe('/')
    wrapper.unmount()
  })

  it('refuses to start without a Graph YAML path', async () => {
    const { wrapper } = await mountModal({ loop: {}, reviewer: {} })
    await findStartButton(wrapper).trigger('click')
    await flushPromises()
    expect(mockToastError).toHaveBeenCalledWith('请填写 Graph YAML 路径')
    expect(mockStartRun).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('refuses to start without a project directory', async () => {
    mockProjectDir.value = ''
    const { wrapper } = await mountModal({ graph_yaml: '/proj/workflow.yaml', loop: {}, reviewer: {} })
    const startButton = findStartButton(wrapper)
    // 无项目目录时启动按钮置灰，点击不触发启动
    expect(startButton.props('disabled')).toBe(true)
    await startButton.trigger('click')
    await flushPromises()
    expect(mockStartRun).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})
