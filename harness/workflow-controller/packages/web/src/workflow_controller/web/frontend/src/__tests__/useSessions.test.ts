// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import { afterEach, describe, expect, it, vi } from 'vitest'
import { useSessions } from '../composables/useSessions'

describe('session control API routing', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('uses the Run member endpoint when a workflow run owns the session', async () => {
    const fetchMock = vi.fn(async () => ({ ok: true }))
    vi.stubGlobal('fetch', fetchMock)
    const sessions = useSessions()
    await sessions.pause('session-1', 'run-1')
    await sessions.resume('session-1', 'run-1')
    expect(fetchMock).toHaveBeenNthCalledWith(1,
      '/api/v1/runs/run-1/sessions/session-1/pause', { method: 'POST' })
    expect(fetchMock).toHaveBeenNthCalledWith(2,
      '/api/v1/runs/run-1/sessions/session-1/resume', { method: 'POST' })
  })

  it('keeps ordinary sessions on the session API', async () => {
    const fetchMock = vi.fn(async () => ({ ok: true }))
    vi.stubGlobal('fetch', fetchMock)
    await useSessions().pause('session-2')
    await useSessions().resume('session-2')
    expect(fetchMock).toHaveBeenCalledWith('/api/v1/sessions/session-2/pause', { method: 'POST' })
    expect(fetchMock).toHaveBeenCalledWith('/api/v1/sessions/session-2/resume', { method: 'POST' })
  })

  it('rejects an ordinary session pause when the server responds with an error', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({
      ok: false, status: 409, json: async () => ({ detail: 'session 已停止' }),
    })))
    await expect(useSessions().pause('session-2')).rejects.toThrow('session 已停止')
  })

  it('reports HTTP status when an ordinary session pause error has no JSON body', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({
      ok: false, status: 500, json: async () => { throw new Error('invalid JSON') },
    })))
    await expect(useSessions().pause('session-2')).rejects.toThrow('HTTP 500')
  })

  it('sends and resumes through one Run member request', async () => {
    const fetchMock = vi.fn(async () => ({ ok: true, json: async () => ({ resumed: true }) }))
    vi.stubGlobal('fetch', fetchMock)
    expect(await useSessions().sendMessage('session-1', 'hello', 'run-1')).toBe(true)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/v1/runs/run-1/sessions/session-1/send',
      expect.objectContaining({ method: 'POST', body: JSON.stringify({ prompt: 'hello', allow_resume: true }) }),
    )
  })

  it('forwards a false allow_resume signal for same-directory conflicts', async () => {
    const fetchMock = vi.fn(async () => ({ ok: true, json: async () => ({ resumed: false }) }))
    vi.stubGlobal('fetch', fetchMock)
    expect(await useSessions().sendMessage('session-1', 'hello', 'run-1', false)).toBe(false)
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/v1/runs/run-1/sessions/session-1/send',
      expect.objectContaining({ method: 'POST', body: JSON.stringify({ prompt: 'hello', allow_resume: false }) }),
    )
  })

  it('sends ordinary session text through one Session request', async () => {
    const fetchMock = vi.fn(async () => ({ ok: true, json: async () => ({ resumed: false }) }))
    vi.stubGlobal('fetch', fetchMock)
    expect(await useSessions().sendMessage('session-2', 'hello')).toBe(false)
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/v1/sessions/session-2/send',
      expect.objectContaining({ body: JSON.stringify({ text: 'hello' }) }),
    )
  })
  it('injects run members through the Run endpoint and ordinary sessions through the Session API', async () => {
    const fetchMock = vi.fn(async () => ({ ok: true }))
    vi.stubGlobal('fetch', fetchMock)
    await useSessions().injectPrompt('session 1', 'hello', 'run 1')
    await useSessions().injectPrompt('session-2', 'hello')
    expect(fetchMock).toHaveBeenNthCalledWith(1,
      '/api/v1/runs/run%201/sessions/session%201/inject',
      expect.objectContaining({ method: 'POST', body: JSON.stringify({ prompt: 'hello' }) }))
    expect(fetchMock).toHaveBeenNthCalledWith(2,
      '/api/v1/sessions/session-2/inject',
      expect.objectContaining({ method: 'POST', body: JSON.stringify({ text: 'hello' }) }))
  })

  it('rejects a run member injection when the server responds with an error', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({
      ok: false, status: 409, json: async () => ({ error: 'run 已停止' }),
    })))
    await expect(useSessions().injectPrompt('session-1', 'hello', 'run-1')).rejects.toThrow('run 已停止')
  })

  it('stops through the Session API', async () => {
    const fetchMock = vi.fn(async () => ({ ok: true }))
    vi.stubGlobal('fetch', fetchMock)
    await useSessions().stop('session-1')
    await useSessions().stopAll()
    expect(fetchMock).toHaveBeenNthCalledWith(1, '/api/v1/sessions/session-1/stop', { method: 'POST' })
    expect(fetchMock).toHaveBeenNthCalledWith(2, '/api/v1/sessions/stop-all', { method: 'POST' })
  })

  it('reports the backend detail when removing a session fails', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({
      ok: false, status: 500, json: async () => ({ detail: 'remove failed' }),
    })))
    expect(await useSessions().removeSession('session-1')).toEqual({ ok: false, error: 'remove failed' })
  })
})
