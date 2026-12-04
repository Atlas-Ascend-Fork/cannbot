// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import test from 'node:test'
import assert from 'node:assert/strict'
import { PassThrough } from 'node:stream'
import { randomUUID } from 'node:crypto'
import { InitializationJobs, initializationIO, runInitializationTerminal } from '../plugin/backend/initialization-jobs.ts'
import { initializationRequest } from '../plugin/contracts/initialization-contract.ts'

const status = jobId => ({ action: 'initialization-status', jobId, offset: 0 })
const turn = () => new Promise(done => setImmediate(done))
test('interactive jobs deduplicate starts and input, preserve output and only finish after the questionnaire', async () => {
  let finish, runs = 0; const answers = []
  const jobs = new InitializationJobs(async () => { runs++; const io = initializationIO.getStore(); io.output('Choose environment:'); io.input = async text => { answers.push(text) }; await new Promise(resolve => { finish = resolve }); return { workspace: { workspaceId: 'W' } } })
  const start = { action: 'start-initialization', requestId: randomUUID(), operation: { action: 'switch-workflow', workspaceId: 'W', pluginId: 'general' } }
  const first = await jobs.handle(start), duplicate = await jobs.handle(start)
  assert.equal(first.jobId, duplicate.jobId); assert.equal(runs, 1); assert.equal(first.phase, 'running')
  const input = { action: 'initialization-input', jobId: first.jobId, sequence: 1, data: 'yes\r' }
  await jobs.handle(input); await jobs.handle(input); assert.deepEqual(answers, ['yes\r'])
  finish(); await turn()
  assert.equal((await jobs.handle(status(first.jobId))).phase, 'ready')
  assert.deepEqual((await jobs.handle(status(first.jobId))).result, { workspace: { workspaceId: 'W' } })
  await assert.rejects(jobs.handle({ ...start, operation: { ...start.operation, pluginId: 'other' } }), /变化/)
})
test('terminal cancellation waits for owned process cleanup before job settles', async () => {
  let exit, cleaned = false
  const sizes = []
  const jobs = new InitializationJobs(async () => runInitializationTerminal(async () => ({
    resize: async (cols, rows) => { sizes.push([cols, rows]) },
    output: new PassThrough(), done: new Promise(resolve => { exit = resolve }), write: async () => {},
    terminate: async () => { await turn(); cleaned = true; exit({ exitCode: null, signal: 'SIGTERM' }) },
  }), ['node', 'questionnaire'], '/tmp', initializationIO.getStore()))
  const job = await jobs.handle({ action: 'start-initialization', requestId: randomUUID(), operation: { action: 'switch-workflow', workspaceId: 'W', pluginId: 'general' } })
  await turn()
  const size = initializationRequest({ ...status(job.jobId), cols: 120, rows: 42 })
  await jobs.handle(size); await jobs.handle(size)
  assert.deepEqual(sizes, [[120, 42]])
  assert.equal(initializationRequest({ ...size, cols: 0 }), undefined)
  await jobs.handle({ action: 'cancel-initialization', jobId: job.jobId, offset: 0 })
  let value
  for (let n = 0; n < 10; n++) { await turn(); value = await jobs.handle(status(job.jobId)); if (value.phase !== 'running') break }
  assert.equal(value.phase, 'error'); assert.equal(cleaned, true); assert.match(value.message, /取消/)
})
test('initialization requests cannot forward arbitrary commands', () => {
  assert.equal(initializationRequest({ action: 'start-initialization', requestId: randomUUID(), operation: { action: 'exec', command: 'anything' } }), undefined)
  assert.equal(initializationRequest({ action: 'initialization-input', jobId: randomUUID(), sequence: -1, data: 'bad' }), undefined)
})

test('an open questionnaire can outlast the disconnect timeout and an abandoned one is cancelled', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const jobs = new InitializationJobs(async () => {
    const { signal } = initializationIO.getStore()
    await new Promise((_, reject) => signal.addEventListener('abort', () => reject(signal.reason), { once: true }))
  })
  const job = await jobs.handle({ action: 'start-initialization', requestId: randomUUID(), operation: { action: 'switch-workflow', workspaceId: 'W', pluginId: 'flow' } })
  for (let elapsed = 0; elapsed < 3; elapsed++) {
    t.mock.timers.tick(15 * 60000)
    assert.equal((await jobs.handle(status(job.jobId))).phase, 'running')
  }
  t.mock.timers.tick(20 * 60000)
  await turn()
  const disconnected = await jobs.handle(status(job.jobId))
  assert.equal(disconnected.phase, 'error')
  assert.match(disconnected.message, /连接已超时/)
})
