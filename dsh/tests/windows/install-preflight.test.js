// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { execFileSync, spawn } from 'node:child_process'
import { once } from 'node:events'
import { createServer } from 'node:http'
import { setTimeout as delay } from 'node:timers/promises'
import { fileURLToPath } from 'node:url'
import { nsisToolchain } from '../../tools/nsis-toolchain.mjs'

const scripts = new URL('../../installers/windows/', import.meta.url)
const windows = { skip: process.platform !== 'win32' }

function wizard(t, { installed = true, hostUrl } = {}) {
  const root = mkdtempSync(join(tmpdir(), 'cannbot-preflight-'))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  const runtime = join(root, 'installers/windows'), release = join(root, 'release'), run = join(root, 'log')
  const target = join(root, '安装 目标'), home = join(root, 'home'), calls = join(root, 'calls')
  for (const directory of [runtime, release, run, target]) mkdirSync(directory, { recursive: true })
  for (const name of ['install-all.ps1', 'network.ps1', 'setup-worker.ps1']) copyFileSync(new URL(name, scripts), join(runtime, name))
  if (installed) writeFileSync(join(target, 'DeepSeek Harness.exe'), 'host fixture')
  writeFileSync(join(release, 'manifest.json'), JSON.stringify({ version: '1.0.0', buildId: 'fixture', hosts: { 'win32-x64': { url: hostUrl } } }))
  writeFileSync(join(runtime, 'release.ps1'), [
    'param($Action, $DshExecutable, $HostVersion)',
    'Add-Content $env:CALLS $Action',
    "if ($Action -eq 'download') { [IO.File]::WriteAllText((Join-Path $env:RELEASE_DIR 'client.tgz'), 'archive') }",
    "if ($Action -eq 'stage') {",
    "  if ($env:HOLD_STAGE) {",
    "    Write-Host ('npm ' + [char]0x4e0b + [char]0x8f7d)",
    "    & cmd.exe /d /c echo npm-http-output",
    "    & $env:NODE_FIXTURE -e \"process.stdout.write(String.fromCodePoint(0x4e2d,0x6587,0x8def,0x5f84) + '\\n')\"",
    "    while (Test-Path -LiteralPath $env:HOLD_STAGE) { Start-Sleep -Milliseconds 50 }",
    "  }",
    "  if ($env:FAIL_STAGE) { exit 2 }",
    "  [void][IO.Directory]::CreateDirectory((Join-Path $env:RELEASE_DIR 'workbench'))",
    "  [IO.File]::WriteAllText((Join-Path $env:RELEASE_DIR 'workbench/ready'), 'fixture')",
    "  if ($env:REMOVE_ARCHIVE) { Remove-Item -LiteralPath (Join-Path $env:RELEASE_DIR 'client.tgz') }",
    '}',
    'exit 0',
  ].join('\n'))
  writeFileSync(join(runtime, 'provision.ps1'), "param($DshExecutable,$PluginArchive,$PluginVersion,$BuildId,$PreparedWorkbench)\nif (-not (Test-Path (Join-Path $PreparedWorkbench 'ready'))) {exit 1}\nAdd-Content $env:CALLS activate")
  const profile = join(home, 'profiles/desktop/package.json')
  async function worker(action, { running = false, failStage = false, removeArchive = false, holdStage = '', consent = action !== 'Inspect' } = {}) {
    const script = [
      "function Get-Process { param($Name,$ErrorAction) if ($env:RUNNING -or (Test-Path -LiteralPath (Join-Path $env:RELEASE_DIR 'host-open'))) { @{MainWindowHandle=0} } }",
      'function Get-ItemProperty { param($Path,$ErrorAction) }',
      '& $env:WORKER -RunRoot $env:RUNROOT -Action $env:ACTION -InstallDirectory $env:TARGET -DisclosureAccepted:($env:CONSENT -eq "yes")',
      'exit $LASTEXITCODE',
    ].join('\n')
    const proc = spawn('powershell.exe', ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-EncodedCommand', Buffer.from(script, 'utf16le').toString('base64')], {
      windowsHide: true, timeout: 20000, stdio: 'ignore',
      env: { ...process.env, NODE_FIXTURE: process.execPath, LOCALAPPDATA: root, ProgramFiles: root, 'ProgramFiles(x86)': root, WORKER: join(runtime, 'setup-worker.ps1'), DSH_HOME: home, RELEASE_DIR: release, CALLS: calls, RUNROOT: run, TARGET: target, ACTION: action, CONSENT: consent ? 'yes' : '', RUNNING: running ? '1' : '', FAIL_STAGE: failStage ? '1' : '', REMOVE_ARCHIVE: removeArchive ? '1' : '', HOLD_STAGE: holdStage },
    })
    const [status] = await once(proc, 'close')
    const outcome = readFileSync(join(run, 'result.ini'), 'utf16le')
    return { status, outcome, log: readFileSync(join(run, 'installation.log'), 'utf8') }
  }
  return { worker, profile, home, calls, release, root, target, activity: join(run, 'activity.log'), progress: join(run, 'progress.json'), plan: join(release, 'prepared.json') }
}

test('preflight writes no profile and Apply preserves all four accepted files on install and retry', windows, async t => {
  const setup = wizard(t)
  const legal = join(setup.root, 'legal')
  mkdirSync(legal)
  const files = ['LICENSE', 'THIRD_PARTY_NOTICES.md', 'user-agreement.txt', 'privacy-policy.txt']
  const metadata = { version: 'snapshot-1', effectiveDate: '2026-12-05', files }
  writeFileSync(join(legal, 'version.json'), JSON.stringify(metadata))
  const contents = new Map()
  for (const name of files) {
    const bytes = Buffer.from('原文 ' + name + '\r\n')
    contents.set(name, bytes)
    writeFileSync(join(name.endsWith('.txt') ? legal : setup.root, name), bytes)
  }
  assert.equal((await setup.worker('Inspect')).status, 0)
  assert.equal((await setup.worker('Prepare', { consent: false })).status, 1)
  assert.equal((await setup.worker('Apply', { consent: false })).status, 1)
  assert.equal(existsSync(setup.calls), false)
  assert.equal(existsSync(setup.home), false)
  assert.equal(existsSync(join(setup.target, 'CANNBot')), false)
  for (let i = 0; i < 2; i++) {
    for (const action of ['Prepare','Apply']) {
      const result = await setup.worker(action)
      assert.equal(result.status, 0, result.log)
    }
    const installed = join(setup.target, 'CANNBot/legal')
    for (const [name, bytes] of contents) assert.deepEqual(readFileSync(join(installed, name)), bytes)
    assert.deepEqual(JSON.parse(readFileSync(join(installed, 'version.json'))), metadata)
  }
})

test('the running worker streams PowerShell and native output before completion and keeps the log through Apply', windows, async t => {
  const setup = wizard(t)
  const holdStage = join(setup.release, 'pause-stage')
  writeFileSync(holdStage, '')
  const preparing = setup.worker('Prepare', { holdStage })
  let activity = ''
  try {
    const deadline = Date.now() + 12000
    while (Date.now() < deadline && !activity.includes('中文路径')) {
      await delay(75)
      if (existsSync(setup.activity)) activity = readFileSync(setup.activity, 'utf16le')
    }
    assert.match(activity, /> release\.ps1 -Action stage[\s\S]*npm 下载[\s\S]*npm-http-output[\s\S]*中文路径/)
    assert.equal(existsSync(setup.plan), false)
  } finally {
    rmSync(holdStage, { force: true })
    const result = await preparing
    assert.equal(result.status, 0, result.log)
    assert.match(result.log, /中文路径/)
  }
  const result = await setup.worker('Apply')
  assert.equal(result.status, 0, result.log)
  assert.match(readFileSync(setup.activity, 'utf16le'), /> install-all.ps1 -Action Prepare[\s\S]*> install-all.ps1 -Action Apply[\s\S]*> provision.ps1/)
})

test('preparation counts deeply nested workflow files in the profile space requirement', windows, async t => {
  const setup = wizard(t)
  const segment = '工作流-sample-directory-'.repeat(3)
  const deep = join(setup.release, 'workbench', ...Array(5).fill(segment))
  assert.ok(deep.length > 330)
  mkdirSync(deep, { recursive: true })
  writeFileSync(join(deep, 'sample.cpp'), Buffer.alloc(8192))
  const result = await setup.worker('Prepare')
  assert.equal(result.status, 0, result.log)
  // Includes the sample, the seven-byte stage marker and the seven-byte archive.
  assert.match(result.log, /required 8206 bytes, available \d+ bytes/)
  assert.equal(existsSync(setup.plan), true)
  assert.equal(existsSync(setup.home), false)
})

test('a missing staged archive reports a file measurement failure before the disk check', windows, async t => {
  const setup = wizard(t)
  const result = await setup.worker('Prepare', { removeArchive: true })
  assert.equal(result.status, 1, result.log)
  assert.equal(JSON.parse(readFileSync(setup.progress, 'utf8')).phase, 'measure')
  assert.doesNotMatch(result.log, /profile disk/)
  assert.equal(existsSync(setup.plan), false)
  assert.equal(existsSync(setup.home), false)
})

test('each retry checks a running DSH, including tray-only processes, before downloads or profile writes', windows, async t => {
  const setup = wizard(t)
  for (let attempt = 0; attempt < 3; attempt++) {
    const result = await setup.worker('Prepare', { running: true })
    assert.equal(result.status, 1)
    assert.match(result.outcome, /error=DSH_RUNNING/)
    assert.equal(existsSync(setup.plan), false)
    assert.equal(existsSync(setup.calls), false)
    assert.equal(existsSync(setup.home), false)
  }
})

test('a fresh install rejects a leftover directory before downloading and accepts a new or empty target', windows, async t => {
  const setup = wizard(t, { installed: false })
  const leftovers = join(setup.target, 'resources')
  mkdirSync(leftovers)
  writeFileSync(join(leftovers, 'app.asar'), 'previous installation')
  for (const action of ['Inspect', 'Prepare', 'Apply']) {
    const result = await setup.worker(action)
    assert.equal(result.status, 1)
    assert.match(result.outcome, /INSTALL_DIRECTORY_NOT_EMPTY/)
    assert.ok(result.log.includes(setup.target))
    assert.equal(existsSync(setup.calls), false)
    assert.equal(existsSync(join(setup.release, 'official-dsh-setup.exe')), false)
    assert.equal(readFileSync(join(leftovers, 'app.asar'), 'utf8'), 'previous installation')
  }
  rmSync(leftovers, { recursive: true })
  assert.equal((await setup.worker('Inspect')).status, 0)
  rmSync(setup.target, { recursive: true })
  assert.equal((await setup.worker('Inspect')).status, 0)
  assert.equal(existsSync(setup.target), false)
})

test('a blocked profile directory identifies the user configuration before downloads', windows, async t => {
  const setup = wizard(t)
  writeFileSync(setup.home, 'file in place of profile directory')
  const result = await setup.worker('Prepare')
  assert.equal(result.status, 1)
  assert.equal(JSON.parse(readFileSync(setup.progress, 'utf8')).phase, 'profile-directory')
  assert.equal(existsSync(setup.calls), false)
})

test('download failure can be retried, late DSH launch blocks apply, and successful apply only uses staged files', windows, async t => {
  const setup = wizard(t)
  const failed = await setup.worker('Prepare', { failStage: true })
  assert.equal(failed.status, 1)
  assert.equal(existsSync(setup.plan), false)
  assert.equal(existsSync(setup.home), false)
  const prepared = await setup.worker('Prepare')
  assert.equal(prepared.status, 0, prepared.log)
  assert.equal(existsSync(setup.plan), true)
  assert.equal(existsSync(setup.home), false)
  const callsBefore = readFileSync(setup.calls, 'utf8')
  assert.equal(callsBefore.match(/download/g)?.length, 1)
  const reopened = await setup.worker('Apply', { running: true })
  assert.match(reopened.outcome, /error=DSH_RUNNING/)
  assert.equal(existsSync(setup.home), false)
  assert.equal(readFileSync(setup.calls, 'utf8'), callsBefore)
  const applied = await setup.worker('Apply')
  assert.equal(applied.status, 0, applied.log)
  assert.ok(existsSync(setup.profile))
  const applyCalls = readFileSync(setup.calls, 'utf8').slice(callsBefore.length)
  assert.match(applyCalls, /activate/)
  assert.match(applyCalls, /receipt/)
  assert.doesNotMatch(applyCalls, /download|stage/)
})

test('fresh installation prepares the official installer before confirmation and reuses it on retry', windows, async t => {
  const body = Buffer.from('official installer fixture')
  const server = createServer((_, response) => response.end(body))
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  t.after(() => { if (server.listening) server.close() })
  const setup = wizard(t, { installed: false, hostUrl: 'http://127.0.0.1:' + server.address().port + '/host' })
  const first = await setup.worker('Prepare')
  assert.equal(first.status, 0, first.log)
  assert.deepEqual(readFileSync(join(setup.release, 'official-dsh-setup.exe')), body)
  await new Promise(resolve => server.close(resolve))
  const retry = await setup.worker('Prepare')
  assert.equal(retry.status, 0, retry.log)
  assert.equal(existsSync(setup.home), false)
})

test('official setup exits with a live child, reports the open desktop and resumes when it closes', windows, async t => {
  const setup = wizard(t, { installed: false })
  const project = fileURLToPath(new URL('../../', import.meta.url))
  const compiler = await nsisToolchain(project)
  const build = mkdtempSync(join(project, '.build-cache', 'host-handoff-'))
  t.after(() => rmSync(build, { recursive: true, force: true }))
  const fixture = join(setup.release, 'official.nsi')
  const hold = join(setup.release, 'host-open')
  writeFileSync(fixture, [
    'Unicode true', 'RequestExecutionLevel user', 'Name "Host setup fixture"', 'VIProductVersion "0.2.2.0"',
    'VIAddVersionKey /LANG=1033 "FileVersion" "0.2.2.0"',
    'VIAddVersionKey /LANG=1033 "ProductVersion" "0.2.2-rc.5"', 'Function .onInit', 'IfSilent done',
    'SetErrorLevel 9', 'Quit', 'done:', 'FunctionEnd',
    'OutFile "${OUTPUT_FILE}"', '!include FileFunc.nsh', 'Section',
    'ReadEnvStr $1 RELEASE_DIR', '${GetParameters} $0', 'StrCmp $0 "/S /HOLD" child',
    'CreateDirectory "$INSTDIR"', 'FileOpen $0 "$INSTDIR\\DeepSeek Harness.exe" w', 'FileClose $0',
    'FileOpen $0 "$1\\host-open" w', 'FileClose $0', 'Exec \'"$EXEPATH" /S /HOLD\'', 'Goto done',
    'child:', 'StrCpy $2 0', 'again:', 'IfFileExists "$1\\host-open" 0 done',
    'Sleep 100', 'IntOp $2 $2 + 1', 'IntCmp $2 150 done again done', 'done:', 'SectionEnd',
  ].join('\n'))
  const executable = join(build, 'host.exe')
  execFileSync(compiler, ['/V1', '/DOUTPUT_FILE=' + executable, fixture], { windowsHide: true })
  copyFileSync(executable, join(setup.release, 'official-dsh-setup.exe'))
  const prepared = await setup.worker('Prepare')
  assert.equal(prepared.status, 0, prepared.log)
  const applying = setup.worker('Apply')
  try {
    let phase
    const deadline = Date.now() + 12000
    do {
      await delay(100)
      if (existsSync(setup.progress)) phase = JSON.parse(readFileSync(setup.progress, 'utf8')).phase
    } while (phase !== 'host-open' && Date.now() < deadline)
    assert.equal(phase, 'host-open')
    assert.equal(existsSync(hold), true)
    assert.equal(existsSync(setup.profile), false)
  } finally {
    rmSync(hold, { force: true })
    const applied = await applying
    assert.equal(applied.status, 0, applied.log)
  }
  assert.ok(existsSync(setup.profile))
  assert.equal(readFileSync(setup.calls, 'utf8').match(/activate/g)?.length, 1)
})

test('explicit agreement precedes detection, directory selection, preflight and the official host download', () => {
  const source = readFileSync(new URL('setup.nsi', scripts), 'utf8')
  assert.match(source, /Function DirectoryShow\b[^]*?STR:开始安装/)
  assert.match(source, /Function SetupShow\b[^]*?安装环境检查[^]*?NSD_CreateTimer\} BeginEnvironmentCheck/)
  const poll = source.match(/Function PollWorker\b([^]*?)FunctionEnd/)[1]
  assert.match(poll, /\$Action == "Prepare"\s+StrCpy \$Action Apply\s+Call StartWorker/)
  assert.match(source, /Page custom AgreementDownloadShow AgreementDownloadLeave\s+Page custom AgreementShow AgreementLeave\s+Page custom BootstrapShow BootstrapLeave\s+Page custom DirectoryShow DirectoryLeave\s+Page custom PreflightShow SetupLeave\s+Page custom InstallShow SetupLeave/)
  assert.match(source, /Function InstallShow\s+StrCmp \$ConsentValue 1 \+2\s+Abort/)
})

test('a blocking error offers retry, direct exit and optional diagnostics, with no extra controls above the log', () => {
  const source = readFileSync(new URL('setup.nsi', scripts), 'utf8')
  const handler = name => source.match(new RegExp('Function ' + name + '\\r?\\n([^]*?)FunctionEnd'))[1]
  assert.match(handler('ShowFailure'), /Call ShowFailureDialog/)
  assert.match(handler('ExplainFailure'), /DSH_RUNNING[^]*?仍在运行[^]*?保存工作[^]*?退出[^]*?重试/)
  assert.doesNotMatch(handler('SetupShow'), /安装日志|查看完整日志|NSD_CreateButton/)
  assert.match(handler('ShowFailure'), /STR:退出/)
  assert.match(handler('OnCancel'), /\$PageState == "failed"\s+\$\{OrIf\} \$PageState == "legal"\s+\$\{OrIf\} \$PageState == "agreementFailed"\s+Return/)
  assert.match(handler('ShowFailureDialog'), /TaskDialogIndirect/)
  assert.match(handler('ShowFailureDialog'), /ElseIf\} \$9 == 1001\s+Call OpenSetupLog/)
  assert.match(handler('ViewLog'), /Call OpenSetupLog/)
  assert.match(handler('OpenSetupLog'), /notepad\.exe/)
  assert.equal((source.match(/Call OpenSetupLog/g) || []).length, 2)
  assert.equal((source.match(/notepad\.exe/g) || []).length, 1)
})
