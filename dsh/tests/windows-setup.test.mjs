// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdirSync, mkdtempSync, readFileSync, copyFileSync, existsSync, rmSync, writeFileSync } from 'node:fs'
import { join, dirname, resolve } from 'node:path'
import { tmpdir } from 'node:os'
import { execFile, spawnSync } from 'node:child_process'
import { createServer } from 'node:http'
import { promisify } from 'node:util'

test('standalone EXE extracts the current package without a checkout; refuses overwrites and silent installation', { skip: process.platform !== 'win32' }, () => {
  const root = mkdtempSync(join(tmpdir(), 'cannbot-exe-test-'))
  try {
    const file = join(root, "安装 包 & user's.exe")
    copyFileSync(new URL('../dist/CANNBot-Setup.exe', import.meta.url), file)
    const destination = join(root, '独立 解包')
    // NSIS options quote the value, not the /NAME= prefix.
    const run = args => spawnSync(file, args, { argv0: `"${file}"`, cwd: root, windowsHide: true, windowsVerbatimArguments: true, timeout: 30000, encoding: 'utf8' })
    const result = run(['/S', `/EXTRACTONLY="${destination}"`])
    assert.equal(result.status, 0, result.error?.message || result.stdout + result.stderr)
    const packageRoot = join(destination, 'package')
    for (const part of ['installers/common/release-source.json', 'installers/common/release.mjs', 'installers/windows/provision.ps1']) assert.ok(existsSync(join(packageRoot, part)), part)
    for (const part of ['node_modules', '.git', '.dsh-source.json', 'tools/build-current.mjs', 'installation-documents', 'INSTALLATION_NOTICES.html', 'INSTALLATION_NOTICES.txt']) assert.equal(existsSync(join(packageRoot, part)), false, part)
    for (const part of ['installers/common/release.mjs','installers/windows/release.ps1', 'installers/windows/agreements.ps1', 'installers/windows/network.ps1', 'THIRD_PARTY_NOTICES.md', 'installers/windows/install-all.ps1', 'installers/windows/provision.ps1', 'installers/windows/ensure-workbench.mjs', 'installers/windows/setup-worker.ps1']) {
      const normalized = bytes => bytes.toString('utf8').replaceAll('\r\n', '\n')
      assert.equal(normalized(readFileSync(join(packageRoot, part))), normalized(readFileSync(new URL('../' + part, import.meta.url))), `Regenerate the installer: ${part}`)
    }
    assert.deepEqual(readFileSync(join(packageRoot, 'LICENSE')), readFileSync(new URL('../../LICENSE', import.meta.url)))
    const source = JSON.parse(readFileSync(join(packageRoot, 'installers/common/release-source.json')))
    assert.equal(source.manifestUrl, 'https://raw.gitcode.com/cann/cannbot/raw/master/dsh/release/manifest.json')
    const icon = readFileSync(join(packageRoot, 'installers/windows/setup-icon.ico'))
    assert.equal(icon.readUInt16LE(2), 1, 'desktop shortcut uses an ICO image')
    assert.equal(icon.readUInt16LE(4), 1)
    const image = icon.subarray(icon.readUInt32LE(18))
    assert.deepEqual([...image.subarray(0, 8)], [137, 80, 78, 71, 13, 10, 26, 10])
    assert.equal(image.readUInt32BE(16), 128)
    assert.equal(image.readUInt32BE(20), 128)
    assert.equal(existsSync(join(packageRoot, 'artwork')), false, 'SVG renderer is build-only')
    assert.equal(existsSync(join(packageRoot, 'legal')), false, 'agreements are acquired from the official feed')
    const inspect = spawnSync('powershell.exe', ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
      join(packageRoot, 'installers/windows/install-all.ps1'), '-InspectPath', join(root, 'detected.ini')], { windowsHide: true, encoding: 'utf8' })
    assert.equal(inspect.status, 0, inspect.stderr)
    const notices = readFileSync(join(packageRoot, 'THIRD_PARTY_NOTICES.md'), 'utf8')
    assert.match(notices, /Copyright Eemeli Aro/)
    assert.match(notices, /NSIS 3\.0\.4\.1/)
    assert.match(notices, /Copyright \(C\) 1999-2018 Contributors/)
    writeFileSync(join(destination, 'keep.txt'), 'user data')
    assert.equal(run(['/S', `/EXTRACTONLY="${destination}"`]).status, 2)
    assert.equal(readFileSync(join(destination, 'keep.txt'), 'utf8'), 'user data')
    assert.equal(run(['/S']).status, 2, 'normal install cannot bypass disclosure')
  } finally {
    assert.equal(dirname(resolve(root)), resolve(tmpdir()))
    rmSync(root, { recursive: true, force: true })
  }
})

test('welcome download honors proxy and bypass and records the full failing URL in Unicode', { skip: process.platform !== 'win32' }, async t => {
  const root = mkdtempSync(join(tmpdir(), 'cannbot-proxy-'))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  const extract = join(root, 'setup')
  const executable = join(root, 'CANNBot-Setup.exe')
  copyFileSync(new URL('../dist/CANNBot-Setup.exe', import.meta.url), executable)
  const extraction = spawnSync(executable, ['/S', `/EXTRACTONLY="${extract}"`], { argv0: `"${executable}"`, cwd: root, windowsHide: true, windowsVerbatimArguments: true, timeout: 30000 })
  assert.equal(extraction.status, 0)
  const pkg = join(extract, 'package')
  mkdirSync(join(pkg, 'release'))
  copyFileSync(process.execPath, join(pkg, 'release/node.exe'))
  const url = 'https://cannbot-test.invalid/feed?ref=master'
  writeFileSync(join(pkg, 'installers/common/release-source.json'), JSON.stringify({ manifestUrl: url }))
  const detail = join(root, 'startup-detail.ini')
  const targets = []
  const proxy = createServer()
  proxy.on('connect', (req, socket) => {
    targets.push(req.url)
    socket.end('HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
  })
  await new Promise((resolve, reject) => { proxy.once('error', reject); proxy.listen(0, '127.0.0.1', resolve) })
  t.after(() => new Promise(resolve => proxy.close(resolve)))
  const address = 'http://127.0.0.1:' + proxy.address().port
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !['http_proxy', 'https_proxy', 'no_proxy'].includes(key.toLowerCase())))
  for (const bypass of ['', 'cannbot-test.invalid']) {
    const before = targets.length
    const run = promisify(execFile)('powershell.exe', ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
      '-File', join(pkg, 'installers/windows/release.ps1'), '-Action', 'prepare', '-StartupDetail', detail],
    { env: { ...env, HTTPS_PROXY: address, NO_PROXY: bypass }, windowsHide: true, timeout: 25000 })
    await assert.rejects(run, error => error.code === 1)
    const message = readFileSync(detail, 'utf16le')
    assert.ok(message.startsWith('\ufeff[error]\r\nmessage=获取版本清单失败：'))
    assert.ok(message.includes(url))
    if (bypass) assert.equal(targets.length, before)
    else assert.ok(targets.slice(before).includes('cannbot-test.invalid:443'))
  }
})
