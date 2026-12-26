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
import { computed } from 'vue'
import { NEmpty, NTag, NTimeline, NTimelineItem } from 'naive-ui'
import type { ClaudeEvent } from '../../types/api'
import { collectWatchdogAlerts, type WatchdogAlert } from '../../utils/watchdogAlerts'

const props = defineProps<{
  /** SSE + 历史回放合并后该 session 的全部事件 */
  sessionEvents: ClaudeEvent[]
}>()

const alerts = computed(() => collectWatchdogAlerts(props.sessionEvents))

const alertCount = computed(() => alerts.value.length)

const severityTag = (s: WatchdogAlert['severity']) => {
  if (s === 'error') return { type: 'error' as const, text: 'ERROR' }
  if (s === 'warning') return { type: 'warning' as const, text: 'WARNING' }
  return { type: 'info' as const, text: 'INFO' }
}

const timelineType = (s: WatchdogAlert['severity']): 'error' | 'warning' | 'info' =>
  s === 'error' ? 'error' : s === 'warning' ? 'warning' : 'info'

function fmtDuration(sec?: number): string {
  if (!sec) return ''
  if (sec < 60) return `${sec}s`
  const m = Math.floor(sec / 60)
  const s = sec % 60
  return s ? `${m}m${s}s` : `${m}m`
}

function fmtTime(ts?: string): string {
  if (!ts) return ''
  try {
    const d = new Date(ts)
    return d.toLocaleString('zh-CN', { hour12: false })
  } catch {
    return ts
  }
}
</script>

<template>
  <div class="watchdog-alerts" style="padding:8px;display:flex;flex-direction:column;max-height:60vh">
    <div v-if="alertCount > 0" style="font-size:13px;font-weight:500;margin-bottom:8px;color:var(--workflow-controller-text, #3a3a3a);flex-shrink:0">
      <span>共 {{ alertCount }} 条告警</span>
    </div>
    <n-empty v-if="!alerts.length" description="暂无告警" size="small" />
    <div v-else style="overflow-y:auto;flex:1;min-height:0;padding-right:4px">
      <n-timeline>
        <n-timeline-item
          v-for="a in alerts"
          :key="a.alert_id"
          :type="timelineType(a.severity)"
        >
          <template #header>
            <n-tag size="small" :type="severityTag(a.severity).type" style="margin-right:6px">
              {{ severityTag(a.severity).text }}
            </n-tag>
            <span style="font-weight:500">{{ a.rule }}</span>
            <span v-if="a.agent_type" style="margin-left:8px;color:var(--workflow-controller-text-muted, #6f6f6f);font-size:12px">
              · {{ a.agent_type }}
            </span>
          </template>
          <!-- 告警正文 -->
          <div style="font-size:13px;color:var(--workflow-controller-text, #3a3a3a);margin-top:6px;line-height:1.5">
            {{ a.message }}
          </div>
          <!-- 规则专属指标卡 -->
          <!-- subagent_timeout: 已运行 vs 阈值 -->
          <div v-if="a.rule === 'subagent_timeout' && (a.elapsed_seconds || a.threshold_seconds)" style="margin-top:8px;display:flex;gap:0;border:1px solid var(--workflow-controller-border, #e8e8e8);border-radius:6px;overflow:hidden">
            <div style="flex:1;padding:6px 10px;background:var(--workflow-controller-surface, #fafafa)">
              <div style="font-size:11px;color:var(--workflow-controller-text-muted, #9a9a9a);margin-bottom:2px">已运行</div>
              <div style="font-size:16px;font-weight:600;color:#ed4831">{{ fmtDuration(a.elapsed_seconds) }}</div>
            </div>
            <div style="width:1px;background:var(--workflow-controller-border, #e8e8e8)" />
            <div style="flex:1;padding:6px 10px;background:var(--workflow-controller-surface, #fafafa)">
              <div style="font-size:11px;color:var(--workflow-controller-text-muted, #9a9a9a);margin-bottom:2px">阈值</div>
              <div style="font-size:16px;font-weight:600;color:var(--workflow-controller-text-muted, #6f6f6f)">{{ fmtDuration(a.threshold_seconds) }}</div>
            </div>
          </div>
          <!-- file_stall: 连续未变化次数 + 文件路径 -->
          <div v-if="a.rule === 'file_stall' && a.stall_count" style="margin-top:8px;display:flex;gap:0;border:1px solid var(--workflow-controller-border, #e8e8e8);border-radius:6px;overflow:hidden">
            <div style="flex:1;padding:6px 10px;background:var(--workflow-controller-surface, #fafafa)">
              <div style="font-size:11px;color:var(--workflow-controller-text-muted, #9a9a9a);margin-bottom:2px">连续未变化</div>
              <div style="font-size:16px;font-weight:600;color:#ed4831">{{ a.stall_count }} 次</div>
            </div>
            <div style="width:1px;background:var(--workflow-controller-border, #e8e8e8)" />
            <div style="flex:2;padding:6px 10px;background:var(--workflow-controller-surface, #fafafa);overflow:hidden">
              <div style="font-size:11px;color:var(--workflow-controller-text-muted, #9a9a9a);margin-bottom:2px">追踪文件</div>
              <div style="font-size:13px;font-weight:500;color:var(--workflow-controller-text-muted, #6f6f6f);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">{{ a.file_path }}</div>
            </div>
          </div>
          <!-- keyword_detected: 文件路径 + 关键词 -->
          <div v-if="a.rule === 'keyword_detected' && a.keyword" style="margin-top:8px;display:flex;gap:0;border:1px solid var(--workflow-controller-border, #e8e8e8);border-radius:6px;overflow:hidden">
            <div style="flex:1;padding:6px 10px;background:var(--workflow-controller-surface, #fafafa)">
              <div style="font-size:11px;color:var(--workflow-controller-text-muted, #9a9a9a);margin-bottom:2px">关键词</div>
              <div style="font-size:15px;font-weight:600;color:#ed4831">{{ a.keyword }}</div>
            </div>
            <div style="width:1px;background:var(--workflow-controller-border, #e8e8e8)" />
            <div style="flex:2;padding:6px 10px;background:var(--workflow-controller-surface, #fafafa);overflow:hidden">
              <div style="font-size:11px;color:var(--workflow-controller-text-muted, #9a9a9a);margin-bottom:2px">检测文件</div>
              <div style="font-size:13px;font-weight:500;color:var(--workflow-controller-text-muted, #6f6f6f);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">{{ a.file_path }}</div>
            </div>
          </div>
          <!-- 时间信息 -->
          <div style="margin-top:6px;font-size:11px;color:var(--workflow-controller-text-muted, #9a9a9a);display:flex;flex-direction:column;gap:2px">
            <div v-if="a.started_at" style="display:flex;align-items:center;gap:4px">
              <span style="width:56px">启动时间</span>
              <span style="color:var(--workflow-controller-text-muted, #6f6f6f)">{{ fmtTime(a.started_at) }}</span>
            </div>
            <div style="display:flex;align-items:center;gap:4px">
              <span style="width:56px">告警时间</span>
              <span style="color:var(--workflow-controller-text-muted, #6f6f6f)">{{ fmtTime(a.timestamp) }}</span>
            </div>
          </div>
        </n-timeline-item>
      </n-timeline>
    </div>
  </div>
</template>
