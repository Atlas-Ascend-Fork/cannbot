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
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useSettingsModal } from '../../composables/useSettingsModal'
import { useRecentDirs } from '../../composables/useRecentDirs'
import { useProjectPaths } from '../../composables/useProjectPaths'
import { useSSE } from '../../composables/useSSE'
import { useToast } from '../../composables/useToast'
import { useAuth } from '../../composables/useAuth'
import { DEFAULT_BRAND_NAME } from '../../utils/brand'
import type { SessionInfo } from '../../types/api'

const router = useRouter()
const route = useRoute()
const settingsModal = useSettingsModal()
const toast = useToast()
const { authReady, authChecking } = useAuth()
const { removeDir } = useRecentDirs()
const { projectDir } = useProjectPaths()
const { config, sessions } = useSSE()
const expandedProjects = ref<Record<string, boolean>>({})

function basename(path: string) {
  if (!path) return ''
  const parts = path.split('/').filter(Boolean)
  return parts.length > 0 ? parts[parts.length - 1] : path
}

// 项目列表 = 后端单一来源（SSE config.recent_dirs）。后端已合并 recent_dirs.json
// （用户手选，recency 优先）+ events.db sessions 的 cwd，去重后随 SSE 推送。
const visibleDirs = computed<string[]>(() => config.value?.recent_dirs ?? [])

// 侧边栏品牌名：全局配置 brand_name（SSE 实时推），缺失回落默认。
const brandName = computed(
  () => config.value?.brand_name?.trim() || DEFAULT_BRAND_NAME,
)

const activeRunId = computed(() => {
  return route.name === 'runView' ? String(route.params.id || '') : ''
})
const hasRunningSessions = computed(() => sessions.value.some(session => session.state === 'running'))

function normalizeDir(path: string | undefined) {
  if (!path) return ''
  if (path.length <= 1) return path
  return path.replace(/[\\/]+$/, '')
}

// 侧边栏的一条运行入口：由同一 run 的 graph 成员会话聚合而来
interface RunEntry {
  run_id: string
  title: string
  state: string
  created_at_iso: string
}

// graph 运行按项目归组：每个 run 在侧边栏只显示一条入口，点击进入 Run/DAG 视图；
// 节点会话本身不进列表。入口仅从带 plugin_metadata.graph 的成员 session 派生——
// 纯 bash 节点的 graph run（或首个 agent 成员尚未拉起的窗口期）不会生成入口，
// 只能从首页运行记录进入。
const runsByProject = computed(() => {
  const entries = new Map<string, RunEntry[]>()
  const byRun = new Map<string, { key: string; sessions: SessionInfo[] }>()
  for (const session of sessions.value) {
    if (!(session.plugin_metadata as { graph?: unknown } | undefined)?.graph) continue
    if (!session.run_id) continue
    const key = normalizeDir(session.project_dir)
    if (!key) continue
    const bucket = byRun.get(session.run_id)
    if (bucket) {
      bucket.sessions.push(session)
    } else {
      byRun.set(session.run_id, { key, sessions: [session] })
    }
  }
  for (const [runId, { key, sessions: members }] of byRun) {
    const graph = (members[0].plugin_metadata as { graph?: { graph_id?: string } }).graph
    const created = members.map((s) => s.created_at_iso)
    const list = entries.get(key) || []
    list.push({
      run_id: runId,
      title: graph?.graph_id || runId,
      state: members.some((s) => s.state === 'running') ? 'running' : 'stopped',
      created_at_iso: created.length ? created.reduce((a, b) => (a < b ? a : b)) : '',
    })
    entries.set(key, list)
  }
  for (const list of entries.values()) {
    list.sort((a, b) => b.created_at_iso.localeCompare(a.created_at_iso))
  }
  return entries
})

function projectRuns(path: string): RunEntry[] {
  return runsByProject.value.get(normalizeDir(path)) || []
}

function openRun(runId: string) { router.push(`/run/${runId}`) }

function onRunActivate(event: KeyboardEvent, runId: string) {
  if (event.target !== event.currentTarget) return
  if (event.key === ' ') event.preventDefault()
  openRun(runId)
}

function isProjectExpanded(path: string) {
  const key = normalizeDir(path)
  return expandedProjects.value[key] ?? key === normalizeDir(projectDir.value)
}

async function persistProjectDir(path: string) {
  projectDir.value = path
  try {
    await fetch('/api/v1/config', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ project_dir: path }) })
  } catch {}
}

async function selectProject(path: string) {
  const key = normalizeDir(path)
  const isCurrent = key === normalizeDir(projectDir.value)
  expandedProjects.value[key] = isCurrent ? !isProjectExpanded(key) : true
  if (!isCurrent) {
    await persistProjectDir(path)
    router.push('/')
  }
}

// 行级 Enter/Space 仅在自己是事件目标时响应：内部「＋ / ×」按钮的 keydown 会冒泡上来，
// 且浏览器还会对聚焦按钮合成 click，若不加区分会触发「切项目 + 开弹窗」双动作。
function onProjectRowActivate(event: KeyboardEvent, path: string) {
  if (event.target !== event.currentTarget) return
  if (event.key === ' ') event.preventDefault()
  void selectProject(path)
}

// 新建/添加项目/全部停止 的监听者只注册在 DashboardView（仅挂载于 '/'）。任何非 '/'
// 路由（/run/:id、/session/:id）下都先跳回 '/' 再派发，
// 避免事件丢失或向 keep-alive 挂起的 Dashboard 派发导致弹窗不可见。
function dispatchDashboardEvent(name: string) {
  const dispatch = () => window.dispatchEvent(new CustomEvent(name))
  const pathname = typeof window !== 'undefined' ? window.location.pathname : '/'
  if (pathname !== '/' && pathname !== '') {
    void router.push('/').finally(() => window.setTimeout(dispatch, 0))
    return
  }
  dispatch()
}
function requestNewRun() { dispatchDashboardEvent('workflow-controller:open-new-run') }
function requestAddProject() { dispatchDashboardEvent('workflow-controller:open-add-project') }
function requestStopAll() { dispatchDashboardEvent('workflow-controller:stop-all') }

// 项目行「＋」：与行点击一致地持久化 project_dir（PUT /api/v1/config + SSE 回推），
// 再打开新建运行弹窗，避免刷新后选中态回跳、或在 SSE config_update 回推前被覆盖。
async function onNewRunInProject(path: string) {
  // 未配置模型供应商时引导到设置（authChecking 期间放行：尚未得知状态，
  // 新建弹窗内自有 provider 下拉与启动按钮禁用兜底）。
  if (!authChecking.value && !authReady.value) {
    toast.warning('请先在设置中配置模型供应商')
    settingsModal.open('模型供应商')
    return
  }
  await persistProjectDir(path)
  expandedProjects.value[normalizeDir(path)] = true
  requestNewRun()
}
</script>

<template>
  <div class="sidebar">
    <div class="sidebar-brand">
      <span class="sidebar-title">{{ brandName }}</span>
    </div>
    <div class="section-header">
      <span class="section-label">项目</span>
      <button class="browse-btn" @click="requestAddProject">添加项目</button>
    </div>
    <!-- 项目导航：graph 运行入口挂在项目下，项目行可展开/收起 -->
    <div class="project-list">
      <div v-for="(path, idx) in visibleDirs" :key="path" class="project-group">
        <div
          class="project-row"
          :class="{ active: normalizeDir(projectDir) === normalizeDir(path), expanded: isProjectExpanded(path) }"
          role="button"
          tabindex="0"
          :title="path"
          :aria-expanded="isProjectExpanded(path)"
          :aria-controls="`project-runs-${idx}`"
          @click="selectProject(path)"
          @keydown.enter="onProjectRowActivate($event, path)"
          @keydown.space="onProjectRowActivate($event, path)"
        >
          <svg class="project-folder-icon" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M3 7.5a2 2 0 0 1 2-2h5l2 2h7a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" />
          </svg>
          <span class="project-name">{{ basename(path) }}</span>
          <span class="project-actions">
            <button class="project-new-run" title="新建 graph 运行" aria-label="新建 graph 运行" @click.stop="onNewRunInProject(path)">＋</button>
            <button class="dir-delete-btn" title="移除" @click.stop="void removeDir(path)">×</button>
          </span>
        </div>
        <div v-if="isProjectExpanded(path)" :id="`project-runs-${idx}`" class="project-runs">
          <div
            v-for="run in projectRuns(path)"
            :key="run.run_id"
            class="project-run-row"
            :class="{ active: activeRunId === run.run_id }"
            role="button"
            tabindex="0"
            :title="run.title"
            @click="openRun(run.run_id)"
            @keydown.enter="onRunActivate($event, run.run_id)"
            @keydown.space="onRunActivate($event, run.run_id)"
          >
            <span v-if="run.state === 'running'" title="运行进行中" class="project-running-dot" aria-label="运行进行中" />
            <span v-else class="history-dot" />
            <span class="run-name">{{ run.title }}</span>
          </div>
        </div>
      </div>
    </div>
    <div class="history-section">
      <button v-if="hasRunningSessions" class="sidebar-stop-action" @click="requestStopAll">全部停止</button>
    </div>
    <!-- 底部固定：设置 -->
    <div class="sidebar-footer">
      <button class="settings-btn" @click="settingsModal.open()">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#8f8f8f" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
          <circle cx="12" cy="12" r="3"/>
          <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/>
        </svg>
        <span>设置</span>
      </button>
    </div>
  </div>
</template>

<style scoped>
.sidebar {
  box-sizing: border-box;
  height: 100%;
  display: flex;
  flex-direction: column;
  padding: 12px;
  background: linear-gradient(180deg, #111a31 0%, #0d1426 55%, #0b1020 100%);
  border-right: 1px solid rgba(148,163,184,.18);
  color: #f8fafc;
}
.sidebar-brand {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 4px 8px 12px;
}
.sidebar-title { font-size: 16px; font-weight: 700; color: #f8fafc; letter-spacing: .3px }
.section-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 4px 8px 4px 12px;
  margin: 0 4px;
}
.section-label {
  font-size: 14px;
  color: #cbd5e1;
  font-weight: 400;
  line-height: 22px;
}
.browse-btn {
  background: transparent;
  border: 1px solid rgba(170,180,255,.7);
  cursor: pointer;
  padding: 3px 9px;
  font-size: 14px;
  line-height: 1;
  border-radius: 5px;
  color: #aab4ff;
  opacity: 1;
  transition: background .15s, border-color .15s, color .15s;
}
.browse-btn:hover { background: rgba(124,140,255,.16); border-color:#c4b5fd; color:#c4b5fd; }
.browse-btn:disabled { opacity: .45; cursor: not-allowed; background: transparent; border-color: rgba(170,180,255,.7); color: inherit; }
.dir-delete-btn {
  appearance: none;
  background: transparent !important;
  border: 0 !important;
  cursor: pointer;
  padding: 0 2px;
  line-height: 1;
  color: #64748b;
  width: 24px;
  height: 24px;
  border-radius: 6px;
  font-size: 18px;
  opacity: 0;
  flex-shrink: 0;
}
.project-row .dir-delete-btn { opacity: 1; }
.dir-delete-btn:hover {
  color: #ef4444;
  background: rgba(255,124,134,.12) !important;
}
/* 运行中：绿色呼吸点 */
.project-running-dot {
  position: relative;
  display: grid;
  place-items: center;
  width: 18px;
  height: 18px;
  flex: 0 0 18px;
  margin-left: 0;
  background: transparent;
  box-shadow: none;
  animation: none;
}
.project-running-dot::after {
  content: "";
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #18a058;
  box-shadow: 0 0 0 0 rgba(24, 160, 88, .55);
  animation: project-running-pulse 1.4s ease-out infinite;
}
@keyframes project-running-pulse {
  0% { box-shadow: 0 0 0 0 rgba(24, 160, 88, .55); opacity: 1; }
  70% { box-shadow: 0 0 0 5px rgba(24, 160, 88, 0); opacity: .7; }
  100% { box-shadow: 0 0 0 0 rgba(24, 160, 88, 0); opacity: 1; }
}
/* 项目列表独立滚动（隐藏滚动条），底部按钮始终可见 */
.project-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  margin: 4px 0;
  scrollbar-width: none;
  -ms-overflow-style: none;
}
.project-list::-webkit-scrollbar {
  display: none;
}
.project-group { margin: 1px 0 4px; }
.project-row {
  box-sizing: border-box;
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 38px;
  margin: 1px 4px;
  padding: 5px 8px;
  border-radius: 9px;
  color: #cbd5e1;
  cursor: pointer;
  user-select: none;
  transition: background .12s, color .12s;
}
.project-row:hover { background: rgba(148,163,184,.08); color: #f8fafc; }
.project-row.active { background: transparent; color: #f8fafc; }
.project-folder-icon { flex: 0 0 18px; color: #aab4d1; }
.project-name { min-width: 0; flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 14px; }
.project-actions { display: flex; align-items: center; gap: 5px; flex: 0 0 auto; }
.project-new-run { appearance: none; display: grid; place-items: center; width: 24px; height: 24px; padding: 0; border: 0; border-radius: 6px; background: transparent; color: #aab4ff; cursor: pointer; font-size: 18px; line-height: 1; }
.project-new-run:hover { background: rgba(124,140,255,.16); color: #f8fafc; }
.project-new-run:disabled { opacity: .45; cursor: not-allowed; }
.project-runs { margin: 0 4px 2px; padding-left: 0; }
.project-run-row { box-sizing: border-box; display: flex; align-items: center; gap: 8px; min-height: 32px; padding: 4px 6px; border-radius: 7px; color: #94a3b8; cursor: pointer; }
.project-run-row:hover { background: rgba(148,163,184,.08); color: #f8fafc; }
.project-run-row.active { background: rgba(124,140,255,.16); color: #f8fafc; }
.run-name { min-width:0; flex:1; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; font-size:13px; }
.sidebar-footer {
  flex-shrink: 0;
  padding: 8px 4px 0;
  border-top: 1px solid rgba(148,163,184,.14);
  margin-top: 4px;
}
.settings-btn {
  box-sizing: border-box;
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
  background: none;
  border: none;
  cursor: pointer;
  padding: 6px 8px;
  font-size: 14px;
  color: #cbd5e1 !important;
  border-radius: 6px;
  transition: background 0.12s;
}
.settings-btn:hover {
  background: rgba(148,163,184,.08);
  color: #f8fafc !important;
}
.history-section { flex:0 0 auto; min-height:0; padding:0 4px 10px; }
.history-dot { position:relative; display:grid; place-items:center; width:18px; height:18px; flex:0 0 18px; color:#64748b; }
.history-dot::after { content:""; width:7px; height:7px; border-radius:50%; background:currentColor; }
.sidebar-stop-action { width:100%; margin-top:7px; padding:5px 8px; border:1px solid rgba(255,124,134,.28); border-radius:7px; background:rgba(255,124,134,.08); color:#ff9ca3; cursor:pointer; font-size:11px; }
</style>
