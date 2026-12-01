// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import { request } from 'node:http'
import { createHash } from 'node:crypto'
import { hostname } from 'node:os'
import { dshHome } from '../ssh/paths.js'
import { exchangeRemoteCookie } from '../ssh/web-guest.js'
import { describeProviders, frames, maxCalls, modelRequest, path, protocol, registeredCustomProviders, send } from './wire.mjs'

const desktopId = () => createHash('sha256').update(hostname() + '\0' + dshHome()).digest('hex').slice(0, 20)
const safeFailure = { type: 'finish', reason: { kind: 'error', failure: { code: 'LOCAL_MODEL_ERROR', message: '本机自定义模型请求失败，请检查本机模型配置与 SSH 连接。' } } }

function openChannel(base, cookie, signal) {
  return new Promise((resolve, reject) => {
    const opening = request(new URL(path, base), { agent: false, signal, headers: { cookie, connection: 'Upgrade', upgrade: protocol } })
    opening.on('error', reject)
    opening.on('response', response => { response.destroy(); reject(new Error('远端工作台未启用本机模型转发。')) })
    opening.on('upgrade', (response, socket, head) => {
      if (response.statusCode !== 101 || response.headers.upgrade !== protocol || signal.aborted) {
        socket.destroy(); reject(new Error('远端模型连接未建立。')); return
      }
      if (head.length) socket.unshift(head)
      resolve(socket)
    })
    opening.end()
  })
}

/** The desktop connects out through the same manager-owned loopback forward as the workbench. */
export async function connectLocalModels({ llm, localPort, token, signal, clientId = desktopId(), onCatalogChange }) {
  if (!Number.isInteger(localPort) || localPort < 1 || localPort > 65535 || !token) throw new Error('无可用的模型转发隧道。')
  const life = new AbortController()
  const active = AbortSignal.any([signal, life.signal])
  const startup = AbortSignal.any([active, AbortSignal.timeout(15000)])
  const base = new URL('http://127.0.0.1:' + localPort)
  const cookie = await exchangeRemoteCookie(base, token, startup)

  const approved = new Set(registeredCustomProviders(llm).map(item => item.provider))
  let groups = await describeProviders(llm, startup, approved)
  if (!groups.length) throw new Error('没有可转发的自定义模型。')
  startup.throwIfAborted()
  const socket = await openChannel(base, cookie, startup)
  const destroy = () => socket.destroy()
  active.addEventListener('abort', destroy, { once: true })
  startup.addEventListener('abort', destroy, { once: true })
  socket.once('error', () => life.abort())
  socket.once('close', () => life.abort())
  const calls = new Map()
  let removeWatch, revision = 0
  async function run(frame) {
    const job = new AbortController()
    calls.set(frame.id, job)
    const callSignal = AbortSignal.any([active, job.signal])
    try {
      const group = groups.find(item => item.provider === frame.route)
      if (!group?.models.some(item => item.id === frame.model) || !registeredCustomProviders(llm).some(item => item.provider === group.provider)) throw new Error('未授权的模型')
      const options = modelRequest(frame.options, group.provider, frame.model)
      for await (const chunk of llm.stream({ ...options, signal: callSignal })) {
        const failed = chunk.type === 'finish' && chunk.reason.kind === 'error'
        await send(socket, { id: frame.id, chunk: failed ? safeFailure : chunk }, callSignal)
      }
    } catch {
      if (!callSignal.aborted) await send(socket, { id: frame.id, chunk: safeFailure }, callSignal)
    } finally {
      calls.delete(frame.id)
      if (!callSignal.aborted) await send(socket, { id: frame.id, end: true }, callSignal)
    }
  }
  try {
    await send(socket, { op: 'catalog', clientId, groups }, startup)
    const incoming = frames(socket)
    if ((await incoming.next()).value?.op !== 'ready') throw new Error('远端工作台未注册本机模型。')
    startup.removeEventListener('abort', destroy)
    removeWatch = onCatalogChange?.(async () => {
      const generation = ++revision
      try {
        const next = await describeProviders(llm, active, approved)
        if (generation !== revision || active.aborted) return
        groups = next
        await send(socket, { op: 'catalog', clientId, groups }, active)
      } catch { if (!active.aborted) life.abort() }
    })
    const completion = (async () => {
      try {
        for await (const frame of incoming) {
          if (!Number.isSafeInteger(frame.id)) throw new Error('无效模型请求')
          if (frame.op === 'cancel') { calls.get(frame.id)?.abort(); continue }
          if (frame.op !== 'request' || calls.has(frame.id) || calls.size >= maxCalls) throw new Error('无效模型请求')
          void run(frame).catch(() => life.abort())
        }
      } finally { life.abort(); removeWatch?.(); socket.destroy() }
    })()
    completion.catch(() => {})
    return { close: () => life.abort(), completion }
  } catch (error) { startup.removeEventListener('abort', destroy); life.abort(); socket.destroy(); throw error }
}
