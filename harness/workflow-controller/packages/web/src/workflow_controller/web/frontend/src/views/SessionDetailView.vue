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
import { computed, ref, onMounted, onUnmounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NButton, NInput, NCard, NTag, NBadge, NFlex, NEmpty, NAlert, NSpin, NText, NModal, NPopover, NDropdown, NProgress } from 'naive-ui'
import { useSSE } from '../composables/useSSE'
import { useSessions } from '../composables/useSessions'
import { useToast } from '../composables/useToast'
import type { SessionInfo, ClaudeEvent } from '../types/api'
import type { RunRecord } from '../types/runs'
import VirtualLog from '../components/common/VirtualLog.vue'
import WatchdogAlerts from '../components/common/WatchdogAlerts.vue'
import {
  fmtExpandedSubagentBlock,
  fmtCollapsedSubagentBlock,
  fmtThinkingBlock,
  type TypedLine,
} from '../utils/subagentLines'
import { waitingInputKind } from '../utils/waitingInput'
import { runStatusColor } from '../utils/runStatus'
import { collectWatchdogAlerts } from '../utils/watchdogAlerts'

// 长文本行数护栏：assistant 回复超过该行数时不全部内联渲染（见 fmtEventLines）。
const MAX_ASSISTANT_LINES = 200
// 单行字符护栏：超长单行（长 JSON/URL 等）在固定行高的虚拟滚动路径会被横向
// 裁剪且无查看入口，截断为预览行并挂 modal 全文。
const MAX_ASSISTANT_LINE_CHARS = 200

defineOptions({ name: 'SessionDetailView' })

const route = useRoute()
const router = useRouter()
const toast = useToast()
const { sessions, eventsBySession, connected, runStateEventCount } = useSSE()
const { pause, resume, sendMessage } = useSessions()

const sessionId = computed(() => route.params.id as string)
const localSession = ref<SessionInfo | null>(null)
const sessionLoading = ref(true)
const sseSession = computed(() => sessions.value.find(s => s.id === sessionId.value))
const session = computed(() => sseSession.value || localSession.value || undefined)
const nativeSessionId = computed(() => session.value?.native_session_id ?? null)

async function fetchLocalSession() {
  const id = sessionId.value
  if (!id) return
  sessionLoading.value = true
  try {
    const r = await fetch(`/api/v1/sessions/${id}`)
    const data = r.ok ? await r.json() : null
    if (sessionId.value === id) localSession.value = data?.id === id ? data : null
  } catch {
    if (sessionId.value === id) localSession.value = null
  } finally {
    if (sessionId.value === id) sessionLoading.value = false
  }
}

watch(sessionId, () => { localSession.value = null; sessionLoading.value = true; fetchLocalSession() }, { immediate: true })

// 删除当前正在查看的会话（入口在侧栏会话行）：session 从有变 null 后路由仍指向
// 该会话，视图会落入「会话未找到」空态，这里补 watcher 自动回首页。
// 用 prev 的会话 id 与当前 route 比对，避免「切换到另一个会话」的瞬时空窗误触发。
watch(session, (now, prev) => {
  if (!now && prev && route.name === 'sessionDetail' && String(prev.id) === sessionId.value) {
    router.replace('/')
  }
})

// 迭代分隔行的分母：会话快照优先
const maxIterations = ref(10)
watch(() => session.value?.max_iterations, (v) => { if (typeof v === 'number') maxIterations.value = v }, { immediate: true })

const replyMode = ref('auto')
watch(() => session.value?.reviewer_mode, mode => {
  if (mode) replyMode.value = mode
}, { immediate: true })
const waitingForAutoReplyFallback = computed(() => session.value?.waiting_for_auto_reply_fallback === true)
const manualPrompt = ref('')
const sidebarCollapsed = ref(false)
const SIDEBAR_WIDTH_STORAGE_KEY = 'workflow-controller-session-sidebar-width'
const SIDEBAR_DEFAULT_WIDTH = 340
const SIDEBAR_MIN_WIDTH = 260
const SIDEBAR_MAX_WIDTH = 600
const SIDEBAR_RESIZER_WIDTH = 16
const OUTPUT_MIN_WIDTH = 240

function loadSidebarWidth(): number {
  if (typeof window === 'undefined') return SIDEBAR_DEFAULT_WIDTH
  try {
    const width = Number(window.localStorage.getItem(SIDEBAR_WIDTH_STORAGE_KEY))
    return Number.isFinite(width) && width >= SIDEBAR_MIN_WIDTH && width <= SIDEBAR_MAX_WIDTH
      ? width
      : SIDEBAR_DEFAULT_WIDTH
  } catch {
    return SIDEBAR_DEFAULT_WIDTH
  }
}

const panelsContainer = ref<HTMLElement | null>(null)
const preferredSidebarWidth = ref(loadSidebarWidth())
const availableSidebarMax = ref(SIDEBAR_MAX_WIDTH)
const sidebarWidth = computed(() => Math.min(
  Math.max(preferredSidebarWidth.value, SIDEBAR_MIN_WIDTH),
  availableSidebarMax.value,
))
const isResizingSidebar = ref(false)
let panelsResizeObserver: ResizeObserver | null = null
let sidebarResizeStartX = 0
let sidebarResizeStartWidth = SIDEBAR_DEFAULT_WIDTH
let previousBodyCursor = ''
let previousBodyUserSelect = ''

function updateSidebarBounds() {
  const containerWidth = panelsContainer.value?.clientWidth ?? 0
  availableSidebarMax.value = containerWidth > 0
    ? Math.max(
        SIDEBAR_MIN_WIDTH,
        Math.min(SIDEBAR_MAX_WIDTH, containerWidth - SIDEBAR_RESIZER_WIDTH - OUTPUT_MIN_WIDTH),
      )
    : SIDEBAR_MAX_WIDTH
}

function persistSidebarWidth() {
  if (typeof window === 'undefined') return
  try {
    window.localStorage.setItem(SIDEBAR_WIDTH_STORAGE_KEY, String(Math.round(preferredSidebarWidth.value)))
  } catch {}
}

function setSidebarWidth(width: number, persist = false) {
  preferredSidebarWidth.value = Math.min(
    Math.max(width, SIDEBAR_MIN_WIDTH),
    availableSidebarMax.value,
  )
  if (persist) persistSidebarWidth()
}

function startSidebarResize(event: PointerEvent) {
  if ((event.pointerType === 'mouse' && event.button !== 0) || isResizingSidebar.value) return
  isResizingSidebar.value = true
  sidebarResizeStartX = event.clientX
  sidebarResizeStartWidth = sidebarWidth.value
  const handle = event.currentTarget as HTMLElement
  handle.setPointerCapture(event.pointerId)
  previousBodyCursor = document.body.style.cursor
  previousBodyUserSelect = document.body.style.userSelect
  document.body.style.cursor = 'col-resize'
  document.body.style.userSelect = 'none'
  event.preventDefault()
}

function moveSidebarResize(event: PointerEvent) {
  if (!isResizingSidebar.value) return
  // 手柄在右侧 Overview 面板左缘：向右拖减小该面板宽度，向左拖扩大。
  setSidebarWidth(sidebarResizeStartWidth - (event.clientX - sidebarResizeStartX))
  event.preventDefault()
}

function finishSidebarResize() {
  if (!isResizingSidebar.value) return
  isResizingSidebar.value = false
  document.body.style.cursor = previousBodyCursor
  document.body.style.userSelect = previousBodyUserSelect
  persistSidebarWidth()
}

function resizeSidebarWithKeyboard(event: KeyboardEvent) {
  if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
  // 键盘方向按 separator 键盘约定作用于 aria-valuenow（面板宽度）：→ 增大、← 减小，
  // 与鼠标拖拽的物理方向（手柄右移 = 面板变窄）相反。
  const direction = event.key === 'ArrowRight' ? 1 : -1
  setSidebarWidth(sidebarWidth.value + direction * (event.shiftKey ? 50 : 10), true)
  event.preventDefault()
}

watch(panelsContainer, (element, previousElement) => {
  if (previousElement) panelsResizeObserver?.unobserve(previousElement)
  if (!element || typeof ResizeObserver === 'undefined') return
  if (!panelsResizeObserver) panelsResizeObserver = new ResizeObserver(updateSidebarBounds)
  panelsResizeObserver.observe(element)
  updateSidebarBounds()
}, { flush: 'post' })

// 思考块与子代理消息块的展开态（expandId → 已展开）
const expandedSubagents = ref<Set<string>>(new Set())
const modalContent = ref('')  // 长文本弹窗内容（user_message 等）
const modalContentShow = computed({
  get: () => modalContent.value !== '',
  set: (v: boolean) => { if (!v) modalContent.value = '' },
})
const reviewerEnabled = ref(true)
// 会话自带 reviewer 开关（SessionInfo.reviewer_enabled）优先：表单可
// 按会话关闭 reviewer，输入门控与「回复: 自动/手动」按钮随之按会话区分，
// 无会话读数（旧后端/未加载）时回落全局配置。
const sessionReviewerEnabled = computed(
  () => session.value?.reviewer_enabled ?? reviewerEnabled.value,
)
// Reviewer 目标编辑：生效值以会话快照为准，本端刚保存的值只在「保存后 → 快照追平前」优先
const reviewerTaskGoal = computed(() => session.value?.reviewer_task_goal?.trim() || '')
const reviewerGoalSaved = ref<string | null>(null)
let reviewerGoalSnapshotAtSave = ''
const appliedReviewerGoal = computed(() => reviewerGoalSaved.value ?? reviewerTaskGoal.value)
const reviewerGoalDraft = ref('')
const reviewerGoalDirty = ref(false)
const reviewerGoalSaving = ref(false)
const reviewerGoalUpdatable = computed(() => {
  const draft = reviewerGoalDraft.value.trim()
  return draft !== '' && draft !== appliedReviewerGoal.value && !reviewerGoalSaving.value
})
watch(sessionId, () => {
  reviewerGoalSaved.value = null
  reviewerGoalDirty.value = false
  reviewerGoalDraft.value = reviewerTaskGoal.value
})
// 快照离开保存时的值（追平本端保存值，或被其他端改成新值）后，本端优先结束
watch(reviewerTaskGoal, (goal) => {
  if (reviewerGoalSaved.value !== null && goal !== reviewerGoalSnapshotAtSave) {
    reviewerGoalSaved.value = null
  }
})
// 生效值变化只同步未编辑的草稿，不覆盖用户正在输入的内容；首帧以生效值起稿
watch(appliedReviewerGoal, (goal) => {
  if (!reviewerGoalDirty.value) reviewerGoalDraft.value = goal
}, { immediate: true })

// ── run 归属（workflow 成员的操作路由与恢复预判）─────────────────
// 所属 run 行：kind 决定成员操作走 run 面（单一写者）还是直通 session 面；
// status 供恢复按钮的拒绝原因预判。kind 不可变，按 run_id 缓存避免 250ms 快照重拉
const runRowByRunId = ref<Record<string, RunRecord>>({})
// 404 的 run 视为已删：无 run 面可指路，直通 session 面（与后端守卫同判）
const absentRunIds = ref<Record<string, boolean>>({})
const memberRunId = computed(() => session.value?.run_id ?? null)
const memberRun = computed(() =>
  memberRunId.value ? runRowByRunId.value[memberRunId.value] ?? null : null)
// kind 未知窗口（有 run_id、行未拉到且非 404）：workflow 成员误投 session 面
// 必被守卫 409，盲投 run 面又违背无驱动成员直通——门禁成员操作直到 kind 确定
const memberRunPending = computed(() =>
  !!memberRunId.value && !memberRun.value && !absentRunIds.value[memberRunId.value])
const isWorkflowMember = computed(() => memberRun.value?.kind === 'workflow')
// 成员操作路由：workflow 成员经 run 面（有 run_id 才路由），其余直通 session 面
const memberRunRouteId = computed(() => isWorkflowMember.value ? memberRunId.value : null)

let memberRunRetryTimer: ReturnType<typeof setTimeout> | null = null
let memberRunRetryDelayMs = 300

// 清除进行中的 run 行重试
function clearMemberRunRetry() {
  if (memberRunRetryTimer) { clearTimeout(memberRunRetryTimer); memberRunRetryTimer = null }
}

// 拉取所属 run 行；404 记为已删，瞬时失败按退避重试
async function fetchMemberRun(runId: string) {
  clearMemberRunRetry()
  try {
    const r = await fetch(`/api/v1/runs/${runId}`)
    if (r.status === 404) {
      absentRunIds.value = { ...absentRunIds.value, [runId]: true }
      memberRunRetryDelayMs = 300
      return
    }
    if (!r.ok) throw new Error(`HTTP ${r.status}`)
    const d = await r.json()
    if (!d?.run || d.run.run_id !== runId) throw new Error('unexpected payload')
    runRowByRunId.value = { ...runRowByRunId.value, [runId]: d.run }
    memberRunRetryDelayMs = 300
  } catch {
    // 瞬时失败不是终态：不门禁到永远——退避重试（300ms 起倍增、封顶 5s），
    // 成功或 404 即停；成员已切换则放弃（watch 会另起新拉取）
    if (memberRunId.value !== runId) { memberRunRetryDelayMs = 300; return }
    memberRunRetryTimer = setTimeout(() => {
      memberRunRetryTimer = null
      void fetchMemberRun(runId)
    }, memberRunRetryDelayMs)
    memberRunRetryDelayMs = Math.min(memberRunRetryDelayMs * 2, 5000)
  }
}

watch(memberRunId, (runId) => {
  memberRunRetryDelayMs = 300
  clearMemberRunRetry()
  if (runId) void fetchMemberRun(runId)
}, { immediate: true })
// run 状态类事件驱动重拉（恢复/停止后拒绝原因即时刷新）
watch(() => memberRunId.value ? runStateEventCount.value[memberRunId.value] : 0, () => {
  if (memberRunId.value) void fetchMemberRun(memberRunId.value)
})

async function loadConfig() {
  try {
    const r = await fetch('/api/v1/config')
    const c = await r.json()
    replyMode.value = session.value?.reviewer_mode || c.reviewer?.mode || 'auto'
    reviewerEnabled.value = c.reviewer?.enabled !== false
  } catch {}
}

async function loadHistoryEvents() {
  if (!sessionId.value) return
  try {
    const r = await fetch(`/api/v1/events?session_id=${sessionId.value}&since=0`)
    if (!r.ok) { historyEvents.value = []; return }
    const d = await r.json()
    historyEvents.value = d.events || []
  } catch {
    historyEvents.value = []
  }
}

onMounted(loadConfig)

watch(sessionId, () => { void loadHistoryEvents() }, { immediate: true })

onUnmounted(() => {
  finishSidebarResize()
  clearMemberRunRetry()
  panelsResizeObserver?.disconnect()
  panelsResizeObserver = null
})

const historyEvents = ref<ClaudeEvent[]>([])

const sessionEvents = computed(() => {
  const sse = eventsBySession.value[sessionId.value] || []
  const hist = historyEvents.value.filter(e => e.session_id === sessionId.value)
  // 去重键须含 data.agent_id：并行派发的多个 subagent_start/stop 可共享同一
  // 时间戳（InteractionBridge 的 dispatchTimestamp 相同），仅 ts+type 会把
  // 兄弟子代理事件错误去重。
  const keyOf = (e: ClaudeEvent) => {
    const aid = (e.data as Record<string, unknown> | null)?.agent_id
    return `${e.timestamp}:${e.event_type}:${typeof aid === 'string' ? aid : ''}`
  }
  const seen = new Set<string>()
  const dedupedSse = sse.filter(e => {
    const k = keyOf(e)
    if (seen.has(k)) return false
    seen.add(k)
    return true
  })
  return [...dedupedSse, ...hist.filter(e => !seen.has(keyOf(e)))]
})

// watchdog 告警徽标计数：告警面板挂在 popover 里、未打开时不挂载，故不读组件内部状态，
// 直接用同一份筛选函数从 sessionEvents 实时计算
const watchdogAlertCount = computed(() => collectWatchdogAlerts(sessionEvents.value).length)
const watchdogHasAlerts = computed(() => watchdogAlertCount.value > 0)

// ── 问题等待提示 ──────────────────────────────────────────────────
const bannerKind = computed(() => waitingInputKind(sessionEvents.value))

const showWaitingBanner = computed(() => waitingForAutoReplyFallback.value || bannerKind.value !== null)

// 历史人工回复下拉选项：从 log_manual 事件提取已发送消息，最近优先、去重
const manualHistoryOptions = computed(() => {
  const seen = new Set<string>()
  const options: { label: string; key: string }[] = []
  for (let i = sessionEvents.value.length - 1; i >= 0; i--) {
    const e = sessionEvents.value[i]
    if (e.event_type !== 'log_manual') continue
    const prompt = (e.data as Record<string, unknown> | null)?.prompt
    if (typeof prompt !== 'string' || !prompt.trim()) continue
    if (seen.has(prompt)) continue
    seen.add(prompt)
    options.push({ label: prompt, key: prompt })
  }
  return options
})

// 时间展示为浏览器本地时区的完整日期与分钟：YYYY-MM-DD HH:mm。
function formatLogTimestamp(value: string): string {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  const pad = (part: number) => String(part).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} `
    + `${pad(date.getHours())}:${pad(date.getMinutes())}`
}

const workerOutput = computed((): TypedLine[] => {
  const sorted = [...sessionEvents.value].sort((a, b) => (a.timestamp || '').localeCompare(b.timestamp || ''))
  const src = sorted.slice(-500)

  const saMsgs = new Map<string, any[]>()
  const saMeta = new Map<string, { type: string; tokens: number; content: string }>()
  const saLastIdx = new Map<string, number>()
  for (let i = 0; i < src.length; i++) {
    const e = src[i]
    if (e.event_type !== 'subagent_start' && e.event_type !== 'subagent_progress' && e.event_type !== 'subagent_stop') continue
    const sd = e.data as any
    const id = sd.agent_id || ''
    if (!id) continue
    if (e.event_type === 'subagent_start') {
      if (!saMsgs.has(id)) saMsgs.set(id, [])
      if (!saMeta.has(id)) saMeta.set(id, { type: sd.agent_type || 'subagent', tokens: 0, content: '' })
    } else if (e.event_type === 'subagent_progress') {
      if (!saMsgs.has(id)) saMsgs.set(id, [])
      if (!saMeta.has(id)) saMeta.set(id, { type: sd.agent_type || 'subagent', tokens: 0, content: '' })
      saMsgs.get(id)!.push(...(sd.messages || []))
      saLastIdx.set(id, i)
    } else if (e.event_type === 'subagent_stop') {
      // stop 带非空 messages 时以其为准（权威全量）；为空或缺失时保留
      // progress 累积——envelope 缺失 / db 读空等降级路径不清空折叠块。
      const stopMessages = sd.messages || []
      if (stopMessages.length > 0 || !saMsgs.has(id)) saMsgs.set(id, stopMessages)
      saMeta.set(id, { type: sd.agent_type || 'subagent', tokens: Number(sd.total_tokens) || 0, content: sd.content || '' })
      saLastIdx.set(id, i)
    }
  }

  const out: TypedLine[] = []
  let lastIter = -1

  // ── 工具结果配对（两趟预计算，主循环只消费结论）──
  // 优先按 tool_use_id 精确配对（driver 在 tool_call 里带 tool_use_id）；
  // 历史会话中缺 id 的是旧 tool_call（tool_result 一直带 tool_use_id），此时回退按
  // tool_name 认领尚未被认领的结果（登记顺序先到先得），再退回同名工具 FIFO 队列。
  // 结果可能先于调用（SDK/CLI/hook 在 assistant 消息里先发 TOOL_RESULT 再发
  // TOOL_CALL），也可能后于调用（user_message 内嵌块），因此渲染前用两趟扫描确定
  // 配对，避免并行/批量调用时结果错配。
  const resultByUseId = new Map<string, { content: string; isError: boolean; srcIdx: number | null; srcMsgIdx: number; claimed: boolean; name: string }>()
  const pendingResultsByName = new Map<string, Array<{ content: string; isError: boolean; srcIdx: number }>>()
  const consumedStandaloneIdx = new Set<number>()
  const callResultByIdx = new Map<number, { content: string; isError: boolean }>()

  // 第一趟：登记独立 tool_result 事件与 user_message 内嵌 tool_result 块。
  // 同一 uid 同时有独立事件和嵌入块时，保留独立事件（与先后顺序无关）：
  // 只有它带可被认领消费的事件下标，由它负责该 uid 的展示，避免渲染两次。
  // 同型重复也只保留首个：后续同 uid 独立事件直接记入抑制集合（首个无论
  // 是否被认领都由它展示）；嵌入块记 srcMsgIdx，渲染时据此区分登记来源
  // 消息，多条消息内嵌同 uid 同样只渲染一次。
  for (let i = 0; i < src.length; i++) {
    const e = src[i]
    if (e.event_type === 'tool_result') {
      const d = e.data || {}
      const uid = String((d as any).tool_use_id || '')
      const content = toolResultText(d)
      const isError = Boolean((d as any).is_error)
      if (uid) {
        const prev = resultByUseId.get(uid)
        if (!prev || prev.srcIdx === null) {
          resultByUseId.set(uid, { content, isError, srcIdx: i, srcMsgIdx: -1, claimed: false, name: String((d as any).tool_name || '') })
        } else {
          consumedStandaloneIdx.add(i)
        }
      } else {
        const key = String((d as any).tool_name || '_')
        const q = pendingResultsByName.get(key)
        if (q) q.push({ content, isError, srcIdx: i })
        else pendingResultsByName.set(key, [{ content, isError, srcIdx: i }])
      }
    } else if (e.event_type === 'user_message' && Array.isArray((e.data as any).content)) {
      for (const b of (e.data as any).content) {
        if (b && b.type === 'tool_result') {
          const uid = String(b.tool_use_id || '')
          if (uid && !resultByUseId.has(uid)) {
            resultByUseId.set(uid, {
              content: typeof b.content === 'string' ? b.content.trim() : '',
              isError: Boolean(b.is_error),
              srcIdx: null,
              srcMsgIdx: i,
              claimed: false,
              name: String(b.tool_name || ''),
            })
          }
        }
      }
    }
  }

  // 第二趟：为每个 tool_call 认领结果。分两阶段，避免混合新旧事件的会话中同一
  // 结果被两个工具块重复认领：
  //   阶段 A —— 带 tool_use_id 的调用先全部精确匹配，并跳过已认领条目。这样后到的
  //     无 id 旧 call 的按名回退不会抢先认领属于新调用的结果。
  //   阶段 B —— 无 id 的历史旧 call 按 tool_name 认领未 claim 的结果（登记顺序=
  //     时间线，先到先得），最后回退同名 FIFO。带 uid 的调用只等待自己的结果，
  //     不落入按名回退。
  for (let i = 0; i < src.length; i++) {
    if (src[i].event_type !== 'tool_call') continue
    const d = src[i].data || {}
    const uid = String((d as any).tool_use_id || '')
    if (!uid) continue
    const r = resultByUseId.get(uid)
    if (!r || r.claimed) continue
    r.claimed = true
    if (r.srcIdx !== null) consumedStandaloneIdx.add(r.srcIdx)
    callResultByIdx.set(i, { content: r.content, isError: r.isError })
  }
  for (let i = 0; i < src.length; i++) {
    if (src[i].event_type !== 'tool_call') continue
    const d = src[i].data || {}
    const uid = String((d as any).tool_use_id || '')
    if (uid) continue
    const name = String((d as any).name || '?')
    let claimed: { content: string; isError: boolean; srcIdx: number | null } | undefined
    for (const r of resultByUseId.values()) {
      if (!r.claimed && r.name === name) {
        claimed = r
        r.claimed = true
        break
      }
    }
    if (claimed) {
      if (claimed.srcIdx !== null) consumedStandaloneIdx.add(claimed.srcIdx)
      callResultByIdx.set(i, { content: claimed.content, isError: claimed.isError })
      continue
    }
    const q = pendingResultsByName.get(name)
    const r = q && q.length > 0 ? q.shift() : undefined
    if (r) {
      consumedStandaloneIdx.add(r.srcIdx)
      callResultByIdx.set(i, { content: r.content, isError: r.isError })
    }
  }

  for (let i = 0; i < src.length; i++) {
    const e = src[i]
    const t = e.event_type
    const d = e.data || {}
    const ts = formatLogTimestamp(e.timestamp || '')
    const iter = e.iteration || 0

    // 已被对应工具块消费、或同 uid 首个独立事件已登记的同型重复：不再单独渲染。
    if (t === 'tool_result' && consumedStandaloneIdx.has(i)) continue

    if (t.startsWith('log_') && t !== 'log_manual' && t !== 'log_eval' && !(d as any).hook) continue

    if (iter > 0 && iter !== lastIter) {
      if (out.length) out.push({ text: '', cls: 'cls-separator' })
      out.push({ text: `━━ Iteration ${iter}/${maxIterations.value || '?'} ━━`, cls: 'cls-iter' })
      lastIter = iter
    }

    if ((d as any).hook) {
      for (const ln of fmtHookLines(d, ts)) out.push(ln)
      continue
    }

    if (t === 'subagent_start' || t === 'subagent_progress' || t === 'subagent_stop') {
      for (const ln of fmtSubagentLines(e, ts, i, saMsgs, saMeta, saLastIdx)) out.push(ln)
      continue
    }

    if (t === 'tool_result') {
      // 孤立 tool_result：没有匹配的 tool_call（调用滑出窗口等），照常渲染，
      // 避免结果从日志中整条消失。
      const content = toolResultText(d)
      const failed = Boolean((d as any).is_error)
      if (content) pushResultPreviewLines(out, ts, content, failed)
      continue
    }

    if (t === 'tool_call') {
      const name = String((d as any).name || '?')
      const command = String((d as any).arg || '')
      const matched = callResultByIdx.get(i)
      const failed = Boolean((d as any).is_error) || Boolean(matched?.isError)
      // 失败原因补取：hook server 等场景错误文本只在 error/tool_error 字段，
      // toolResultText 的 content/tool_response/tool_output 链取不到时会落空。
      const resultText = matched?.content || String((d as any).error || '')
      // 展开 ID 基于事件时间戳（+名称/参数），不随 500 事件滑动窗口下标平移，
      // 事件流增长时已展开的工具块不会自发折叠。
      const expandId = toolExpandId(e, name, command)
      const expanded = expandedSubagents.value.has(expandId)
      out.push({
        text: '',
        cls: 'tool-block-line',
        expandId,
        block: { title: `[${ts}] ${name}`, command, ...toolResultBlock(resultText), expanded, failed },
      })
      continue
    }

    if (t === 'user_message') {
      const content = d.content
      // 内嵌 tool_result 块：该 uid 已有独立事件登记（由独立事件负责展示，
      // 无论其是否被认领）、已被工具块认领、或登记来源是其他消息的同型
      // 重复块时跳过；仅当本块是该 uid 的唯一表示且未被认领时渲染，避免
      // 同一结果出现两份。
      if (Array.isArray(content)) {
        for (const b of content) {
          if (b && b.type === 'tool_result') {
            const uid = String(b.tool_use_id || '')
            const r = uid ? resultByUseId.get(uid) : undefined
            if (!r || (r.srcIdx === null && r.srcMsgIdx === i && !r.claimed)) {
              const c = typeof b.content === 'string' ? b.content.trim() : ''
              if (c) pushResultPreviewLines(out, ts, c, Boolean(b.is_error))
            }
          }
        }
      }
      for (const ln of fmtEventLines(e, ts)) out.push(ln)
      continue
    }

    for (const ln of fmtEventLines(e, ts)) out.push(ln)
  }
  return out
})

// 独立 tool_result 事件的文本提取：兼容 SDK/CLI 的 content、
// hook 服务器的 tool_response / tool_output 等形状。
// 失败路径补取 tool_error/error：hook server 的 post-tool-use-failure 场景
// 错误文本常只在 tool_error 字段，content 链取不到时不能落空。
function toolResultText(d: any): string {
  const pick = (value: unknown): string => {
    if (typeof value === 'string') return value
    if (Array.isArray(value)) {
      return value.map((item: any) => {
        if (typeof item === 'string') return item
        const t = item?.text ?? item?.content ?? item?.value
        return typeof t === 'string' ? t : ''
      }).join('\n')
    }
    if (value && typeof value === 'object') {
      const t = (value as any).content ?? (value as any).text ?? (value as any).message
      if (typeof t === 'string') return t
      if (Array.isArray(t)) return pick(t)
    }
    return ''
  }
  // 按提取结果非空逐来源回退：?? 链会在 content 为空串/空对象时提前停住，
  // 失败结果的错误文本滞留在 tool_error/error 字段取不到。
  for (const raw of [d?.content, d?.tool_response, d?.tool_output, d?.tool_error, d?.error]) {
    const text = pick(raw).trim()
    if (text) return text
  }
  return ''
}

// 工具块结果长度护栏：Read 大文件 / bash 长输出可能几百 KB，展开即把全文一次性
// 渲染进非虚拟化 flow 容器。超过阈值时块内只放截断预览，全文挂到 fullText 供
// 「查看全文」弹窗读取，避免长会话卡顿。
const MAX_TOOL_RESULT_CHARS = 20000
function toolResultBlock(resultText: string): { result: string; fullText?: string } {
  if (resultText.length <= MAX_TOOL_RESULT_CHARS) return { result: resultText }
  return { result: resultText.slice(0, MAX_TOOL_RESULT_CHARS), fullText: resultText }
}

// 孤立/内嵌 tool_result 预览行：单行超长（minified JSON、超长 base64 等）截断为
// 预览，不整行进入非虚拟化的 flow 渲染路径。整体超过工具块同阈值时先截断再
// 切行——workerOutput 每个 SSE 批次重算，全文 split 超长输出会反复产生整份
// 行数组；modal 仍持有完整内容引用（原文始终存活于事件数据中），弹窗可看全文。
const MAX_RESULT_LINE_CHARS = 200
function pushResultPreviewLines(out: TypedLine[], ts: string, content: string, failed: boolean): void {
  const cls = failed ? 'cls-error' : 'cls-result'
  const head = content.length > MAX_TOOL_RESULT_CHARS ? content.slice(0, MAX_TOOL_RESULT_CHARS) : content
  out.push({ text: `[${ts}] ${failed ? '✗ error' : '← result'}`, cls })
  for (const l of head.split('\n').slice(0, 5)) {
    out.push({
      text: l.length > MAX_RESULT_LINE_CHARS ? `  │ ${l.slice(0, MAX_RESULT_LINE_CHARS)} …` : `  │ ${l}`,
      cls,
      modal: content,
    })
  }
}

// 工具块稳定展开 ID：基于事件时间戳，避免滑动窗口下标引起的折叠态漂移。
function toolExpandId(e: ClaudeEvent, name: string, command: string): string {
  return `tool:${e.timestamp || '?'}:${name}:${command.slice(0, 24)}`
}

// assistant 正文单行输出：超长单行截断为预览并挂 modal，固定行高路径不裁剪丢内容。
function pushAssistantBodyLine(lines: TypedLine[], l: string): void {
  if (l.length > MAX_ASSISTANT_LINE_CHARS) {
    lines.push({ text: `${l.slice(0, MAX_ASSISTANT_LINE_CHARS)} …`, cls: 'cls-user', modal: l })
  } else {
    lines.push({ text: l, cls: 'cls-user' })
  }
}

function fmtEventLines(e: ClaudeEvent, ts: string): TypedLine[] {
  const d = e.data || {}
  const t = e.event_type
  const lines: TypedLine[] = []
  switch (t) {
    case 'log_manual': {
      const prompt = (d as any).prompt || ''
      if (prompt) lines.push({ text: `[${ts}] 👤 ${prompt}`, cls: 'cls-user' })
      break
    }
    case 'assistant_message': {
      const blocks = (d.content || []) as any[]
      for (const b of blocks) {
        if (b.type === 'text') {
          const text = (b.text || '').trim()
          if (!text) continue
          lines.push({ text: `[${ts}] Assistant Message:`, cls: 'cls-user' })
          // 长文本行数护栏：assistant 回复可能几千行，配合非虚拟化 vlog-flow 会挂载
          // 数千 DOM 行。只内联前 MAX_ASSISTANT_LINES 行，剩余以「… 全文」行收起，
          // 点击弹窗看全文，完整内容不丢失。
          const bodyLines = text.split('\n')
          if (bodyLines.length > MAX_ASSISTANT_LINES) {
            for (const l of bodyLines.slice(0, MAX_ASSISTANT_LINES)) pushAssistantBodyLine(lines, l)
            lines.push({ text: `… 共 ${bodyLines.length} 行，点击查看全文`, cls: 'cls-user', modal: text })
          } else {
            for (const l of bodyLines) pushAssistantBodyLine(lines, l)
          }
        } else if (b.type === 'thinking') {
          const text = (b.thinking || '').trim()
          if (!text) continue
          // 展开 ID 追加事件唯一键：rowid 只在历史事件（/api/v1/events 下发）上存在，
          // 实时 SSE 事件不带 rowid，此时回退到完整 e.timestamp（微秒精度）而不是
          // 分钟精度的展示 ts，同一分钟内前缀相同的思考块不再联动。
          const expandId = `thinking:${e.rowid || e.timestamp || ts}:${text.slice(0, 24)}`
          for (const line of fmtThinkingBlock(text, expandId, expandedSubagents.value, `[${ts}] `)) lines.push(line)
        }
        // tool_use / tool_result blocks → 由独立的 tool_call 事件渲染，此处跳过
      }
      break
    }
    case 'step_finish':
    case 'result': {
      // 不带 usage 的 RESULT 与相邻的 STEP_FINISH 重复，不单独渲染；
      // 只渲染带用量数据的事件（历史 RESULT 或 STEP_FINISH）。
      const u = (d.usage) as any
      if (!u || Object.keys(u).length === 0) break
      lines.push({ text: `[${ts}] ${d.is_error ? '✕ 失败' : '✓ 完成'} (${Number(d.num_turns) || 0} turns, input ${u?.input_tokens || 0} / output ${u?.output_tokens || 0})`, cls: 'cls-result' })
      lines.push({ text: '', cls: '' })
      break
    }
    case 'error': {
      const errObj = (d as any).error
      // message 字段可能是对象/数字等非字符串，测量长度前先归一化
      const rawMsg = typeof errObj === 'string'
        ? errObj
        : (errObj?.data?.message || errObj?.message)
      const errMsg = typeof rawMsg === 'string' && rawMsg
        ? rawMsg
        : JSON.stringify(errObj || d).slice(0, 200)
      const isLong = errMsg.length > 80 || errMsg.includes('\n')
      if (isLong) {
        const preview = errMsg.split('\n')[0].slice(0, 80)
        lines.push({ text: `[${ts}] 错误: ${preview} …`, cls: 'cls-error', modal: errMsg })
      } else {
        lines.push({ text: `[${ts}] 错误: ${errMsg}`, cls: 'cls-error' })
      }
      break
    }
    case 'user_message': {
      const content = d.content
      // 长文本（多行或超 80 字符）只显示首行预览 + 省略号，点击弹窗看全文。
      // VirtualLog 行高固定 20px + 不换行，长 prompt 直接塞一行会被截断。
      const pushUserText = (raw: string) => {
        const text = raw.trim()
        if (!text) return
        const firstLine = text.split('\n')[0]
        const isLong = text.length > 80 || text.includes('\n')
        if (isLong) {
          const preview = firstLine.length > 80 ? firstLine.slice(0, 80) : firstLine
          lines.push({ text: `[${ts}] User Message: ${preview} …`, cls: 'cls-user', modal: text })
        } else {
          lines.push({ text: `[${ts}] User Message: ${text}`, cls: 'cls-user' })
        }
      }
      if (typeof content === 'string') {
        pushUserText(content)
      } else if (Array.isArray(content)) {
        // tool_result 内嵌块由主循环按配对状态处理（已认领时在工具块内展示，
        // 孤立时以 result 行渲染），这里只渲染文本块。
        for (const b of content) {
          if (b?.type === 'text') pushUserText(b.text || '')
        }
      }
      break
    }
    case 'system_message':
    case 'notification':
    case 'iteration_start': {
      // 三种 wire format 共享同一渲染：旧 row 仍是 'system_message'（init 子类型），
      // 新 row 'iteration_start'（init 子类型，已从 notification 桶拆出），
      // 新 row 'notification'（纯 notification，仅 api_retry 等罕见子类型）。
      // init 渲染对三种都适用；api_retry 只以 notification 类事件出现。
      const st = (d as any).subtype || ''
      if (st === 'init') {
        // model/cwd 都为空时（如 opencode）跳过，避免显示无意义的 `init: ? @ .`
        const m = (d as any).model || ''
        const c = (d as any).cwd || ''
        if (m || c) lines.push({ text: `[${ts}] init: ${m || '?'} @ ${c || '.'}`, cls: 'cls-system' })
      }
      else if (st === 'api_retry') lines.push({ text: `[${ts}] api_retry #${(d as any).attempt}: ${(d as any).error_status || ''}`, cls: 'cls-system' })
      break
    }
    case 'tool_use':
      break  // 由归一化的 tool_call 工具块展示，避免重复
    case 'log_eval': {
      const complete = (d as any).is_complete ? '✓ complete' : '✗ continue'
      const pct = Math.round(((d as any).progress || 0) * 100)
      const summary = ((d as any).summary || '').slice(0, 100)
      lines.push({ text: `[${ts}] ◆ [EVAL] ${complete} (${pct}%)${summary ? ' ' + summary : ''}`, cls: 'cls-hook-eval' })
      break
    }
    case 'subagent_context': {
      const agentType = (d as any).agent_type || 'subagent'
      const agentId = String((d as any).agent_id || '').slice(0, 12)
      const tokens = Number((d as any).current_tokens) || 0
      const window = Number((d as any).max_tokens) || 0
      const pct = Number((d as any).percentage) || 0
      lines.push({
        text: `[${ts}] 🤖 CONTEXT: ${agentType} (${agentId}) ${fmtN(tokens)} / ${fmtN(window)} (${pct}%)`,
        cls: 'cls-subagent',
      })
      break
    }
  }
  return lines
}

function fmtHookLines(d: any, ts: string): TypedLine[] {
  const tagMap: Record<string, string> = { stop_hook_llm: '审查', stop_hook_plugin: '门禁', pretool_hook_llm: 'AUQ', pretool_hook_deny_manual: 'AUQ' }
  const hook = tagMap[d.hook as string] || d.hook
  const decision = d.decision || d.answer || '?'
  const feedback = d.feedback ? ` → ${d.feedback}` : ''
  const rationale = d.rationale ? ` (${d.rationale})` : ''
  const isAuq = (d.hook as string)?.startsWith('pretool')
  const cls = isAuq ? 'cls-hook-auq' : 'cls-hook-stop'
  const lines: TypedLine[] = [{ text: `[${ts}] ◆ [${hook}] ${decision}${feedback}${rationale}`, cls }]
  const qs = d.questions as any[]
  if (qs?.length) {
    for (const q of qs) {
      const opts = (q.options || []).map((o: any) => o.label).join(', ')
      lines.push({ text: `  > ${q.header}: ${q.question}  [${opts}]`, cls })
    }
  }
  return lines
}

function fmtSubagentLines(
  e: ClaudeEvent, ts: string, idx: number,
  saMsgs: Map<string, any[]>,
  saMeta: Map<string, { type: string; tokens: number; content: string }>,
  saLastIdx: Map<string, number>,
): TypedLine[] {
  const d = e.data || {}
  const phase = e.event_type === 'subagent_start' ? 'start' : e.event_type === 'subagent_stop' ? 'stop' : 'progress'
  const fullAgentId = (d as any).agent_id || ''
  const agentId = fullAgentId.slice(0, 12)
  const meta = saMeta.get(fullAgentId) || { type: 'subagent', tokens: 0, content: '' }
  const agentType = meta.type || 'subagent'
  const tokens = meta.tokens
  const messages = saMsgs.get(fullAgentId) || []
  const lines: TypedLine[] = []

  if (phase === 'start') {
    lines.push({ text: `[${ts}] 🤖 START: ${agentType} (${agentId})`, cls: 'cls-subagent' })
    return lines
  }
  if (saLastIdx.get(fullAgentId) !== idx) return lines

  const isStop = phase === 'stop'
  const content = meta.content.trim()
  lines.push({
    text: `[${ts}] 🤖 ${isStop ? 'DONE' : '…'}: ${agentType} (${agentId})${isStop && tokens ? `, ${tokens} tokens` : ''}`,
    cls: 'cls-subagent',
  })
  if (content && isStop) {
    // VirtualLog 固定行高且不换行；每段摘要分行预览，超限时用现有 modal 看全文。
    const rows = content.split('\n').filter((line) => line.trim() !== '')
    const clipped = rows.length > 5 || rows.some((line) => line.length > 120)
    for (const line of rows.slice(0, 5)) {
      const shown = line.length > 120 ? `${line.slice(0, 120)}…` : line
      lines.push({ text: `  │ ${shown}`, cls: 'cls-subagent' })
    }
    if (clipped) lines.push({ text: '  │ …（点击查看完整内容）', cls: 'cls-subagent', modal: content })
  }

  const expandId = messages.length > 0 ? `sa:${fullAgentId}` : ''
  const isExpanded = expandId && expandedSubagents.value.has(expandId)
  if (expandId) {
    if (isExpanded) {
      for (const ln of fmtExpandedSubagentBlock(messages, expandId, expandedSubagents.value)) lines.push(ln)
    } else {
      for (const ln of fmtCollapsedSubagentBlock(messages, expandId)) lines.push(ln)
    }
  }
  return lines
}

// 切换思考块/子代理消息块/工具块的展开态
function toggleSubagentExpand(expandId: string) {
  const s = new Set(expandedSubagents.value)
  if (s.has(expandId)) s.delete(expandId)
  else s.add(expandId)
  expandedSubagents.value = s
}

// 长文本行点击 → 弹窗展示全文（VirtualLog 行高固定，长内容无法内联展开）
function openLogModal(content: string) {
  modalContent.value = content
}

const usageData = computed(() => {
  let turns = 0
  let totalTokens = 0
  let hasUsage = false
  for (const e of sessionEvents.value) {
    if (e.event_type !== 'step_finish' && e.event_type !== 'result') continue
    const d = e.data as any
    turns += Number(d.num_turns) || 0
    if (e.event_type !== 'step_finish') continue
    const usage = contextUsageOf({ usage: d.usage })
    if (usage && usage.tokens > 0) {
      totalTokens += usage.tokens
      hasUsage = true
    }
  }
  return { turns, totalTokens: hasUsage ? totalTokens : null }
})

type ContextPoint = { pct: number; over: boolean; tokens: number; window: number; input: number; output: number; cacheRead: number; cacheWrite: number }

function modelContextWindow(d: any): number {
  const modelUsage = d.modelUsage && typeof d.modelUsage === 'object' ? d.modelUsage : {}
  let win = 0
  for (const entry of Object.values(modelUsage)) {
    const cw = Number((entry as { contextWindow?: number } | undefined)?.contextWindow) || 0
    if (cw > win) win = cw
  }
  return win
}

// used 基数 = input + output + cache 读写：与分段条的各段口径一致，
// 否则各段宽度合计会超过 100%（Free space 对不上）。
function usageNumber(usage: any, ...keys: string[]): number {
  for (const key of keys) {
    const value = usage?.[key]
    if (typeof value === 'number' && Number.isFinite(value) && value >= 0) return value
  }
  return 0
}

// 取值键含 cache_write_input_tokens（部分事件对 cache_creation 的别名），
// 计入总量才能与 cacheWrite 分段同口径。
const CONTEXT_USAGE_KEYS = [
  'input_tokens', 'output_tokens', 'cache_creation_input_tokens',
  'cache_read_input_tokens', 'cache_write_input_tokens',
]

// 单一取源：总量与四段必须来自同一份 usage 快照——若总量在 context_usage 为
// 空对象时回退 usage 而分段不回退，会出现「已用非零、四段全 0」。
// context_usage 是当前窗口快照，usage 是累计计费数据，前者无可用读数时整体回退后者。
function contextUsageOf(data: any) {
  for (const usage of [data?.context_usage, data?.usage]) {
    if (!usage || typeof usage !== 'object') continue
    if (!CONTEXT_USAGE_KEYS.some(k => k in usage)) continue
    if (CONTEXT_USAGE_KEYS.some(k => k in usage && (typeof usage[k] !== 'number' || !Number.isFinite(usage[k]) || usage[k] < 0))) continue
    const input = usageNumber(usage, 'input_tokens')
    const output = usageNumber(usage, 'output_tokens')
    const cacheRead = usageNumber(usage, 'cache_read_input_tokens')
    const cacheWrite = usageNumber(usage, 'cache_creation_input_tokens', 'cache_write_input_tokens')
    return { input, output, cacheRead, cacheWrite, tokens: input + output + cacheRead + cacheWrite }
  }
  return null
}

function contextPoint(d: any, windowHint = 0): ContextPoint | null {
  const u = contextUsageOf(d)
  if (!u) return null
  const ctxWindow = Number(session.value?.context_window || modelContextWindow(d) || windowHint || 200000)
  const rawPct = u.tokens / ctxWindow * 100
  return { pct: Math.min(100, Math.round(rawPct)), over: rawPct > 100, tokens: u.tokens, window: ctxWindow, input: u.input, output: u.output, cacheRead: u.cacheRead, cacheWrite: u.cacheWrite }
}

// 按时间升序：context_usage 事件即时入列，step_finish 与历史 result 兼容读数；
// 同一 iteration 只保留最新读数——CLI 每条主会话 assistant 消息都发 context_usage，
// 不聚合的话长轮（多 tool 调用）的点数会随消息数线性增长，把 sparkline 挤爆。
// context_usage 不带 modelUsage，轮内读数沿用会话内最近一条上报窗口，与 loop 边界同分母。
const contextHistory = computed(() => {
  const byIter = new Map<number, ContextPoint & { iter: number; ts: string }>()
  const events = [...sessionEvents.value].sort((a, b) => (a.timestamp || '').localeCompare(b.timestamp || ''))
  let seen = 0
  let lastWindow = 0
  for (const e of events) {
    if (!['context_usage', 'step_finish', 'result', 'main_context'].includes(e.event_type)) continue
    const ownWindow = e.event_type === 'main_context' ? Number((e.data as any).max_tokens) : modelContextWindow(e.data)
    const point = e.event_type === 'main_context'
      ? (() => {
          const tokens = Number((e.data as any).current_tokens)
          const window = Number(session.value?.context_window || ownWindow || lastWindow || 200000)
          if (!Number.isFinite(tokens) || tokens < 0) return null
          const rawPct = tokens / window * 100
          return { pct: Math.min(100, Math.round(rawPct)), over: rawPct > 100, tokens, window,
            input: tokens, output: 0, cacheRead: 0, cacheWrite: 0 }
        })()
      : contextPoint(e.data, lastWindow)
    if (ownWindow) lastWindow = ownWindow
    if (!point) continue
    const iter = e.iteration || seen
    byIter.set(iter, { ...point, iter, ts: e.timestamp })
    seen += 1
  }
  return [...byIter.values()]
})

const currentContext = computed(() => contextHistory.value.at(-1) ?? null)

// 上下文分段：Input/Output/Cache 读写/剩余窗口，各段按同一窗口口径计算百分比。
// 分段条宽度分母取 max(窗口, 已用)：超窗时四段按占比充满整条、不被 overflow 裁掉，
// 正常时与行内百分比同口径。
const contextBreakdown = computed(() => {
  const total = currentContext.value?.window || 0
  const used = currentContext.value?.tokens || 0
  const pct = (value: number) => total > 0 ? Math.round((value / total) * 1000) / 10 : 0
  const scale = Math.max(total, used)
  const widthPct = (value: number) => scale > 0 ? Math.min((value / scale) * 100, 100) : 0
  return [
    { label: 'Input', tokens: currentContext.value?.input || 0, pct: pct(currentContext.value?.input || 0), widthPct: widthPct(currentContext.value?.input || 0), color: '#4d9fff' },
    { label: 'Output', tokens: currentContext.value?.output || 0, pct: pct(currentContext.value?.output || 0), widthPct: widthPct(currentContext.value?.output || 0), color: '#20a779' },
    { label: 'Cache read', tokens: currentContext.value?.cacheRead || 0, pct: pct(currentContext.value?.cacheRead || 0), widthPct: widthPct(currentContext.value?.cacheRead || 0), color: '#e65f2a' },
    { label: 'Cache write', tokens: currentContext.value?.cacheWrite || 0, pct: pct(currentContext.value?.cacheWrite || 0), widthPct: widthPct(currentContext.value?.cacheWrite || 0), color: '#d99500' },
    { label: 'Free space', tokens: Math.max(total - used, 0), pct: pct(Math.max(total - used, 0)), widthPct: widthPct(Math.max(total - used, 0)), color: 'var(--workflow-controller-free-space, #282828)' },
  ]
})

// 零宽段不渲染：min-width 会把 0 token 段画成可见色条，误读为非零。
const contextBarSegments = computed(() => contextBreakdown.value.filter((item) => item.widthPct > 0))

// 已 start 且尚未 stop 的子代理（progress 先于 start 到达时也计入）
const activeSubagents = computed(() => {
  const started = new Map<string, { agent_type: string; agent_id: string }>()
  for (const e of sessionEvents.value) {
    if (e.event_type !== 'subagent_start' && e.event_type !== 'subagent_progress' && e.event_type !== 'subagent_stop') continue
    const d = e.data as any
    const id = d.agent_id || ''
    if (e.event_type === 'subagent_start') started.set(id, { agent_type: d.agent_type || 'unknown', agent_id: id })
    else if (e.event_type === 'subagent_progress') { if (!started.has(id)) started.set(id, { agent_type: 'unknown', agent_id: id }) }
    else if (e.event_type === 'subagent_stop') started.delete(id)
  }
  return [...started.values()]
})

// 每个子代理最近一次上报的上下文用量
const subagentContexts = computed(() => {
  const latest = new Map<string, { tokens: number; window: number; pct: number }>()
  for (const e of sessionEvents.value) {
    if (e.event_type !== 'subagent_context') continue
    const d = e.data as any
    latest.set(String(d.agent_id), {
      tokens: Number(d.current_tokens) || 0,
      window: Number(d.max_tokens) || 0,
      pct: Number(d.percentage) || 0,
    })
  }
  return latest
})

const sessionState = computed(() => session.value?.state || 'idle')

// workflow 成员缺 run_id 时无法路由到 run 面，藏暂停按钮（后端守卫也会拒直通）；
// SSE 未连接时同样不开放控制
const showPause = computed(() => connected.value && sessionState.value === 'running'
  && (!isWorkflowMember.value || !!memberRunId.value))
const showResume = computed(() => sessionState.value !== 'running')
// 去掉路径尾部斜杠（根目录除外），用于同目录比较
function normalizeProjectDir(path: string | undefined) {
  if (!path) return ''
  return path.length > 1 ? path.replace(/[\\/]+$/, '') : path
}
// 同目录运行中的其他会话（双写者冲突预警）。同 run 成员除外——驱动自管
// 节点并发，兄弟成员同目录运行是正常形态
const sameDirRunningSessions = computed(() => {
  if (!session.value) return []
  const currentDir = normalizeProjectDir(session.value.project_dir)
  if (!currentDir) return []
  return sessions.value.filter(s => s.id !== session.value!.id
    && s.state === 'running'
    && s.run_id !== session.value!.run_id
    && normalizeProjectDir(s.project_dir) === currentDir)
})
// workflow 成员的「已完成」：loop_status=no 且 stop_reason 为自然结束原因。
// 已完成成员不可恢复，应去 Run 页续跑；普通会话不受此限制，自然结束后
// 仍可恢复继续同一 opencode 会话
const isMemberCompleted = computed(() => {
  const s = session.value
  if (!s) return false
  return s.loop_status === 'no'
    && ['evaluator_complete', 'reviewer_complete', 'max_iterations', 'iteration_gate_stop'].includes(s.stop_reason || '')
})
// workflow 成员恢复的拒绝原因预判（run 级 resume 准入的前端镜像；节点
// 验收态等运行期变化由后端 409 拒绝兜底，toast 透传 detail）
const resumeDisabledReason = computed(() => {
  if (memberRunPending.value) return '正在确认所属 Run…'
  if (!isWorkflowMember.value) return null
  if (isMemberCompleted.value) return '该会话已完成，无需恢复；请到 Run 页续跑'
  const runStatus = memberRun.value?.status
  if (runStatus === 'paused') return '所属 Run 已暂停，请先恢复整个 Run'
  if (runStatus && ['completed', 'failed', 'stopped'].includes(runStatus)) return '所属 Run 已结束，请到 Run 页重启续跑'
  if (session.value?.stop_reason !== 'user_pause') return '该成员由 Run 调度，请到 Run 页操作'
  if (sameDirRunningSessions.value.length) return '同目录已有运行中的会话，无法恢复'
  return null
})
// 秒 → 「1h 2m / 3m 4s / 5s」
function fmtDur(s: number) {
  if (s >= 3600) { const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60); return `${h}h ${m}m` }
  if (s >= 60) return `${Math.floor(s / 60)}m ${Math.floor(s % 60)}s`
  return `${Math.floor(s)}s`
}
// 大数缩写：1.2M / 3.4K
function fmtN(n: number) {
  if (n >= 1_000_000) return (n / 1_000_000).toFixed(1) + 'M'
  if (n >= 1_000) return (n / 1_000).toFixed(1) + 'K'
  return String(n)
}

function getLoopStatusDisplay(s: SessionInfo | undefined) {
  if (!s) return '空闲'
  if (s.state === 'running') return '运行中'
  if (s.loop_status === 'yes') return '空闲'
  if (s.loop_status === 'no') {
    const reason = s.stop_reason || ''
    if (reason === 'error' && s.error) return '错误'
    if (reason === 'timeout') return '错误'
    if (reason === 'user_pause') return '已暂停'
    if (reason === 'evaluator_complete' || reason === 'reviewer_complete') return '已完成'
    if (reason === 'max_iterations' || reason === 'iteration_gate_stop') return '已完成'
    return '空闲'
  }
  return '空闲'
}

// 自动/手动回复模式切换（会话级设置）
async function toggleReply() {
  const next = replyMode.value === 'auto' ? 'manual' : 'auto'
  try {
    const r = await fetch(`/api/v1/sessions/${sessionId.value}/reviewer-mode`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ mode: next }) })
    if (!r.ok) { toast.error(`回复模式切换失败: ${r.status}`); return }
    replyMode.value = next
    toast.info(next === 'manual' ? '手动回复模式' : '自动回复模式')
  } catch (e: any) { toast.error(`回复模式切换失败: ${e}`) }
}

// 保存 Reviewer 目标；成功后重拉会话详情，让快照追平
async function saveReviewerGoal() {
  if (!reviewerGoalUpdatable.value) return
  const snapshotAtRequest = reviewerTaskGoal.value
  reviewerGoalSaving.value = true
  try {
    const r = await fetch(`/api/v1/sessions/${sessionId.value}/reviewer-task-goal`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ task_goal: reviewerGoalDraft.value }) })
    const data = await r.json().catch(() => ({}))
    if (!r.ok) { toast.error(`Reviewer 目标更新失败: ${data.detail || r.status}`); return }
    // 往返期间快照没动：本端保存值优先到快照追平；快照已被其他端改动：直接以快照为准
    reviewerGoalSnapshotAtSave = snapshotAtRequest
    reviewerGoalSaved.value = reviewerTaskGoal.value === snapshotAtRequest ? data.task_goal : null
    reviewerGoalDraft.value = appliedReviewerGoal.value
    reviewerGoalDirty.value = false
    toast.success('Reviewer 目标已更新')
    fetchLocalSession()
  } catch (e: any) { toast.error(`Reviewer 目标更新失败: ${e}`) }
  finally { reviewerGoalSaving.value = false }
}

// 发送消息：成功清空输入框，失败回填
async function doInject() {
  if (sessionReviewerEnabled.value && replyMode.value === 'auto' && !showWaitingBanner.value) {
    toast.warning('请切换到手动回复模式再发送'); return
  }
  if (memberRunPending.value) {
    toast.warning('正在确认会话所属 Run，请稍候再发送'); return
  }
  if (!manualPrompt.value) return
  const text = manualPrompt.value
  manualPrompt.value = ''
  try {
    // 同目录已有其他 run 的运行中会话时，只入队不自动恢复（避免双写者冲突）。
    // 该 same-dir 仲裁信号仅对 run 成员生效：普通会话端点无 allow_resume 入参。
    const allowResume = sameDirRunningSessions.value.length === 0
    const resumed = await sendMessage(sessionId.value, text, memberRunRouteId.value, allowResume)
    toast.success('消息已发送')
    if (!resumed && session.value?.state === 'idle') {
      toast.warning(`消息已入队，但未自动恢复：${resumeDisabledReason.value || '会话暂不可恢复'}`)
    }
  } catch (e: any) {
    manualPrompt.value = text  // 失败回填：用户输入不随一次可重试的失败丢失
    toast.error(`错误: ${e}`); return
  }
}

// Enter 发送；输入法组字中的 Enter 不触发
function onInputEnter(e: KeyboardEvent) {
  if (e.isComposing) return
  doInject()
}

// 点击历史消息填入输入框，不自动发送
function fillFromHistory(prompt: string) {
  manualPrompt.value = prompt
}

// 暂停成员会话（workflow 成员经 run 面）
async function doPause() {
  try {
    await pause(sessionId.value, memberRunRouteId.value)
  } catch (e: any) {
    toast.error(`暂停失败: ${e?.message || e}`)
    return
  }
  toast.info('已暂停')
}
// 恢复成员会话（workflow 成员经 run 面）
async function doResume() {
  try {
    await resume(sessionId.value, memberRunRouteId.value)
  } catch (e: any) {
    toast.error(`恢复失败: ${e?.message || e}`)
    return
  }
  toast.info('已恢复')
}

// 返回仪表盘
function goBack() { router.push('/') }

// 自动模式下没有等待输入的近期事件、或会话未加载时禁用输入
function isInputDisabled(): boolean {
  if (!session.value) return true
  if (waitingForAutoReplyFallback.value) return false
  if (sessionReviewerEnabled.value && replyMode.value === 'auto') {
    const recentEvents = sessionEvents.value.slice(-10)
    const hasWaitingForInput = recentEvents.some(e => {
      const d = e.data as any
      return d.decision === 'waiting_for_input' || d.hook === 'pretool_hook_deny_manual'
    })
    if (!hasWaitingForInput) return true
  }
  if (session.value.state === 'idle') return false
  return false
}

// 占位文案与会话状态、回复模式、是否等待输入保持一致
function getInputPlaceholder(): string {
  if (!session.value) return ''
  if (waitingForAutoReplyFallback.value) return '回答模型问题...'
  if (session.value.state === 'idle') return '输入消息并按 Enter 发送...'
  if (session.value.state === 'running') {
    const recentEvents = sessionEvents.value.slice(-10)
    if (recentEvents.some(e => (e.data as any).decision === 'waiting_for_input')) return '回答模型问题...'
    if (recentEvents.some(e => { const d = e.data as any; return d.hook === 'pretool_hook_deny_manual' || d.hook === 'pretool_hook_llm' })) return '回答 CP 问题...'
    // 「请切换到手动回复」只对 auto 态成立：manual 态输入框可用（注入运行中
    // 会话），提示文案须与可用状态一致，否则自相矛盾。
    if (sessionReviewerEnabled.value && replyMode.value === 'auto') return '请切换到手动回复模式再发送消息'
    return '会话运行中，无 CP 门禁'
  }
  return '输入消息并按 Enter 发送...'
}
</script>

<template>
  <n-flex vertical class="session-detail-shell" style="height:100vh">
    <div style="flex:1;overflow:hidden;padding:16px 20px;display:flex;flex-direction:column;min-height:0" v-if="session">
      <!-- 会话头部 -->
      <n-flex align="center" :size="12" style="flex-shrink:0;margin-bottom:12px">
        <n-button @click="goBack" strong quaternary>←</n-button>
        <n-text strong size="large">{{ session.name }}</n-text>
        <n-tag
          size="small"
          :bordered="true"
          round
          :color="sessionState === 'running'
            ? { color: 'rgba(53,214,177,.14)', textColor: '#35d6b1', borderColor: 'rgba(53,214,177,.34)' }
            : { color: 'rgba(124,140,255,.14)', textColor: '#aab4ff', borderColor: 'rgba(124,140,255,.34)' }"
        >{{ getLoopStatusDisplay(session) }}
        </n-tag>
        <n-text v-if="session.error" type="error" style="font-size:12px;max-width:480px">
          {{ session.error }}
        </n-text>
        <!-- 所属 Run 徽章：workflow 成员进 run 面的唯一入口（状态色 + label，点击跳转） -->
        <n-tag
          v-if="isWorkflowMember && memberRunId"
          size="small"
          :bordered="false"
          round
          style="cursor:pointer"
          :color="{ color: runStatusColor(memberRun?.status || '') }"
          title="查看所属 Run"
          @click="router.push(`/run/${memberRunId}`)"
        >Run · {{ memberRun?.label || memberRunId }}</n-tag>
        <n-flex :size="6" style="margin-left:auto">
          <n-button v-if="showPause" quaternary size="medium" title="暂停" :disabled="!nativeSessionId || memberRunPending" @click="doPause">
            <template #icon>
              <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#8f8f8f" stroke-width="1.8">
                <circle cx="12" cy="12" r="11"/>
                <rect x="8" y="7" width="3" height="10" rx="1" fill="#8f8f8f" stroke="none"/>
                <rect x="13" y="7" width="3" height="10" rx="1" fill="#8f8f8f" stroke="none"/>
              </svg>
            </template>
          </n-button>
          <n-button v-if="showResume" quaternary size="medium" :disabled="!!resumeDisabledReason" :title="resumeDisabledReason || '恢复会话'" @click="doResume">
            <template #icon>
              <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#8f8f8f" stroke-width="1.8">
                <circle cx="12" cy="12" r="11"/>
                <path d="M9.5 7l9 5-9 5z" fill="#8f8f8f" stroke="none"/>
              </svg>
            </template>
          </n-button>
          <n-badge v-if="!connected" value="连接中" type="warning" />
          <n-popover trigger="click" placement="bottom-end" :width="460" :scrollable="true" style="max-height:70vh">
            <template #trigger>
              <n-button quaternary size="medium" :title="watchdogHasAlerts ? `${watchdogAlertCount} 条告警` : '告警'">
                <template #icon>
                  <svg width="20" height="20" viewBox="0 0 24 24" fill="none" :stroke="watchdogHasAlerts ? '#ed4831' : '#8f8f8f'" stroke-width="1.8">
                    <path d="M12 2L2 20h20L12 2z"/>
                    <line x1="12" y1="9" x2="12" y2="14" :stroke="watchdogHasAlerts ? '#ed4831' : '#8f8f8f'" stroke-width="2"/>
                    <circle cx="12" cy="17" r="1" :fill="watchdogHasAlerts ? '#ed4831' : '#8f8f8f'" stroke="none"/>
                  </svg>
                </template>
                <span v-if="watchdogHasAlerts" style="font-size:12px;color:#ed4831;margin-left:4px">{{ watchdogAlertCount }}</span>
              </n-button>
            </template>
            <WatchdogAlerts :session-events="sessionEvents" />
          </n-popover>
          <n-button quaternary size="medium" :title="sidebarCollapsed ? '展开侧栏' : '折叠侧栏'" @click="sidebarCollapsed = !sidebarCollapsed; ($event.currentTarget as HTMLElement).blur()">
            <template #icon>
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#8f8f8f" stroke-width="1.8">
                <rect x="3" y="4" width="18" height="16" rx="2"/>
                <line x1="12" y1="4" x2="12" y2="20"/>
                <rect v-if="!sidebarCollapsed" x="3" y="4" width="9" height="16" fill="#8f8f8f" opacity="0.2" rx="2"/>
              </svg>
            </template>
          </n-button>
        </n-flex>
      </n-flex>

      <div ref="panelsContainer" class="session-panels">
        <!-- 右侧面板：会话概览 -->
        <n-card
          v-show="!sidebarCollapsed"
          size="small"
          class="session-sidebar-card"
          :style="{ width: `${sidebarWidth}px` }"
          content-style="flex:1;overflow:hidden;padding:8px"
        >
          <div class="session-sidebar-body">
            <n-flex vertical :size="16">
              <!-- 会话统计：迭代/累计轮次/耗时/创建时间纵向四行 + 上下文分段 -->
              <n-card size="small" title="会话统计" :bordered="false" class="session-stat-card">
                <div class="session-meta-stats">
                  <div><span>迭代</span><strong>{{ session.current_iteration }}/{{ session.max_iterations }}</strong></div>
                  <div><span>累计轮次</span><strong>{{ usageData.turns }}</strong></div>
                  <div><span>累计用量</span><strong>{{ usageData.totalTokens === null ? '暂无累计用量' : `${fmtN(usageData.totalTokens)} tokens` }}</strong></div>
                  <div><span>耗时</span><strong>{{ fmtDur(session.elapsed_seconds) }}</strong></div>
                  <div><span>创建时间</span><strong>{{ formatLogTimestamp(session.created_at_iso) }}</strong></div>
                </div>
                <div class="session-stats-divider" />
                <div v-if="currentContext" class="context-breakdown">
                  <div class="context-breakdown-summary" title="已用 = Input + Output + Cache 读写">
                    <span class="context-breakdown-used context-pct">{{ currentContext.pct }}%</span>
                    <span class="context-breakdown-total">{{ fmtN(currentContext.tokens) }} / {{ fmtN(currentContext.window) }}</span>
                  </div>
                  <div class="context-breakdown-bar" role="img" :aria-label="`上下文已使用 ${currentContext.pct}%`">
                    <span v-for="item in contextBarSegments" :key="item.label" :style="{ width: `${item.widthPct}%`, background: item.color }" />
                  </div>
                  <div v-for="item in contextBreakdown" :key="item.label" class="context-breakdown-row">
                    <span class="context-breakdown-swatch" :style="{ background: item.color }" />
                    <span class="context-breakdown-label">{{ item.label }}</span>
                    <span class="context-breakdown-value">{{ fmtN(item.tokens) }}</span>
                    <span class="context-breakdown-pct">{{ item.pct.toFixed(1) }}%</span>
                  </div>
                  <div v-if="currentContext.over" class="context-over" title="实测用量超过当前窗口口径">⚠ 超窗</div>
                </div>
                <n-empty v-else description="上下文用量未知 — 等待模型上报" size="small" />
              </n-card>
              <n-card v-if="session.state === 'running' && activeSubagents.length" size="small" title="运行中子代理" :bordered="false" class="subagent-context-card">
                <template #header-extra><n-tag size="small" :bordered="false" type="info">{{ activeSubagents.length }} 个运行中</n-tag></template>
                <div class="subagent-context-list">
                  <div v-for="agent in activeSubagents" :key="agent.agent_id" class="subagent-context-item">
                    <div class="subagent-context-heading">
                      <div class="subagent-context-identity">
                        <n-tag size="small" type="success" :bordered="false">运行中</n-tag>
                        <strong>{{ agent.agent_type }}</strong>
                        <n-text depth="3" class="subagent-context-id" :title="agent.agent_id">{{ agent.agent_id.slice(0, 10) }}</n-text>
                      </div>
                      <strong v-if="subagentContexts.get(agent.agent_id)" class="subagent-context-percent">{{ subagentContexts.get(agent.agent_id)!.pct }}%</strong>
                      <n-text v-else depth="3">等待用量</n-text>
                    </div>
                    <template v-if="subagentContexts.get(agent.agent_id)">
                      <div class="subagent-context-metrics">
                        <n-progress type="line" :show-indicator="false" :height="5" :percentage="Math.min(subagentContexts.get(agent.agent_id)!.pct, 100)" />
                        <n-text depth="3" class="subagent-context-usage">{{ fmtN(subagentContexts.get(agent.agent_id)!.tokens) }} / {{ fmtN(subagentContexts.get(agent.agent_id)!.window) }} tokens</n-text>
                      </div>
                    </template>
                    <n-text v-else depth="3" class="subagent-context-usage">首次带用量的模型响应完成后更新</n-text>
                  </div>
                </div>
              </n-card>
              <n-card v-if="sessionReviewerEnabled" size="small" title="Reviewer 目标" :bordered="false" class="reviewer-goal-card">
                <n-input
                  v-model:value="reviewerGoalDraft"
                  type="textarea"
                  :autosize="{ minRows: 3, maxRows: 10 }"
                  placeholder="描述本会话的验收标准"
                  @update:value="reviewerGoalDirty = true"
                />
                <div class="reviewer-goal-footer">
                  <span class="reviewer-goal-hint">更新自下一次评审起生效</span>
                  <n-button size="small" type="primary" :disabled="!reviewerGoalUpdatable" @click="saveReviewerGoal">更新</n-button>
                </div>
              </n-card>
            </n-flex>
          </div>
        </n-card>
        <div
          v-show="!sidebarCollapsed"
          class="session-sidebar-resizer"
          :class="{ resizing: isResizingSidebar }"
          role="separator"
          aria-label="调整右侧面板宽度"
          aria-orientation="vertical"
          :aria-valuemin="SIDEBAR_MIN_WIDTH"
          :aria-valuemax="availableSidebarMax"
          :aria-valuenow="Math.round(sidebarWidth)"
          tabindex="0"
          @pointerdown="startSidebarResize"
          @pointermove="moveSidebarResize"
          @pointerup="finishSidebarResize"
          @pointercancel="finishSidebarResize"
          @lostpointercapture="finishSidebarResize"
          @keydown="resizeSidebarWithKeyboard"
        />
        <!-- 左侧：输出日志与消息输入 -->
        <n-card size="small" class="session-output-card" content-style="flex:1;overflow:hidden;display:flex;flex-direction:column;padding:8px;gap:8px">
          <!-- 输出日志 -->
          <n-flex vertical style="flex:1;min-height:0;overflow:hidden">
            <VirtualLog :lines="workerOutput" @toggle="toggleSubagentExpand" @open-modal="openLogModal" style="flex:1;min-height:0">
              等待事件...
            </VirtualLog>
          </n-flex>

          <!-- 长文本弹窗（user_message 等） -->
          <n-modal v-model:show="modalContentShow" preset="card" title="完整内容" style="max-width: 800px;">
            <pre class="log-modal-pre">{{ modalContent }}</pre>
          </n-modal>

          <!-- 等待输入提示 -->
          <n-alert v-if="showWaitingBanner" type="warning" :bordered="true">
            <template v-if="waitingForAutoReplyFallback">自动回复出错，请手动回复。</template>
            <template v-else-if="bannerKind === 'unanswered_question'">本轮结束时，模型的问题尚未回答，已转为等待人工回复。请在下方回复后继续。</template>
            <template v-else-if="bannerKind === 'question'"> 模型在等你回答问题 — 在下方输入框回复</template>
            <template v-else-if="bannerKind === 'manual'">📝 手动回复模式 — 在下方输入框输入指令继续</template>
          </n-alert>

          <!-- 输入框 -->
          <n-flex align="center" :size="8">
            <n-button v-if="sessionReviewerEnabled" size="small" :disabled="waitingForAutoReplyFallback" @click="toggleReply">
              回复: {{ replyMode === 'auto' ? '自动' : '手动' }}
            </n-button>
            <n-dropdown
              trigger="click"
              placement="top-start"
              :options="manualHistoryOptions"
              :disabled="manualHistoryOptions.length === 0"
              @select="(key: string) => fillFromHistory(key)"
            >
              <n-button size="small" quaternary :disabled="manualHistoryOptions.length === 0" title="历史回复">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                  <path d="M12 8v4l3 3"/><circle cx="12" cy="12" r="9"/>
                </svg>
              </n-button>
            </n-dropdown>
            <n-input
              v-model:value="manualPrompt"
              :placeholder="getInputPlaceholder()"
              :disabled="isInputDisabled()"
              @keydown.enter="onInputEnter"
              style="flex:1"
            />
            <n-button size="small" type="primary" :disabled="!manualPrompt || isInputDisabled() || memberRunPending" @click="doInject">发送</n-button>
          </n-flex>
        </n-card>
      </div>
    </div>

    <div v-else style="flex:1;overflow-y:auto;padding:20px">
      <n-spin v-if="sessionLoading" size="large" style="padding:80px 20px" />
      <n-empty v-else size="huge" description="会话未找到" style="padding:60px 20px">
        <template #extra>
          <n-button type="primary" @click="goBack">返回仪表盘</n-button>
        </template>
      </n-empty>
    </div>
  </n-flex>
</template>

<style scoped>
.session-detail-shell { background:var(--workflow-controller-body, #0b1020); color:var(--workflow-controller-text, #f8fafc); }
.session-detail-shell :deep(.n-card) { background:rgba(17,24,39,.82); border-color:rgba(148,163,184,.18); box-shadow:0 14px 36px rgba(2,6,23,.18); border-radius:14px; color:#e2e8f0; }
.session-detail-shell :deep(.n-card-header__main) { color:#f8fafc; }
.session-detail-shell :deep(.n-input) { background:#111827; color:#f8fafc; }
.session-detail-shell :deep(.n-input__textarea), .session-detail-shell :deep(.n-input__input-el) { color:#f8fafc; }
.session-detail-shell :deep([style*="#6f6f6f"]), .session-detail-shell :deep([style*="#8f8f8f"]) { color:#94a3b8 !important; }
.session-detail-shell :deep([style*="#e8e8e8"]), .session-detail-shell :deep([style*="#e5e5e5"]) { border-color:rgba(148,163,184,.18) !important; }
.session-panels {
  display: flex;
  flex: 1;
  min-height: 0;
  overflow: hidden;
}

.session-sidebar-card {
  flex-shrink: 0;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  order: 3;
}

/* 详情内容采用「对话在左、概览在右」的工作台顺序。 */
.session-sidebar-body {
  height: 100%;
  overflow-y: auto;
}

.session-sidebar-resizer {
  position: relative;
  flex: 0 0 16px;
  width: 16px;
  cursor: col-resize;
  touch-action: none;
  outline: none;
  order: 2;
}

.session-sidebar-resizer::before {
  content: '';
  position: absolute;
  top: 50%;
  left: 50%;
  width: 3px;
  height: 40px;
  border-radius: 2px;
  background: rgba(148,163,184,.55);
  transform: translate(-50%, -50%);
  transition: height 0.15s ease, background-color 0.15s ease;
}

.session-sidebar-resizer:hover::before,
.session-sidebar-resizer:focus-visible::before,
.session-sidebar-resizer.resizing::before {
  height: 64px;
  background: #8b9cff;
}

.session-output-card {
  order: 1;
  flex: 1;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}

.context-pct { font-size: 36px; font-weight: 700; color: #35d6b1; font-family: 'JetBrains Mono', monospace }
.context-over { display: block; font-size: 12px; color: #ef4444; font-weight: 500 }
.context-breakdown { padding: 2px 0; color:#cbd5e1; }
.context-breakdown-summary { display:flex; align-items:baseline; justify-content:space-between; gap:12px; margin-bottom:10px; }
.context-breakdown-used { color:#f8fafc; font-size:18px; }
.context-breakdown .context-pct { margin:0; color:#f8fafc; font-size:18px; font-family:inherit; }
.context-breakdown-total { color:#94a3b8; font-size:13px; }
.context-breakdown-bar { display:flex; width:100%; height:8px; overflow:hidden; margin-bottom:14px; border-radius:4px; background:var(--workflow-controller-hover); }
.context-breakdown-bar span { height:100%; }
.context-breakdown-row { display:grid; grid-template-columns:14px minmax(0,1fr) auto auto; align-items:center; gap:8px; min-height:28px; font-size:12px; }
.context-breakdown-swatch { width:12px; height:12px; border-radius:3px; }
.context-breakdown-label { overflow:hidden; color:#cbd5e1; text-overflow:ellipsis; white-space:nowrap; }
.context-breakdown-value { color:#94a3b8; font-variant-numeric:tabular-nums; }
.context-breakdown-pct { min-width:38px; color:#f8fafc; text-align:right; font-variant-numeric:tabular-nums; }
.session-stats-divider { height:1px; margin:14px 0 10px; background:rgba(148,163,184,.14); }
.session-meta-stats { display:flex; flex-direction:column; gap:8px; }
.session-meta-stats div { display:flex; align-items:center; justify-content:space-between; gap:12px; min-width:0; }
.session-meta-stats span { color:#94a3b8; font-size:11px; }
.session-meta-stats strong { overflow:hidden; color:#f8fafc; font-size:13px; font-weight:500; text-overflow:ellipsis; white-space:nowrap; }
.session-stat-card, .reviewer-goal-card { border:1px solid rgba(148,163,184,.18) !important; border-radius:12px; }
.reviewer-goal-footer { display:flex; align-items:center; justify-content:space-between; gap:8px; margin-top:8px; }
.reviewer-goal-hint { color:#94a3b8; font-size:11px; }
.subagent-context-card { border:1px solid rgba(148,163,184,.18) !important; border-radius:12px; }
.subagent-context-list { display:grid; gap:8px; }
.subagent-context-item { padding:10px 12px; border:1px solid rgba(148,163,184,.16); border-radius:10px; background:rgba(148,163,184,.045); }
.subagent-context-heading, .subagent-context-identity { display:flex; align-items:center; gap:6px; min-width:0; }
.subagent-context-heading { justify-content:space-between; margin-bottom:8px; }
.subagent-context-identity strong { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.subagent-context-id { font-size:11px; flex:none; }
.subagent-context-percent { font-variant-numeric:tabular-nums; }
.subagent-context-metrics { display:flex; align-items:center; justify-content:flex-end; gap:10px; }
.subagent-context-metrics .n-progress { width:88px; flex:none; }
.subagent-context-usage { font-size:11px; text-align:right; }
.log-modal-pre { margin: 0; white-space: pre-wrap; word-break: break-word; font-size: 12px; color: var(--workflow-controller-text, #cbd5e1); max-height: 60vh; overflow: auto; font-family: 'JetBrains Mono', monospace }

/* VirtualLog line type classes */
:deep(.cls-iter) { color: #aab4ff; font-weight: 600; background: rgba(124,140,255,.14); display: block }
:deep(.cls-tool) { color: #aab4ff; }
:deep(.cls-result) { color: #94a3b8; }
:deep(.cls-thinking) { color: #94a3b8; font-style: normal; }
:deep(.cls-thinking-active) { color: #f8fafc; }
:deep(.vlog-line.cls-thinking.vlog-clickable:hover) { background: transparent; color: #f8fafc; }
:deep(.vlog-flow-line.cls-thinking:hover) { background: transparent; }
:deep(.cls-user) { color: #f8fafc; font-weight: 600; }
:deep(.vlog-line.cls-user.vlog-clickable:hover) { background: rgba(124,140,255,.12); }
/* 可点击预览行（user/assistant 超长单行、孤立/内嵌 result/error）深色 hover：
   覆盖 VirtualLog 内置的浅色默认值，flow 与虚拟滚动两路径同口径。 */
:deep(.vlog-flow-line.cls-user.vlog-clickable:hover),
:deep(.vlog-line.cls-result.vlog-clickable:hover),
:deep(.vlog-flow-line.cls-result.vlog-clickable:hover),
:deep(.vlog-line.cls-error.vlog-clickable:hover),
:deep(.vlog-flow-line.cls-error.vlog-clickable:hover) { background: rgba(124,140,255,.12); }
:deep(.cls-subagent) { color: #a753ae; font-weight: 500; }
:deep(.cls-error) { color: #ed4831; font-weight: 600; }
:deep(.cls-system) { color: #94a3b8; }
:deep(.cls-separator) { color: #475569; }
:deep(.cls-hook-stop) { color: #aab4ff; font-weight: 500; }
:deep(.cls-hook-auq) { color: #f4b860; font-weight: 500; }
:deep(.cls-hook-eval) { color: #35d6b1; font-weight: 500; }
:deep(.vlog-line.cls-tool), :deep(.vlog-line.cls-result) { padding-left:8px; padding-right:8px; background:#111827; }
</style>
