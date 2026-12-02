// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import test from 'node:test'
import assert from 'node:assert/strict'
import { copyFile, mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { dirname, join } from 'node:path'
import { tmpdir } from 'node:os'
import { spawnSync } from 'node:child_process'

test('Windows dependency preparation prefers a usable PATH npm and falls back when it cannot run', { skip: process.platform !== 'win32', timeout: 60000 }, async t => {
  const root = await mkdtemp(join(tmpdir(), 'cannbot npm 中文-'))
  t.after(() => rm(root, { recursive: true, force: true }))
  const windows = join(root, 'installers/windows'), common = join(root, 'installers/common')
  const release = join(root, 'release'), bin = join(root, 'system npm')
  const host = join(root, 'desktop/DSH.exe')
  const node = join(dirname(host), 'resources/runtime/primary-runtime/dependencies/node/bin/node.exe')
  const bundled = join(dirname(node), 'node_modules/npm/bin/npm-cli.js')
  const local = join(bin, 'node_modules/npm/bin/npm-cli.js')
  const shimTarget = join(root, 'version manager/npm-cli.js')
  await Promise.all([common, windows, release, dirname(bundled), dirname(local), dirname(shimTarget)].map(p => mkdir(p, { recursive: true })))
  await copyFile(process.execPath, node)
  await copyFile(new URL('../../installers/windows/release.ps1', import.meta.url), join(windows, 'release.ps1'))
  await copyFile(new URL('../../installers/windows/network.ps1', import.meta.url), join(windows, 'network.ps1'))
  await writeFile(join(common, 'release-source.json'), '{"manifestUrl":"https://release.test/manifest.json"}')
  await writeFile(join(release, 'manifest.json'), '{"version":"1.0.0","buildId":"fixture"}')
  await writeFile(join(windows, 'ensure-workbench.mjs'), "import {writeFileSync} from 'node:fs';writeFileSync(process.env.TEST_ENTRY,process.argv.at(-1))")
  const chosen = join(root, 'selected.txt'), shim = join(bin, 'npm.cmd')
  const cli = "if(process.argv[2]==='--version')console.log('11.6.2');else process.exit(1)"
  await writeFile(bundled, cli)
  await writeFile(local, cli)
  await writeFile(shimTarget, cli)
  await writeFile(shim, '@echo off\r\nexit /b 1\r\n')
  const run = async (expected, reuse) => {
    const directory = process.env.SystemRoot
    const result = spawnSync(join(directory, 'System32/WindowsPowerShell/v1.0/powershell.exe'),
      ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', join(windows, 'release.ps1'), '-Action', 'stage', '-DshExecutable', host], {
        windowsHide: true, encoding: 'utf8', timeout: 15000,
        env: { ...process.env, PATH: [bin, dirname(node), join(directory, 'System32')].join(';'), TEST_ENTRY: chosen, TEST_SHIM_TARGET: shimTarget },
      })
    assert.ifError(result.error)
    assert.equal(result.status, 0, result.stderr)
    assert.equal(result.stdout.includes('Using local npm'), reuse)
    assert.equal(await readFile(chosen, 'utf8'), expected)
  }
  await run(local, true)
  await writeFile(local, 'process.exit(1)')
  await run(bundled, false)
  await rm(local)
  await writeFile(shim, '@echo off\r\nif not "%~5"=="locate" exit /b 1\r\nset "npm_execpath=%TEST_SHIM_TARGET%"\r\nnode locate.cjs\r\n')
  await run(shimTarget, true)
  await rm(shim)
  await run(bundled, false)
})

test('Windows release reader displays the selected legal text and installs exactly the revision accepted before the feed changes', {skip:process.platform !== 'win32'}, async t => {
  const root = await mkdtemp(join(tmpdir(), 'cannbot-release-'))
  t.after(() => rm(root, {recursive:true, force:true}))
  const common = join(root,'installers/common'), windows = join(root,'installers/windows'), feed = join(root,'fixture')
  await Promise.all([common,windows,feed].map(dir=>mkdir(dir,{recursive:true})))
  await copyFile(new URL('../../installers/common/release.mjs',import.meta.url),join(common,'release.mjs'))
  await copyFile(new URL('../../installers/windows/release.ps1',import.meta.url),join(windows,'release.ps1'))
  await copyFile(new URL('../../installers/windows/agreements.ps1',import.meta.url),join(windows,'agreements.ps1'))
  const exe = join(root,'desktop','DSH.exe'), node = join(dirname(exe),'resources/runtime/primary-runtime/dependencies/node/bin/node.exe')
  await mkdir(dirname(node),{recursive:true})
  await copyFile(process.execPath,node)
  await writeFile(join(common,'release-source.json'),JSON.stringify({manifestUrl:'https://release.test/manifest.json'}))
  const asset = async (file, text) => {
    await writeFile(join(feed,file),text)
    return {url:'https://release.test/'+file}
  }
  const ids = ['user-agreement', 'privacy-policy', 'open-source-notices']
  const manifest = {schemaVersion:1,channel:'stable',version:'1.2.3',buildId:'test',minInstallerVersion:'1.0.0',expiresAt:new Date(Date.now()+86400000).toISOString(),
    dshRange:'>=0.1.1-rc.1 <0.3.0',legal:{version:'legal-v1',documents:await Promise.all(ids.map(async id=>({id,title:id,viewUrl:'https://release.test/documents/'+id,...await asset(id,'正文 '+id)})))},
    packages:{client:{name:'@cannbot-plugin/cannbot-dsh',...await asset('client.tgz','fixed build')},server:{name:'@cannbot-plugin/cannbot-dsh-server',...await asset('server.tgz','server build')}},
    hosts:{'win32-x64':{version:'0.2.1-rc.3',url:'https://download.deepseek.com/desktop/test.exe'}}}
  const bytes = Buffer.from(JSON.stringify(manifest))
  await writeFile(join(feed,'manifest.json'),bytes)
  await writeFile(join(windows,'network.ps1'), [
    'param([uri]$DownloadUrl, [long]$MaxBytes)',
    'function Copy-ReleaseResource([uri]$Url, $Limit, $Destination) {',
    '  if ($Url.Host -eq "api.gitcode.com" -and $Url.Segments[-1] -eq "privacy.md") { throw "HTTP 429" }',
    '  $file = Join-Path $env:TEST_FEED $Url.Segments[-1]',
    '  $bytes = [IO.File]::ReadAllBytes($file)',
    '  $Destination.Write($bytes, 0, $bytes.Length)',
    '}',
    'if ($DownloadUrl) {',
    '  $bytes = [IO.File]::ReadAllBytes((Join-Path $env:TEST_FEED $DownloadUrl.AbsolutePath.TrimStart("/")))',
    '  [Console]::OpenStandardOutput().Write($bytes, 0, $bytes.Length)',
    '}',
  ].join('\n'))
  const run = (action, ...extra) => spawnSync('powershell.exe',['-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',join(windows,'release.ps1'),'-Action',action,'-DshExecutable',exe,...extra],{
    windowsHide:true,timeout:30000,encoding:'utf8',env:{...process.env,TEST_FEED:feed}})
  function ok(result) { assert.ifError(result.error); assert.equal(result.status,0,result.stdout+result.stderr) }
  ok(run('prepare'))
  assert.equal(await readFile(join(root,'installation-documents/privacy-policy.txt'),'utf16le'),'\ufeff正文 privacy-policy')
  const picker = await readFile(join(root, 'installation-documents/index.ini'), 'utf16le')
  assert.ok(picker.includes('count=3'))
  for (const id of ids) {
    assert.ok(picker.includes('file=' + id + '.txt'))
    assert.ok(picker.includes('url=https://release.test/documents/' + id))
  }
  const revised = '更新后的隐私政策\r\n'.repeat(3000)
  await writeFile(join(feed, 'privacy-policy'), revised)
  ok(run('prepare'))
  assert.equal(await readFile(join(root, 'installation-documents/privacy-policy.txt'), 'utf16le'), '\ufeff' + revised)
  await writeFile(join(feed,'manifest.json'),'a new or invalid release')
  ok(run('download'))
  assert.equal(await readFile(join(root,'release/client.tgz'),'utf8'),'fixed build')
  ok(run('host-version','-HostVersion','0.2.1-rc.3'))
  assert.notEqual(run('host-version','-HostVersion','0.3.0').status,0)
  ok(run('receipt','-HostVersion',root))
  assert.equal(JSON.parse(await readFile(join(root,'.cannbot-install.json'))).version,'1.2.3')
  assert.equal(JSON.parse(await readFile(join(root,'.cannbot-install.json'))).legalVersion,'legal-v1')
  const fetchAgreements = () => spawnSync('powershell.exe', ['-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',join(windows,'agreements.ps1')], {
    windowsHide:true, timeout:15000, encoding:'utf8', env:{...process.env, TEST_FEED:feed},
  })
  const legal = join(root,'legal')
  manifest.legal.version = 'online-v2'
  const portal = 'https://api.gitcode.com/api/v5/repos/cann/cannbot/raw/.gitcode/portal/legal/'
  manifest.legal.documents[0].url = portal + 'terms.md?ref=master'
  manifest.legal.documents[1].url = portal + 'privacy.md?ref=master'
  await writeFile(join(feed,'manifest.json'),JSON.stringify(manifest))
  const agreement = '# CANNBot用户协议\n生效日期：2026年12月5日\n新版协议'
  const privacy = '# CANNBot隐私政策\n生效日期：2026年12月5日\n新版隐私政策'
  await writeFile(join(feed,'terms.md'),agreement)
  assert.notEqual(fetchAgreements().status,0)
  await assert.rejects(readFile(join(legal,'version.json')), {code:'ENOENT'})
  await writeFile(join(feed,'privacy.md'),privacy)
  ok(fetchAgreements())
  assert.equal(await readFile(join(legal,'privacy-policy.txt'),'utf8'),privacy)
  assert.equal(await readFile(join(legal,'user-agreement.txt'),'utf8'),agreement)
  assert.equal(await readFile(join(legal,'user-agreement.txt.utf16'),'utf16le'),'\ufeff'+agreement.slice(2).replaceAll('\n','\r\n'))
  assert.equal(JSON.parse(await readFile(join(legal,'version.json'))).effectiveDate,'2026-12-05')
  manifest.legal.version = 'online-v3'
  await writeFile(join(feed,'manifest.json'),JSON.stringify(manifest))
  ok(run('manifest'))
  ok(run('download'))
  ok(run('receipt','-HostVersion',root))
  assert.equal(JSON.parse(await readFile(join(root,'.cannbot-install.json'))).legalVersion,'online-v2')
})
