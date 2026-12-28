// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { once } from 'node:events'
import { execFileSync } from 'node:child_process'
import { randomBytes } from 'node:crypto'
import { mkdir, mkdtemp, readFile, readdir, rm, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { setTimeout as delay } from 'node:timers/promises'
import { run } from '../../plugin/backend/ssh/exec.js'

const linux = { skip: process.platform !== 'linux' }
const bootstrap = new URL('../../remote/bootstrap-remote.sh', import.meta.url)

const bash = process.env.BASH || (process.platform !== 'win32' && 'bash')
async function nodePlan(node, dsh, target = '', override = '') {
  const input = `uname() { echo Linux; }
node() { echo "$TEST_NODE"; }
dsh() { echo "$TEST_DSH"; }
pnpm() { echo 11; }
python3() { :; }
` + await readFile(bootstrap, 'utf8')
  return execFileSync(bash, ['-s'], { input, encoding: 'utf8', stdio: 'pipe',
    env: { ...process.env, TEST_NODE: node, TEST_DSH: dsh, CANNBOT_DRY: '1',
      CANNBOT_DSH_VERSION: target, CANNBOT_NODE_VERSION: override } })
}

test('remote bootstrap respects the Node engine of the DSH it will run', { skip: !bash }, async () => {
  for (const [node, expected] of [
    ['24.22.2', 'install v24.22.3'], ['24.22.3', 'reuse v24.22.3'], ['24.23.0', 'reuse v24.23.0'],
    ['25.0.0', 'install v24.22.3'], ['26.13.0', 'install v24.22.3'], ['26.13.1', 'reuse v26.13.1'],
    ['27.0.0', 'reuse v27.0.0'],
  ]) {
    const plan = await nodePlan(node, '0.4.0-rc.1')
    assert.match(plan, /^CANNBOT_PLAN_DSH=reuse 0\.4\.0-rc\.1$/m)
    assert.equal(/^CANNBOT_PLAN_NODE=(.*)$/m.exec(plan)?.[1], expected, node)
  }
  assert.match(await nodePlan('24.22.2', '0.2.2-rc.1'), /^CANNBOT_PLAN_NODE=reuse v24\.22\.2$/m)
  assert.match(await nodePlan('18.0.0', '0.2.2-rc.1'), /^CANNBOT_PLAN_NODE=install v24\.22\.2$/m)
  assert.match(await nodePlan('24.22.2', '0.2.2-rc.1', '0.4.0-rc.1'), /^CANNBOT_PLAN_NODE=install v24\.22\.3$/m)
  assert.match(await nodePlan('18.0.0', '0.4.0-rc.1', '', '26.13.1'), /^CANNBOT_PLAN_NODE=install v26\.13\.1$/m)
  await assert.rejects(nodePlan('18.0.0', '0.4.0-rc.1', '', '25.0.0'), /CANNBOT_NODE_VERSION/)
})

async function downloadFixture(t, stall) {
  const root = await mkdtemp(join(tmpdir(), 'cannbot-download-test-'))
  t.after(() => rm(root, { recursive: true, force: true }))
  const arch = process.arch === 'arm64' ? 'arm64' : 'x64'
  const name = 'node-v24.22.2-linux-' + arch
  const bin = join(root, 'bin'), temp = join(root, 'tmp')
  const node = join(root, name, 'bin')
  for (const dir of [bin, temp, node]) await mkdir(dir, { recursive: true })
  const executable = (dir, file, body) => writeFile(join(dir, file), '#!/bin/sh\n' + body + '\n', { mode: 0o700 })
  await executable(node, 'node', 'echo 24.22.2')
  await executable(bin, 'node', 'echo 18.0.0')
  // Each tick must exceed curl's file buffer so the measured size can grow.
  await writeFile(join(node, 'runtime-data'), randomBytes(512 * 1024))
  await executable(bin, 'dsh', 'echo 0.2.2-rc.1')
  await executable(bin, 'npm', 'echo "$HOME/.local"')
  await executable(bin, 'pnpm', 'echo 11')
  // Keep curl's production options, redirect just the official URL to loopback.
  const curl = execFileSync('sh', ['-c', 'command -v curl'], { encoding: 'utf8' }).trim()
  await writeFile(join(bin, 'curl'), '#!/usr/bin/env bash\nargs=("$@")\nfor i in "${!args[@]}"; do [[ "${args[i]}" == https://nodejs.org/* ]] && args[i]="$FIXTURE_URL"; done\nexec "$FIXTURE_CURL" "${args[@]}"\n', { mode: 0o700 })
  const archive = execFileSync('tar', ['-cJf', '-', '-C', root, name])
  const chunkSize = Math.ceil(archive.length / 10)
  let closed = false
  const server = createServer((_request, response) => {
    let offset = 0
    response.writeHead(200, { 'Content-Length': archive.length })
    const interval = setInterval(() => {
      if (stall && offset) return
      response.write(archive.subarray(offset, offset + chunkSize))
      offset += chunkSize
      if (offset >= archive.length) response.end()
    }, 1000)
    response.on('close', () => { clearInterval(interval); closed = true })
  })
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  t.after(() => { server.closeAllConnections(); server.close() })
  return {
    temp, isClosed: () => closed,
    start: async options => run('bash', ['-s'], {
      input: await readFile(bootstrap),
      env: { ...process.env, HOME: root, TMPDIR: temp, PATH: bin + ':' + process.env.PATH,
        no_proxy: '127.0.0.1', FIXTURE_CURL: curl, FIXTURE_URL: 'http://127.0.0.1:' + server.address().port },
      ...options,
    }),
  }
}

test('Linux bootstrap finishes a slow curl download beyond the idle deadline', linux, async t => {
  const fixture = await downloadFixture(t, false)
  const samples = []
  const result = await fixture.start({ timeoutMs: 6500, onLine(line) {
    const progress = /^CANNBOT_DOWNLOAD_BYTES=(\d+)$/.exec(line)
    if (progress) { samples.push(Number(progress[1])); return 'progress' }
  } })
  assert.equal(result.code, 0, result.stderr)
  assert.match(result.stdout, /CANNBOT_OK=1/)
  assert.ok(samples.length >= 2)
  assert.ok(samples.every((n, i) => n > (samples[i - 1] || 0)))
  assert.deepEqual(await readdir(fixture.temp), [])
})

test('Linux bootstrap terminates curl and removes its partial archive on cancellation', linux, async t => {
  const fixture = await downloadFixture(t, true)
  const ctrl = new AbortController()
  const result = await fixture.start({ timeoutMs: 10000, signal: ctrl.signal, onLine(line) {
    if (line.startsWith('CANNBOT_DOWNLOAD_BYTES=')) ctrl.abort()
  } })
  assert.equal(result.code, -3)
  const deadline = Date.now() + 8000
  while (Date.now() < deadline && (!fixture.isClosed() || (await readdir(fixture.temp)).length)) await delay(100)
  assert.equal(fixture.isClosed(), true)
  assert.deepEqual(await readdir(fixture.temp), [])
})
