// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { Terminal } from '@xterm/xterm'
import '@xterm/xterm/css/xterm.css'
import type { InitializationSnapshot } from '../contracts/initialization-contract.ts'
import { terminalRequest, type TerminalTask, type WorkflowInitialization } from './workflow-initialization.ts'

export function InitializationPanel({ initialization }: { initialization: WorkflowInitialization }) {
  const task = useSyncExternalStore(initialization.subscribe, initialization.getSnapshot)
  return task ? <TerminalPanel task={task} /> : null
}

function TerminalPanel({ task }: { task: TerminalTask }) {
  const element = useRef<HTMLDivElement>(null)
  const [error, setError] = useState(''), [cancelling, setCancelling] = useState(false)
  const cancel = useRef<() => void>()
  useEffect(() => {
    const host = element.current!
    const terminal = new Terminal({ cols: 86, rows: 20, fontSize: 14, fontFamily: 'Consolas, monospace',
      scrollback: 1500, disableStdin: true, cursorBlink: true, theme: { background: '#181818', foreground: '#e5e5e5' } })
    terminal.open(host)
    let closed = false, stopping = false, interactive = false, offset = 0, sequence = 0
    let timer: ReturnType<typeof setTimeout>, queue = Promise.resolve()
    let size: { cols: number; rows: number } | undefined
    const fit = () => {
      const screen = host.querySelector('.xterm-screen')?.getBoundingClientRect()
      if (!screen?.width || !screen.height || !host.clientWidth || !host.clientHeight) return
      const cols = Math.max(2, Math.min(500, Math.floor((host.clientWidth - 16) / (screen.width / terminal.cols))))
      const rows = Math.max(2, Math.min(200, Math.floor(host.clientHeight / (screen.height / terminal.rows))))
      if (cols !== terminal.cols || rows !== terminal.rows) terminal.resize(cols, rows)
      size = { cols, rows }
    }
    const observer = typeof ResizeObserver === 'function' ? new ResizeObserver(fit) : undefined
    observer?.observe(host); fit()
    const update = (value: InitializationSnapshot) => {
      if (closed) return
      if (value.offset > offset) { terminal.reset(); terminal.writeln('[较早的输出已省略]') }
      if (value.nextOffset > offset) terminal.write(value.output.slice(Math.max(0, offset - value.offset)))
      offset = Math.max(offset, value.nextOffset)
      sequence = Math.max(sequence, value.inputSequence)
      if (value.phase === 'ready') { task.finish(value.result); return }
      if (value.phase === 'error') {
        task.fail(stopping && value.message === '初始化已取消。' ? new DOMException(value.message, 'AbortError') : new Error(value.message || '工作流初始化失败。'))
        return
      }
      const writable = value.interactive && !stopping
      terminal.options.disableStdin = !writable
      if (writable && !interactive) terminal.focus()
      interactive = writable
    }
    void task.started.then(job => {
      if (closed) return
      const poll = async () => {
        try {
          const value = await terminalRequest(task.endpoint, { action: 'initialization-status', jobId: job.jobId, offset, ...size })
          if (closed) return
          setError(''); update(value)
          if (value.phase !== 'running') return
        } catch (reason) { if (!closed) setError((reason as Error).message) }
        if (!closed) timer = setTimeout(poll, 350)
      }
      update(job)
      if (job.phase === 'running') timer = setTimeout(poll, 150)
    }).catch(() => { /* The owner returns start errors to the form. */ })
    cancel.current = async () => {
      if (stopping) return
      stopping = true; interactive = false; terminal.options.disableStdin = true; setCancelling(true)
      try {
        const job = await task.started
        if (!closed) update(await terminalRequest(task.endpoint, { action: 'cancel-initialization', jobId: job.jobId, offset }))
      } catch (reason) { if (!closed) { stopping = false; setCancelling(false); setError((reason as Error).message) } }
    }
    const input = terminal.onData(data => {
      if (!interactive) return
      queue = queue.then(async () => {
        const job = await task.started
        for (let start = 0; !closed && !stopping && start < data.length; start += 4096) {
          const next = sequence + 1
          const body = { action: 'initialization-input', jobId: job.jobId, sequence: next, data: data.slice(start, start + 4096) } as const
          try { await terminalRequest(task.endpoint, body) } catch { await terminalRequest(task.endpoint, body) }
          sequence = Math.max(sequence, next)
        }
      }).catch(reason => { if (!closed) setError('终端输入未确认，请检查连接。' + reason.message) })
    })
    return () => { closed = true; clearTimeout(timer); observer?.disconnect(); input.dispose(); terminal.dispose(); cancel.current = undefined }
  }, [task])
  return <main className="cb-initialization" aria-label="工作流初始化">
    <header><h2>{task.operation.action === 'switch-workflow' ? '切换工作流' : '安装工作流'}</h2>
      <button type="button" disabled={cancelling} onClick={() => cancel.current?.()}>{cancelling ? '正在取消…' : '取消初始化'}</button></header>
    <div ref={element} className="cb-initialization-terminal" aria-label="初始化交互终端" onKeyDown={event => event.stopPropagation()} />
    {error && <p role="alert">{error}</p>}
  </main>
}
