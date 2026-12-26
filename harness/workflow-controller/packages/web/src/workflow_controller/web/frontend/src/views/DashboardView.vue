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
// 首页：graph 运行记录列表；并承接侧边栏的全局事件（新建运行 / 添加项目 / 全部停止）。
import { onActivated, onMounted, onUnmounted, ref, watch } from 'vue'
import { NButton, NModal, NEmpty, NSpin, NTag } from 'naive-ui'
import { useSSE } from '../composables/useSSE'
import { useSessions } from '../composables/useSessions'
import { useRecentDirs } from '../composables/useRecentDirs'
import { useToast } from '../composables/useToast'
import { useConfirm } from '../composables/useConfirm'
import { useProjectPaths } from '../composables/useProjectPaths'
import { useRuns } from '../composables/useRuns'
import { runStatusColor, runStatusLabel } from '../utils/runStatus'
import NewRunModal from '../components/NewRunModal.vue'
import InlineDirectoryPicker from '../components/common/InlineDirectoryPicker.vue'

const toast = useToast()
const { confirmAction } = useConfirm()
const { connected } = useSSE()
const { stopAll } = useSessions()
const { addDir } = useRecentDirs()
const { projectDir } = useProjectPaths()
const { runs, refreshRuns } = useRuns()
const newRunModalRef = ref<InstanceType<typeof NewRunModal> | null>(null)

// 运行记录加载状态
const loadingRuns = ref(false)
const runsError = ref(false)

async function loadRuns() {
  if (loadingRuns.value) return
  loadingRuns.value = true
  try {
    runsError.value = !await refreshRuns({ silent: true })
  } finally {
    loadingRuns.value = false
  }
}

watch(connected, (val, prev) => {
  if (!val && prev) toast.warning('连接断开 · 正在重连...')
  if (val && !prev) {
    toast.success('已重新连接')
    void loadRuns()
  }
})
onMounted(() => {
  void loadRuns()
  window.addEventListener('workflow-controller:open-new-run', handleOpenNewRun)
  window.addEventListener('workflow-controller:open-add-project', handleOpenAddProject)
  window.addEventListener('workflow-controller:stop-all', handleStopAll)
})
onActivated(() => {
  void loadRuns()
})
onUnmounted(() => {
  window.removeEventListener('workflow-controller:open-new-run', handleOpenNewRun)
  window.removeEventListener('workflow-controller:open-add-project', handleOpenAddProject)
  window.removeEventListener('workflow-controller:stop-all', handleStopAll)
})
// 侧边栏的新建/添加项目/全部停止按钮经全局事件触发；本视图（仅挂载于 '/'）统一承接。
function handleOpenNewRun() { newRunModalRef.value?.open() }
function handleOpenAddProject() { showAddProjectModal.value = true }
function handleStopAll() { void doStopAll() }

async function doStopAll() {
  if (!await confirmAction('全部停止', '确定要停止所有项目的会话吗？')) return
  try {
    await stopAll()
    toast.info('正在停止所有会话...')
  } catch (e: any) {
    toast.error(`停止失败: ${e?.message || e}`)
  }
}

// ── 添加项目 ───────────────────────────────────────────────────────
const showAddProjectModal = ref(false)

// 从本地文件夹添加项目：写 recent_dirs + 持久化 project_dir。
async function onLocalFolderSelected(path: string) {
  const result = await addDir(path)
  if (!result.ok) {
    if (result.error === 'path not found') toast.error('该路径在当前主机不存在')
    else if (result.error === 'transient dir') toast.error('该路径位于系统临时目录（会被系统自动清理），不能作为项目目录')
    else toast.error('项目添加失败')
    return
  }
  projectDir.value = path
  try {
    const res = await fetch('/api/v1/config', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ project_dir: path }) })
    if (!res.ok) throw new Error(`PUT /api/v1/config ${res.status}`)
    const saveRes = await fetch('/api/v1/config/save', { method: 'POST' })
    if (!saveRes.ok) throw new Error(`POST /api/v1/config/save ${saveRes.status}`)
    toast.success('项目已添加')
    showAddProjectModal.value = false
  } catch (e: any) {
    toast.error(`项目添加失败（保存配置出错）: ${e?.message || e}`)
  }
}

// 运行记录行的目录名：work_dir 取最后一段，缺失时留空
function workDirName(workDir: string | null) {
  return workDir?.split('/').filter(Boolean).pop() || ''
}
</script>

<template>
  <div class="dashboard">
    <div class="dashboard-head">
      <h2 class="dashboard-title">运行记录</h2>
      <n-button size="small" :loading="loadingRuns" @click="loadRuns">刷新</n-button>
    </div>
    <n-spin v-if="loadingRuns && !runs.length" />
    <n-empty v-else-if="runsError && !runs.length" description="无法加载运行记录">
      <template #extra>
        <n-button size="small" @click="loadRuns">重试</n-button>
      </template>
    </n-empty>
    <n-empty v-else-if="!runs.length" description="暂无运行记录" />
    <div v-else class="run-list">
      <!-- 刷新失败时保留上次加载的记录，只给出提示 -->
      <div v-if="runsError" class="run-refresh-error">刷新失败，以下为上次加载的记录</div>
      <router-link
        v-for="run in runs"
        :key="run.run_id"
        class="run-row"
        :to="{ name: 'runView', params: { id: run.run_id } }"
        :title="run.run_id"
      >
        <span class="run-label">{{ run.label || run.run_id }}</span>
        <span class="run-meta">{{ workDirName(run.work_dir) }} · {{ run.created_at }}</span>
        <n-tag
          size="small"
          :bordered="false"
          round
          :color="{ color: runStatusColor(run.status) }"
        >{{ runStatusLabel(run.status) }}</n-tag>
      </router-link>
    </div>
  </div>

  <NewRunModal ref="newRunModalRef" />

  <n-modal v-model:show="showAddProjectModal" preset="card" title="添加项目" style="width:560px">
    <div class="local-folder-import">
      <div class="local-folder-title">添加本地项目</div>
      <div class="local-folder-description">选择一个本地文件夹，将它添加到左侧项目列表。</div>
      <InlineDirectoryPicker :initial-path="projectDir || undefined" @selected="onLocalFolderSelected" />
    </div>
  </n-modal>
</template>

<style scoped>
.dashboard {
  min-height: 100vh;
  padding: 20px 24px;
  background-image: var(--workflow-controller-empty-background-image, none);
  background-position: center;
  background-size: var(--workflow-controller-empty-background-size, cover);
  background-repeat: no-repeat;
}
.dashboard-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 12px;
}
.dashboard-title {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
  color: var(--workflow-controller-text, #f8fafc);
}
.run-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-width: 960px;
}
.run-refresh-error { font-size: 12px; color: var(--workflow-controller-error, #ff9ca3); }
.run-row {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 8px 12px;
  border-radius: 8px;
  text-decoration: none;
  color: var(--workflow-controller-text, #f8fafc);
  background: var(--workflow-controller-run-row-background, rgba(148,163,184,.08));
  transition: background .15s;
}
.run-row:hover { background: rgba(124,140,255,.16); }
.run-label { min-width: 0; flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 14px; }
.run-meta { flex: 0 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 12px; color: var(--workflow-controller-text-muted, #94a3b8); }
.local-folder-import { display:flex; flex-direction:column; gap:10px; padding:16px 4px 6px; }
.local-folder-title { color:var(--workflow-controller-text, #f8fafc); font-size:15px; font-weight:600; letter-spacing:.01em; }
.local-folder-description { color:var(--workflow-controller-text-muted, #94a3b8); font-size:13px; line-height:20px; }
</style>
