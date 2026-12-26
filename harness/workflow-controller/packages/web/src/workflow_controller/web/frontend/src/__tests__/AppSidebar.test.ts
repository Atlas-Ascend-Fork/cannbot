// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { ref } from 'vue'

const mockConfig = ref<any>(null)
const mockSessions = ref<any[]>([])
const mockProjectDir = ref('')
const mockAuthReady = ref(true)
const mockAuthChecking = ref(false)
const settingsOpenMock = vi.fn()
const toastWarningMock = vi.fn()
const removeDirMock = vi.fn()

const routerPushMock = vi.fn()
const mockRoute = ref<any>({ name: 'dashboard', params: {} })
vi.mock('vue-router', () => ({
  useRouter: () => ({ push: routerPushMock }),
  useRoute: () => mockRoute.value,
}))

vi.mock('../composables/useSettingsModal', () => ({
  useSettingsModal: () => ({ open: settingsOpenMock }),
}))
vi.mock('../composables/useRecentDirs', () => ({
  useRecentDirs: () => ({ removeDir: removeDirMock }),
}))
vi.mock('../composables/useProjectPaths', () => ({
  useProjectPaths: () => ({ projectDir: mockProjectDir }),
}))
vi.mock('../composables/useSSE', () => ({
  useSSE: () => ({ sessions: mockSessions, config: mockConfig }),
}))
vi.mock('../composables/useAuth', () => ({
  useAuth: () => ({ authReady: mockAuthReady, authChecking: mockAuthChecking }),
}))
vi.mock('../composables/useToast', () => ({
  useToast: () => ({ success: vi.fn(), error: vi.fn(), warning: toastWarningMock }),
}))

const NEW_RUN_EVENT = 'workflow-controller:open-new-run'
const ADD_PROJECT_EVENT = 'workflow-controller:open-add-project'
const STOP_ALL_EVENT = 'workflow-controller:stop-all'

async function mountSidebar() {
  const { default: AppSidebar } = await import('../components/layout/AppSidebar.vue')
  return mount(AppSidebar)
}

// 带插件元数据的 graph 成员会话：侧边栏运行入口的唯一来源
function graphSession(
  id: string,
  runId: string | null,
  projectDir: string | undefined,
  createdAt: string,
  state = 'idle',
  graphId?: string,
) {
  return {
    id,
    name: id,
    role: 'agent',
    state,
    loop_status: 'no',
    project_dir: projectDir,
    run_id: runId,
    created_at_iso: createdAt,
    plugin_metadata: { graph: graphId ? { graph_id: graphId } : {} },
  }
}

function plainSession(id: string, projectDir: string, state = 'idle', runId: string | null = null) {
  return {
    id,
    name: id,
    role: 'agent',
    state,
    loop_status: 'no',
    project_dir: projectDir,
    run_id: runId,
    created_at_iso: '2026-01-01T00:00:00',
    plugin_metadata: {},
  }
}

function listen(name: string) {
  const handler = vi.fn()
  window.addEventListener(name, handler)
  return {
    handler,
    dispose: () => window.removeEventListener(name, handler),
  }
}

function runTitles(wrapper: Awaited<ReturnType<typeof mountSidebar>>) {
  return wrapper.findAll('.project-run-row .run-name').map((node) => node.text())
}

function configPutCall() {
  const calls = vi.mocked(globalThis.fetch).mock.calls
  return calls.find(([url, init]) => url === '/api/v1/config' && init?.method === 'PUT')
}

beforeEach(() => {
  mockConfig.value = null
  mockSessions.value = []
  mockProjectDir.value = ''
  mockAuthReady.value = true
  mockAuthChecking.value = false
  mockRoute.value = { name: 'dashboard', params: {} }
  routerPushMock.mockReset()
  routerPushMock.mockResolvedValue(undefined)
  removeDirMock.mockReset()
  removeDirMock.mockResolvedValue(undefined)
  settingsOpenMock.mockReset()
  toastWarningMock.mockReset()
  globalThis.fetch = vi.fn().mockResolvedValue({ ok: true })
  // dispatchDashboardEvent 仅在 '/' 下同步派发；固定地址避免受运行环境影响
  window.history.replaceState(null, '', '/')
})

afterEach(() => {
  window.history.replaceState(null, '', '/')
})

describe('AppSidebar brand name', () => {
  it('renders the configured brand name from SSE config', async () => {
    mockConfig.value = { brand_name: 'Ascendbot', recent_dirs: [] }
    const wrapper = await mountSidebar()
    expect(wrapper.find('.sidebar-title').text()).toBe('Ascendbot')
    wrapper.unmount()
  })

  it('falls back to the default brand when config has no brand_name (old backend)', async () => {
    mockConfig.value = { recent_dirs: [] }
    const wrapper = await mountSidebar()
    expect(wrapper.find('.sidebar-title').text()).toBe('Workflow Controller')
    wrapper.unmount()
  })
})

describe('AppSidebar graph 运行入口', () => {
  it('同一 run 的 graph 成员会话聚合为一条入口，按项目归组，按最早创建时间倒序', async () => {
    mockConfig.value = { recent_dirs: ['/p1', '/p2'] }
    mockSessions.value = [
      // run-a：两个成员，最早创建时间为 01-01（晚于 run-b 的 01-05 的那个成员不参与排序）
      graphSession('a1', 'run-a', '/p1', '2026-01-09T00:00:00', 'idle', 'graph-a'),
      graphSession('a2', 'run-a', '/p1', '2026-01-01T00:00:00', 'running', 'graph-a'),
      // run-b：成员先于 run-a 的最早成员创建，排在前面；无 graph_id 时以 run_id 为标题
      graphSession('b1', 'run-b', '/p1', '2026-01-05T00:00:00'),
      // run-c：另一个项目；project_dir 的尾部斜杠会被归一化
      graphSession('c1', 'run-c', '/p2/', '2026-01-04T00:00:00', 'completed', 'graph-c'),
    ]
    const wrapper = await mountSidebar()

    // 未选中任何项目时全部收起：先展开两个项目
    const projectRows = wrapper.findAll('.project-row')
    expect(projectRows.map((row) => row.find('.project-name').text())).toEqual(['p1', 'p2'])
    expect(wrapper.find('.project-run-row').exists()).toBe(false)
    await projectRows[0]!.trigger('click')
    await projectRows[1]!.trigger('click')
    await flushPromises()

    const groups = wrapper.findAll('.project-group')
    expect(groups).toHaveLength(2)
    const [p1, p2] = groups

    // 一个 run 只占一行，即使它有两个成员会话
    expect(p1!.findAll('.project-run-row')).toHaveLength(2)
    expect(p2!.findAll('.project-run-row')).toHaveLength(1)
    expect(p1!.findAll('.run-name').map((node) => node.text())).toEqual(['run-b', 'graph-a'])
    expect(p2!.find('.run-name').text()).toBe('graph-c')

    // 行标题取 graph_id，缺失时回落 run_id
    expect(p1!.findAll('.project-run-row')[0]!.attributes('title')).toBe('run-b')
    expect(p1!.findAll('.project-run-row')[1]!.attributes('title')).toBe('graph-a')

    // 任一成员运行中即显示运行指示；否则显示普通圆点
    const [runB, runA] = p1!.findAll('.project-run-row')
    expect(runA!.find('.project-running-dot').exists()).toBe(true)
    expect(runA!.find('.history-dot').exists()).toBe(false)
    expect(runB!.find('.project-running-dot').exists()).toBe(false)
    expect(runB!.find('.history-dot').exists()).toBe(true)
    wrapper.unmount()
  })

  it('运行状态随成员会话变化：成员停止后运行指示消失', async () => {
    mockConfig.value = { recent_dirs: ['/p1'] }
    mockProjectDir.value = '/p1'
    mockSessions.value = [graphSession('a1', 'run-a', '/p1', '2026-01-01T00:00:00', 'running')]
    const wrapper = await mountSidebar()
    expect(wrapper.find('.project-running-dot').exists()).toBe(true)

    mockSessions.value = [graphSession('a1', 'run-a', '/p1', '2026-01-01T00:00:00', 'completed')]
    await flushPromises()
    expect(wrapper.find('.project-running-dot').exists()).toBe(false)
    expect(wrapper.find('.history-dot').exists()).toBe(true)
    wrapper.unmount()
  })

  it('不带 graph 元数据、无 run_id 或无 project_dir 的会话不生成入口', async () => {
    mockConfig.value = { recent_dirs: ['/p1'] }
    mockProjectDir.value = '/p1'
    mockSessions.value = [
      plainSession('s1', '/p1'),
      plainSession('s2', '/p1', 'idle', 'run-x'),
      { ...plainSession('s3', '/p1', 'idle', 'run-x'), plugin_metadata: undefined },
      { ...plainSession('s4', '/p1', 'idle', 'run-x'), plugin_metadata: { graph: null } },
      // 有 graph 元数据但没有 run_id
      graphSession('s5', null, '/p1', '2026-01-01T00:00:00'),
      // 有 graph 元数据和 run_id，但没有 project_dir
      graphSession('s6', 'run-y', undefined, '2026-01-01T00:00:00'),
    ]
    const wrapper = await mountSidebar()
    expect(wrapper.find('.project-runs').exists()).toBe(true)
    expect(wrapper.find('.project-run-row').exists()).toBe(false)
    wrapper.unmount()
  })

  it('SSE 推来新的 graph 会话后入口即时出现', async () => {
    mockConfig.value = { recent_dirs: ['/p1'] }
    mockProjectDir.value = '/p1'
    const wrapper = await mountSidebar()
    expect(runTitles(wrapper)).toEqual([])

    mockSessions.value = [...mockSessions.value, graphSession('n1', 'run-new', '/p1', '2026-01-02T00:00:00', 'running', 'graph-new')]
    await flushPromises()
    expect(runTitles(wrapper)).toEqual(['graph-new'])
    wrapper.unmount()
  })

  it('点击运行行跳转到 /run/<run_id>', async () => {
    mockConfig.value = { recent_dirs: ['/p1'] }
    mockProjectDir.value = '/p1'
    mockSessions.value = [graphSession('a1', 'run-a', '/p1', '2026-01-01T00:00:00', 'idle', 'graph-a')]
    const wrapper = await mountSidebar()
    await wrapper.get('.project-run-row').trigger('click')
    expect(routerPushMock).toHaveBeenCalledTimes(1)
    expect(routerPushMock).toHaveBeenCalledWith('/run/run-a')
    wrapper.unmount()
  })

  it('Enter / Space 激活运行行跳转；Space 拦截页面滚动', async () => {
    mockConfig.value = { recent_dirs: ['/p1'] }
    mockProjectDir.value = '/p1'
    mockSessions.value = [graphSession('a1', 'run-a', '/p1', '2026-01-01T00:00:00')]
    const wrapper = await mountSidebar()
    const row = wrapper.get('.project-run-row')
    expect(row.attributes('tabindex')).toBe('0')
    expect(row.attributes('role')).toBe('button')

    await row.trigger('keydown.enter')
    expect(routerPushMock).toHaveBeenCalledWith('/run/run-a')

    routerPushMock.mockClear()
    let defaultPrevented: boolean | undefined
    row.element.addEventListener('keydown', (event) => { defaultPrevented = event.defaultPrevented })
    await row.trigger('keydown', { key: ' ' })
    expect(routerPushMock).toHaveBeenCalledWith('/run/run-a')
    expect(defaultPrevented).toBe(true)
    wrapper.unmount()
  })

  it('运行行内部元素的按键冒泡不触发行级跳转（target 检查）', async () => {
    mockConfig.value = { recent_dirs: ['/p1'] }
    mockProjectDir.value = '/p1'
    mockSessions.value = [graphSession('a1', 'run-a', '/p1', '2026-01-01T00:00:00')]
    const wrapper = await mountSidebar()
    const name = wrapper.get('.project-run-row .run-name')
    await name.trigger('keydown.enter')
    await flushPromises()
    expect(routerPushMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('当前打开的 run（route.name === runView）对应的行标记为 active', async () => {
    mockConfig.value = { recent_dirs: ['/p1'] }
    mockProjectDir.value = '/p1'
    mockSessions.value = [
      graphSession('a1', 'run-a', '/p1', '2026-01-01T00:00:00'),
      graphSession('b1', 'run-b', '/p1', '2026-01-02T00:00:00'),
    ]

    mockRoute.value = { name: 'runView', params: { id: 'run-b' } }
    const wrapper = await mountSidebar()
    const [runB, runA] = wrapper.findAll('.project-run-row')
    expect(runB!.classes()).toContain('active')
    expect(runA!.classes()).not.toContain('active')
    wrapper.unmount()

    // 非 runView 路由下没有 active 行
    mockRoute.value = { name: 'sessionDetail', params: { id: 'run-b' } }
    const other = await mountSidebar()
    expect(other.findAll('.project-run-row.active')).toHaveLength(0)
    other.unmount()
  })
})

describe('AppSidebar 项目行「＋」新建运行', () => {
  it('先持久化 project_dir（PUT /api/v1/config），成功后再派发 open-new-run', async () => {
    mockConfig.value = { recent_dirs: ['/proj'] }
    mockProjectDir.value = ''
    let resolveFetch!: (value: Response) => void
    globalThis.fetch = vi.fn(() => new Promise<Response>((resolve) => { resolveFetch = resolve }))
    const listener = listen(NEW_RUN_EVENT)
    const wrapper = await mountSidebar()
    try {
      const row = wrapper.get('.project-row')
      const button = row.get('.project-new-run')
      expect(button.attributes('aria-label')).toBe('新建 graph 运行')

      await button.trigger('click')
      await flushPromises()

      // PUT 已发出且携带目标项目；请求未返回前事件尚未派发
      expect(globalThis.fetch).toHaveBeenCalledTimes(1)
      expect(configPutCall()?.[1]?.body).toBe(JSON.stringify({ project_dir: '/proj' }))
      expect(mockProjectDir.value).toBe('/proj')
      expect(listener.handler).not.toHaveBeenCalled()

      resolveFetch(new Response(null, { status: 200 }))
      await flushPromises()

      expect(listener.handler).toHaveBeenCalledTimes(1)
      const event = listener.handler.mock.calls[0]![0] as Event
      expect(event).toBeInstanceOf(CustomEvent)
      expect(event.type).toBe(NEW_RUN_EVENT)

      // 该项目随即展开，运行入口容器可见
      expect(row.attributes('aria-expanded')).toBe('true')
      expect(wrapper.find(`#${row.attributes('aria-controls')}`).classes()).toContain('project-runs')
      // click.stop：不冒泡到项目行，因此不触发行级的切项目跳转
      expect(routerPushMock).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
      listener.dispose()
    }
  })

  it('PUT /api/v1/config 失败时仍打开新建运行弹窗', async () => {
    mockConfig.value = { recent_dirs: ['/proj'] }
    globalThis.fetch = vi.fn().mockRejectedValue(new Error('network down'))
    const listener = listen(NEW_RUN_EVENT)
    const wrapper = await mountSidebar()
    try {
      await wrapper.get('.project-new-run').trigger('click')
      await flushPromises()
      expect(listener.handler).toHaveBeenCalledTimes(1)
      expect(toastWarningMock).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
      listener.dispose()
    }
  })

  it('未配置模型供应商时提示并直达设置，不持久化、不打开新建运行', async () => {
    mockConfig.value = { recent_dirs: ['/proj'] }
    mockAuthReady.value = false
    mockAuthChecking.value = false
    const listener = listen(NEW_RUN_EVENT)
    const wrapper = await mountSidebar()
    try {
      const button = wrapper.get('.project-new-run')
      expect(button.attributes('disabled')).toBeUndefined()
      await button.trigger('click')
      await flushPromises()
      expect(toastWarningMock).toHaveBeenCalledWith('请先在设置中配置模型供应商')
      expect(settingsOpenMock).toHaveBeenCalledWith('模型供应商')
      expect(listener.handler).not.toHaveBeenCalled()
      // 引导短路：不持久化 project_dir
      expect(globalThis.fetch).not.toHaveBeenCalled()
      expect(mockProjectDir.value).toBe('')
    } finally {
      wrapper.unmount()
      listener.dispose()
    }
  })

  it('authChecking 期间（状态未知）放行打开新建运行', async () => {
    mockConfig.value = { recent_dirs: ['/proj'] }
    mockAuthReady.value = false
    mockAuthChecking.value = true
    const listener = listen(NEW_RUN_EVENT)
    const wrapper = await mountSidebar()
    try {
      await wrapper.get('.project-new-run').trigger('click')
      await flushPromises()
      expect(listener.handler).toHaveBeenCalledTimes(1)
      expect(settingsOpenMock).not.toHaveBeenCalled()
      expect(toastWarningMock).not.toHaveBeenCalled()
      expect(configPutCall()).toBeTruthy()
    } finally {
      wrapper.unmount()
      listener.dispose()
    }
  })

  it('非「/」路径下先跳回首页再派发事件', async () => {
    mockConfig.value = { recent_dirs: ['/proj'] }
    window.history.replaceState(null, '', '/run/run-a')
    const listener = listen(NEW_RUN_EVENT)
    const wrapper = await mountSidebar()
    try {
      await wrapper.get('.project-new-run').trigger('click')
      await flushPromises()
      expect(routerPushMock).toHaveBeenCalledWith('/')

      // 事件在跳转完成后于下一个宏任务派发
      await new Promise((resolve) => setTimeout(resolve, 10))
      expect(listener.handler).toHaveBeenCalledTimes(1)
    } finally {
      wrapper.unmount()
      listener.dispose()
    }
  })
})

describe('AppSidebar 添加项目 / 全部停止', () => {
  it('「添加项目」派发 workflow-controller:open-add-project', async () => {
    mockConfig.value = { recent_dirs: [] }
    mockAuthReady.value = false
    const listener = listen(ADD_PROJECT_EVENT)
    const wrapper = await mountSidebar()
    try {
      const button = wrapper.get('.section-header .browse-btn')
      expect(button.text()).toBe('添加项目')
      expect(button.attributes('disabled')).toBeUndefined()
      await button.trigger('click')
      expect(listener.handler).toHaveBeenCalledTimes(1)
      expect((listener.handler.mock.calls[0]![0] as Event).type).toBe(ADD_PROJECT_EVENT)
    } finally {
      wrapper.unmount()
      listener.dispose()
    }
  })

  it('没有运行中会话时不渲染「全部停止」', async () => {
    mockConfig.value = { recent_dirs: ['/p1'] }
    mockProjectDir.value = '/p1'
    mockSessions.value = [graphSession('a1', 'run-a', '/p1', '2026-01-01T00:00:00', 'idle')]
    const wrapper = await mountSidebar()
    expect(wrapper.find('.project-run-row').exists()).toBe(true)
    expect(wrapper.find('.sidebar-stop-action').exists()).toBe(false)
    wrapper.unmount()
  })

  it('有会话运行中时渲染「全部停止」，点击派发 workflow-controller:stop-all', async () => {
    mockConfig.value = { recent_dirs: [] }
    const listener = listen(STOP_ALL_EVENT)
    const wrapper = await mountSidebar()
    try {
      mockSessions.value = [plainSession('s1', '/p1', 'running')]
      await flushPromises()
      const button = wrapper.get('.sidebar-stop-action')
      expect(button.text()).toBe('全部停止')
      await button.trigger('click')
      expect(listener.handler).toHaveBeenCalledTimes(1)
      expect((listener.handler.mock.calls[0]![0] as Event).type).toBe(STOP_ALL_EVENT)
    } finally {
      wrapper.unmount()
      listener.dispose()
    }
  })
})

describe('AppSidebar 项目行键盘与 aria', () => {
  it('项目行自身的 Enter 激活切项目；内部「＋」「×」按钮的按键冒泡不触发行级动作', async () => {
    mockConfig.value = { recent_dirs: ['/proj'] }
    mockProjectDir.value = ''
    const wrapper = await mountSidebar()
    const row = wrapper.get('.project-row')
    expect(row.attributes('role')).toBe('button')
    expect(row.attributes('tabindex')).toBe('0')

    // target === currentTarget：选中项目并跳回首页
    await row.trigger('keydown.enter')
    await flushPromises()
    expect(routerPushMock).toHaveBeenCalledTimes(1)
    expect(routerPushMock).toHaveBeenCalledWith('/')
    expect(configPutCall()?.[1]?.body).toBe(JSON.stringify({ project_dir: '/proj' }))
    routerPushMock.mockClear()

    // target 是内部按钮：不触发行级切项目
    await row.get('.project-new-run').trigger('keydown.enter')
    await row.get('.project-new-run').trigger('keydown', { key: ' ' })
    await row.get('.dir-delete-btn').trigger('keydown.enter')
    await row.get('.dir-delete-btn').trigger('keydown', { key: ' ' })
    await flushPromises()
    expect(routerPushMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('aria-expanded 随展开状态切换，aria-controls 指向运行入口容器；Space 激活当前项目行即收起', async () => {
    mockConfig.value = { recent_dirs: ['/proj'] }
    mockProjectDir.value = '/proj'
    mockSessions.value = [graphSession('a1', 'run-a', '/proj', '2026-01-01T00:00:00')]
    const wrapper = await mountSidebar()
    const row = wrapper.get('.project-row')
    expect(row.classes()).toContain('active')
    expect(row.attributes('aria-expanded')).toBe('true')
    const listId = row.attributes('aria-controls')
    expect(listId).toBe('project-runs-0')
    expect(wrapper.get(`#${listId}`).classes()).toContain('project-runs')

    await row.trigger('keydown', { key: ' ' })
    expect(row.attributes('aria-expanded')).toBe('false')
    expect(wrapper.find(`#${listId}`).exists()).toBe(false)

    await row.trigger('keydown', { key: ' ' })
    expect(row.attributes('aria-expanded')).toBe('true')
    expect(wrapper.find(`#${listId}`).exists()).toBe(true)
    wrapper.unmount()
  })

  it('Space 激活非当前项目行：展开该项目、持久化并跳回首页', async () => {
    mockConfig.value = { recent_dirs: ['/a', '/b'] }
    mockProjectDir.value = '/a'
    const wrapper = await mountSidebar()
    const rows = wrapper.findAll('.project-row')
    const [rowA, rowB] = rows
    expect(rowA!.attributes('aria-expanded')).toBe('true')
    expect(rowB!.attributes('aria-expanded')).toBe('false')
    expect(rowB!.attributes('aria-controls')).toBe('project-runs-1')
    expect(wrapper.find('#project-runs-1').exists()).toBe(false)

    await rowB!.trigger('keydown', { key: ' ' })
    await flushPromises()
    expect(rowB!.attributes('aria-expanded')).toBe('true')
    expect(wrapper.find('#project-runs-1').exists()).toBe(true)
    expect(configPutCall()?.[1]?.body).toBe(JSON.stringify({ project_dir: '/b' }))
    expect(mockProjectDir.value).toBe('/b')
    expect(routerPushMock).toHaveBeenCalledWith('/')
    wrapper.unmount()
  })

  it('「×」移除项目只调用 removeDir，不触发项目行的选中动作', async () => {
    mockConfig.value = { recent_dirs: ['/proj'] }
    mockProjectDir.value = ''
    const wrapper = await mountSidebar()
    await wrapper.get('.dir-delete-btn').trigger('click')
    await flushPromises()
    expect(removeDirMock).toHaveBeenCalledTimes(1)
    expect(removeDirMock).toHaveBeenCalledWith('/proj')
    expect(routerPushMock).not.toHaveBeenCalled()
    expect(globalThis.fetch).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})
