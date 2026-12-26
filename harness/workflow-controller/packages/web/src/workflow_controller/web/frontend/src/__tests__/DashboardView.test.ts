// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { nextTick, ref } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import type { RunRecord } from '../types/runs'
import { RUN_STATUS_META } from '../utils/runStatus'

const mockRuns = ref<RunRecord[]>([])
const mockRefreshRuns = vi.fn<(...args: unknown[]) => Promise<boolean>>()
const mockStopAll = vi.fn()
const mockAddDir = vi.fn()
const mockConfirmAction = vi.fn()
const mockConnected = ref(true)
const newRunOpenMock = vi.fn()
const mockToast = { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() }

vi.mock('../composables/useSSE', () => ({
  useSSE: () => ({ connected: mockConnected }),
}))
vi.mock('../composables/useProjectPaths', () => ({
  useProjectPaths: () => ({ projectDir: ref('/proj') }),
}))
vi.mock('../composables/useSessions', () => ({
  useSessions: () => ({ stopAll: mockStopAll }),
}))
vi.mock('../composables/useRecentDirs', () => ({
  useRecentDirs: () => ({ addDir: mockAddDir, removeDir: vi.fn() }),
}))
vi.mock('../composables/useToast', () => ({
  useToast: () => mockToast,
}))
vi.mock('../composables/useConfirm', () => ({
  useConfirm: () => ({ confirmAction: mockConfirmAction }),
}))
vi.mock('../composables/useRuns', () => ({
  useRuns: () => ({ runs: mockRuns, refreshRuns: mockRefreshRuns }),
}))

const OPEN_NEW_RUN_EVENT = 'workflow-controller:open-new-run'
const OPEN_ADD_PROJECT_EVENT = 'workflow-controller:open-add-project'
const STOP_ALL_EVENT = 'workflow-controller:stop-all'

function runRecord(overrides: Partial<RunRecord>): RunRecord {
  return {
    run_id: 'run-0',
    kind: 'workflow',
    format: 'graph',
    status: 'completed',
    program_ref: 'graph.yaml',
    params: {},
    label: null,
    work_dir: '/data/proj',
    max_parallel: null,
    pause_reason: null,
    created_at: '2026-01-01 10:00',
    finished_at: null,
    reopened_at: null,
    error: null,
    ...overrides,
  }
}

function findButton(wrapper: Awaited<ReturnType<typeof mountDashboard>>, text: string) {
  const button = wrapper.findAll('button').find((node) => node.text() === text)
  expect(button, `button "${text}" should be rendered`).toBeTruthy()
  return button!
}

// 本视图在 window 上注册全局事件监听；逐个卸载，避免断言失败时残留实例串扰后续用例
const mountedWrappers: Array<{ unmount: () => void }> = []

function unmountDashboard(wrapper: { unmount: () => void }) {
  const index = mountedWrappers.indexOf(wrapper)
  if (index >= 0) mountedWrappers.splice(index, 1)
  wrapper.unmount()
}

async function mountDashboard() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'dashboard', component: { template: '<div />' } },
      { path: '/run/:id', name: 'runView', component: { template: '<div />' } },
    ],
  })
  await router.push('/')
  const DashboardView = (await import('../views/DashboardView.vue')).default
  const wrapper = mount(DashboardView, {
    global: {
      plugins: [router],
      stubs: {
        NewRunModal: {
          name: 'NewRunModal',
          // 普通选项式组件的 setup 返回值即对外暴露的实例属性
          setup: () => ({ open: newRunOpenMock }),
          template: '<div class="new-run-modal-stub" />',
        },
        InlineDirectoryPicker: {
          name: 'InlineDirectoryPicker',
          emits: ['selected'],
          template: '<div class="inline-directory-picker-stub" />',
        },
        // 去掉传送门，弹窗内容随 show 就地渲染/卸载，便于断言
        NModal: { props: ['show'], template: '<div v-if="show"><slot /></div>' },
      },
    },
  })
  mountedWrappers.push(wrapper)
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  vi.clearAllMocks()
  mockRuns.value = []
  mockRefreshRuns.mockResolvedValue(true)
  mockStopAll.mockResolvedValue(undefined)
  mockConfirmAction.mockResolvedValue(false)
  mockConnected.value = true
})

afterEach(() => {
  vi.unstubAllGlobals()
  mountedWrappers.splice(0).forEach((wrapper) => wrapper.unmount())
})

describe('本地文件夹添加项目（onLocalFolderSelected）', () => {
  it('addDir 成功后写 project_dir、保存配置并关闭添加项目弹窗', async () => {
    const fetchCalls: Array<[string, RequestInit | undefined]> = []
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      fetchCalls.push([String(input), init])
      return { ok: true, json: async () => ({ sessions: [] }) } as Response
    }))
    mockAddDir.mockResolvedValue({ ok: true })

    const wrapper = await mountDashboard()
    window.dispatchEvent(new Event(OPEN_ADD_PROJECT_EVENT))
    await flushPromises()

    const picker = wrapper.findComponent({ name: 'InlineDirectoryPicker' })
    expect(picker.exists()).toBe(true)
    picker.vm.$emit('selected', '/data/newproj')
    await flushPromises()
    await nextTick()

    // 成功判定契约（addDir 成功必得 ok:true）：不得早退进失败分支
    expect(mockAddDir).toHaveBeenCalledWith('/data/newproj')
    expect(mockToast.error).not.toHaveBeenCalled()
    expect(mockToast.success).toHaveBeenCalledWith('项目已添加')
    const putCall = fetchCalls.find(([url, init]) => url === '/api/v1/config' && init?.method === 'PUT')
    expect(putCall).toBeTruthy()
    expect(JSON.parse(String(putCall![1]!.body)).project_dir).toBe('/data/newproj')
    expect(fetchCalls.some(([url, init]) => url === '/api/v1/config/save' && init?.method === 'POST')).toBe(true)
    // 弹窗关闭后目录选择器随之卸载
    expect(wrapper.find('.inline-directory-picker-stub').exists()).toBe(false)
    unmountDashboard(wrapper)
  })
})

describe('DashboardView 运行记录列表', () => {
  it('挂载时静默拉取运行记录，并逐条渲染为指向运行视图的链接', async () => {
    mockRuns.value = [
      runRecord({ run_id: 'run-1', label: '冒烟测试', status: 'running', work_dir: '/data/proj', created_at: '2026-01-03 09:00' }),
      runRecord({ run_id: 'run-2', label: null, status: 'completed', work_dir: '/data/other/', created_at: '2026-01-02 08:00' }),
      runRecord({ run_id: 'run-3', label: '失败任务', status: 'failed', work_dir: null, created_at: '2026-01-01 07:00' }),
    ]
    const wrapper = await mountDashboard()
    expect(mockRefreshRuns).toHaveBeenCalledTimes(1)
    expect(mockRefreshRuns).toHaveBeenCalledWith({ silent: true })

    const rows = wrapper.findAll('a.run-row')
    expect(rows).toHaveLength(3)
    expect(rows.map((row) => row.attributes('href'))).toEqual(['/run/run-1', '/run/run-2', '/run/run-3'])
    expect(rows.map((row) => row.attributes('title'))).toEqual(['run-1', 'run-2', 'run-3'])

    // 标题：label 优先，缺失时回落 run_id
    expect(rows.map((row) => row.get('.run-label').text())).toEqual(['冒烟测试', 'run-2', '失败任务'])
    // 元信息：work_dir 末段 · 创建时间
    expect(rows.map((row) => row.get('.run-meta').text())).toEqual([
      'proj · 2026-01-03 09:00',
      'other · 2026-01-02 08:00',
      // work_dir 为 null 时目录名为空，仅剩分隔符与时间
      '· 2026-01-01 07:00',
    ])
    // 状态标签为中文文案
    expect(rows.map((row) => row.get('.n-tag').text())).toEqual(['运行中', '已完成', '失败'])
    expect(RUN_STATUS_META.running.label).toBe('运行中')
    expect(wrapper.find('.n-empty').exists()).toBe(false)
    unmountDashboard(wrapper)
  })

  it('未知状态值原样显示', async () => {
    mockRuns.value = [runRecord({ run_id: 'run-1', status: 'queued' as RunRecord['status'] })]
    const wrapper = await mountDashboard()
    expect(wrapper.get('.n-tag').text()).toBe('queued')
    unmountDashboard(wrapper)
  })

  it('加载中且尚无记录时显示 spinner，完成后展示列表', async () => {
    let resolveRefresh: (ok: boolean) => void = () => {}
    mockRefreshRuns.mockImplementation(() => new Promise<boolean>((resolve) => { resolveRefresh = resolve }))
    const wrapper = await mountDashboard()

    expect(wrapper.find('.n-spin').exists()).toBe(true)
    expect(wrapper.find('.run-list').exists()).toBe(false)
    expect(findButton(wrapper, '刷新').classes()).toContain('n-button--loading')

    mockRuns.value = [runRecord({ run_id: 'run-1' })]
    resolveRefresh(true)
    await flushPromises()

    expect(wrapper.find('.n-spin').exists()).toBe(false)
    expect(wrapper.findAll('a.run-row')).toHaveLength(1)
    expect(findButton(wrapper, '刷新').classes()).not.toContain('n-button--loading')
    unmountDashboard(wrapper)
  })

  it('点击「刷新」重新拉取运行记录', async () => {
    mockRuns.value = [runRecord({ run_id: 'run-1' })]
    const wrapper = await mountDashboard()
    expect(mockRefreshRuns).toHaveBeenCalledTimes(1)

    mockRuns.value = [
      runRecord({ run_id: 'run-2', created_at: '2026-01-05 10:00' }),
      runRecord({ run_id: 'run-1' }),
    ]
    await findButton(wrapper, '刷新').trigger('click')
    await flushPromises()
    expect(mockRefreshRuns).toHaveBeenCalledTimes(2)
    expect(wrapper.findAll('a.run-row').map((row) => row.attributes('href'))).toEqual(['/run/run-2', '/run/run-1'])
    unmountDashboard(wrapper)
  })

  it('没有运行记录时显示空状态', async () => {
    const wrapper = await mountDashboard()
    expect(wrapper.find('.n-empty').text()).toContain('暂无运行记录')
    expect(wrapper.find('.run-list').exists()).toBe(false)
    expect(wrapper.find('.n-spin').exists()).toBe(false)
    unmountDashboard(wrapper)
  })
})

describe('DashboardView 运行记录错误态', () => {
  it('拉取失败时显示错误态与「重试」，重试成功后恢复列表', async () => {
    mockRefreshRuns.mockResolvedValueOnce(false)
    const wrapper = await mountDashboard()

    expect(wrapper.find('.n-empty').text()).toContain('无法加载运行记录')
    expect(wrapper.find('.run-list').exists()).toBe(false)

    mockRuns.value = [runRecord({ run_id: 'run-1' })]
    mockRefreshRuns.mockResolvedValueOnce(true)
    await findButton(wrapper, '重试').trigger('click')
    await flushPromises()

    expect(mockRefreshRuns).toHaveBeenCalledTimes(2)
    expect(mockRefreshRuns).toHaveBeenLastCalledWith({ silent: true })
    expect(wrapper.find('.n-empty').exists()).toBe(false)
    expect(wrapper.findAll('a.run-row')).toHaveLength(1)
    unmountDashboard(wrapper)
  })

  it('重试仍失败时保留错误态，可再次重试', async () => {
    mockRefreshRuns.mockResolvedValue(false)
    const wrapper = await mountDashboard()
    await findButton(wrapper, '重试').trigger('click')
    await flushPromises()
    expect(wrapper.find('.n-empty').text()).toContain('无法加载运行记录')
    expect(findButton(wrapper, '重试')).toBeTruthy()
    expect(mockRefreshRuns).toHaveBeenCalledTimes(2)
    unmountDashboard(wrapper)
  })

  it('已有记录时刷新失败保留列表并提示，不进入错误态', async () => {
    mockRuns.value = [runRecord({ run_id: 'run-1' })]
    mockRefreshRuns.mockResolvedValueOnce(true).mockResolvedValueOnce(false)
    const wrapper = await mountDashboard()

    await findButton(wrapper, '刷新').trigger('click')
    await flushPromises()

    expect(wrapper.findAll('a.run-row')).toHaveLength(1)
    expect(wrapper.find('.run-refresh-error').text()).toContain('刷新失败')
    expect(wrapper.find('.n-empty').exists()).toBe(false)
    unmountDashboard(wrapper)
  })
})

describe('DashboardView 承接侧边栏全局事件', () => {
  it('open-new-run 事件调用 NewRunModal.open()；卸载后不再响应', async () => {
    const wrapper = await mountDashboard()
    expect(wrapper.find('.new-run-modal-stub').exists()).toBe(true)

    window.dispatchEvent(new CustomEvent(OPEN_NEW_RUN_EVENT))
    await flushPromises()
    expect(newRunOpenMock).toHaveBeenCalledTimes(1)

    unmountDashboard(wrapper)
    window.dispatchEvent(new CustomEvent(OPEN_NEW_RUN_EVENT))
    await flushPromises()
    expect(newRunOpenMock).toHaveBeenCalledTimes(1)
  })

  it('stop-all 事件确认后调用 stopAll 并提示', async () => {
    mockConfirmAction.mockResolvedValue(true)
    const wrapper = await mountDashboard()

    window.dispatchEvent(new CustomEvent(STOP_ALL_EVENT))
    await flushPromises()

    expect(mockConfirmAction).toHaveBeenCalledTimes(1)
    expect(mockConfirmAction).toHaveBeenCalledWith('全部停止', '确定要停止所有项目的会话吗？')
    expect(mockStopAll).toHaveBeenCalledTimes(1)
    expect(mockToast.info).toHaveBeenCalledWith('正在停止所有会话...')
    unmountDashboard(wrapper)
  })

  it('stop-all 事件被取消时不调用 stopAll', async () => {
    mockConfirmAction.mockResolvedValue(false)
    const wrapper = await mountDashboard()

    window.dispatchEvent(new CustomEvent(STOP_ALL_EVENT))
    await flushPromises()

    expect(mockConfirmAction).toHaveBeenCalledTimes(1)
    expect(mockStopAll).not.toHaveBeenCalled()
    expect(mockToast.info).not.toHaveBeenCalled()
    unmountDashboard(wrapper)
  })

  it('stopAll 抛错时提示停止失败', async () => {
    mockConfirmAction.mockResolvedValue(true)
    mockStopAll.mockRejectedValue(new Error('boom'))
    const wrapper = await mountDashboard()

    window.dispatchEvent(new CustomEvent(STOP_ALL_EVENT))
    await flushPromises()

    expect(mockStopAll).toHaveBeenCalledTimes(1)
    expect(mockToast.error).toHaveBeenCalledWith('停止失败: boom')
    expect(mockToast.info).not.toHaveBeenCalled()
    unmountDashboard(wrapper)
  })
})

describe('DashboardView 连接状态', () => {
  it('断开时提示；重新连接后重新拉取运行记录', async () => {
    const wrapper = await mountDashboard()
    expect(mockRefreshRuns).toHaveBeenCalledTimes(1)
    expect(mockToast.warning).not.toHaveBeenCalled()

    mockConnected.value = false
    await flushPromises()
    expect(mockToast.warning).toHaveBeenCalledWith('连接断开 · 正在重连...')
    expect(mockRefreshRuns).toHaveBeenCalledTimes(1)

    mockConnected.value = true
    await flushPromises()
    expect(mockToast.success).toHaveBeenCalledWith('已重新连接')
    expect(mockRefreshRuns).toHaveBeenCalledTimes(2)
    unmountDashboard(wrapper)
  })
})
