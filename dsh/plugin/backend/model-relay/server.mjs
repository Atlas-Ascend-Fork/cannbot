// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import { frames, maxCalls, protocol, send } from './wire.mjs'
export { path as modelRelayPath } from './wire.mjs'

/** Use the same physical-connection admission and lifecycle as the native DSH gateway. */
export function createRelayHandler(llm, LlmAdapter, connection, shutdown) {
  return async (req, socket, head, peer) => {
    if (req.method !== 'GET' || req.headers.upgrade !== protocol || req.headers.origin) {
      socket.end('HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n'); return
    }
    // DSH 0.4 authenticates upgrade routes before dispatch and owns the Peer.
    // Older hosts require this handler to acquire and release the socket claim.
    const claim = peer ? undefined : connection.admitConnection?.(req)
    if (claim?.rejection) { socket.end('HTTP/1.1 ' + claim.rejection + ' Rejected\r\nConnection: close\r\n\r\n'); return }
    const ownerPeer = peer ?? claim?.peer
    if (ownerPeer?.principal?.kind !== 'owner' || !ownerPeer.signal || ownerPeer.signal.aborted) {
      socket.end('HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n')
      await claim?.release()
      return
    }
    const life = new AbortController()
    const signal = AbortSignal.any([shutdown, life.signal, ownerPeer.signal])
    const jobs = new Map()
    let routes = new Map(), registration, owner, sequence = 0
    const cancel = () => life.abort()
    const stop = () => socket.destroy()
    const first = setTimeout(cancel, 15000)
    socket.once('error', cancel); socket.once('close', cancel)
    signal.addEventListener('abort', stop, { once: true })
    const adapter = new class extends LlmAdapter {
      providerInfo(route) { return { id: route, name: routes.get(route).name + '（本机）' } }
      async listModels(route) { return routes.get(route).models.map(model => ({ ...model, provider: route })) }
      async resolveModel(route, id) {
        const model = routes.get(route)?.models.find(item => item.id === id)
        if (!model) throw new Error('该本机模型已不可用。')
        return { ...model, provider: route }
      }
      async *stream(options) {
        const group = routes.get(options.provider)
        if (!group || jobs.size >= maxCalls) throw new Error('本机模型未连接或正忙。')
        const call = options.signal ? AbortSignal.any([options.signal, signal]) : signal
        call.throwIfAborted()
        const id = ++sequence
        const stream = new TransformStream()
        const writer = stream.writable.getWriter()
        const abort = () => { void writer.abort(new Error('本机模型连接已结束。')).catch(() => {}) }
        call.addEventListener('abort', abort, { once: true })
        jobs.set(id, writer)
        try {
          const messages = options.messages.map(message => message.role === 'assistant' && message.source?.provider === options.provider
            ? { ...message, source: { ...message.source, provider: group.provider } } : message)
          const { signal: _signal, sessionId: _session, ...modelOptions } = options
          await send(socket, { op: 'request', id, route: group.provider, model: options.model, options: { ...modelOptions, messages } }, call)
          yield* stream.readable
        } finally {
          call.removeEventListener('abort', abort)
          if (jobs.delete(id) && !signal.aborted) await send(socket, { op: 'cancel', id }, signal)
          abort()
        }
      }
    }()
    try {
      signal.throwIfAborted()
      socket.write('HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: ' + protocol + '\r\n\r\n')
      if (head.length) socket.unshift(head)
      for await (const frame of frames(socket)) {
        if (frame.op === 'catalog') {
          if (!/^[a-f0-9]{20}$/.test(frame.clientId) || (owner && owner !== frame.clientId) || !Array.isArray(frame.groups)) throw new Error('无效的模型目录')
          const firstCatalog = !owner
          owner = frame.clientId
          const updated = new Map()
          for (const group of frame.groups) {
            if (typeof group.provider !== 'string' || !group.provider || typeof group.name !== 'string' || !Array.isArray(group.models)) throw new Error('无效的提供方')
            updated.set('cannbot-local-' + owner + '-' + group.provider, group)
          }
          routes = updated
          if (registration) registration.replace([...routes.keys()])
          else if (routes.size) registration = llm.registerAdapter([...routes.keys()], adapter)
          if (firstCatalog) { clearTimeout(first); await send(socket, { op: 'ready' }, signal) }
          continue
        }
        if (!owner) throw new Error('缺少模型目录')
        const writer = jobs.get(frame.id)
        if (!writer) continue // A late chunk may race with a cancelled call.
        if (frame.end) { jobs.delete(frame.id); await writer.close().catch(() => {}) }
        else if (frame.chunk?.type) await writer.write(frame.chunk).catch(() => {})
        else throw new Error('无效的模型响应')
      }
    } catch { /* A malformed or interrupted channel is discarded as a unit. */ }
    finally {
      clearTimeout(first); registration?.(); life.abort()
      socket.removeListener('error', cancel); socket.removeListener('close', cancel)
      signal.removeEventListener('abort', stop)
      socket.destroy()
      await claim?.release()
    }
  }
}
