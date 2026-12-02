// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { access, copyFile, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { nsisToolchain } from '../../tools/nsis-toolchain.mjs'

test('the native installer runs its worker and child commands without a visible console', { skip: process.platform !== 'win32' }, async t => {
  const root = fileURLToPath(new URL('../../', import.meta.url))
  const compiler = await nsisToolchain(root)
  const build = await mkdtemp(join(root, '.build-cache', 'background-worker-'))
  const temp = await mkdtemp(join(tmpdir(), 'cannbot worker '))
  t.after(() => Promise.all([build, temp].map(dir => rm(dir, { recursive: true, force: true, maxRetries: 3 }))))
  const setup = await readFile(join(root, 'installers/windows/setup.nsi'), 'utf8')
  const launcher = setup.match(/^Function StartBackgroundPowerShell\b[^]*?^FunctionEnd/m)[0]
  const startWorker = setup.match(/^Function StartWorker\b[^]*?^FunctionEnd/m)[0]
  assert.match(startWorker, /Call StartBackgroundPowerShell\s+StrCpy \$WorkerHandle \$0/)
  await copyFile(join(root, 'installers/windows/setup-worker.ps1'), join(temp, 'setup-worker.ps1'))
  await writeFile(join(temp, 'console.ps1'), [
    'Add-Type -Name ConsoleProbe -Namespace Test -MemberDefinition @\'',
    '[DllImport("kernel32.dll")] public static extern IntPtr GetConsoleWindow();',
    '[DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hwnd);',
    "'@",
    '[Test.ConsoleProbe]::IsWindowVisible([Test.ConsoleProbe]::GetConsoleWindow())',
  ].join('\n'))
  await writeFile(join(temp, 'install-all.ps1'), [
    'param($Action, [switch]$DisclosureAccepted, $InstallDirectory, $ProgressPath)',
    "$probe = Join-Path $PSScriptRoot 'console.ps1'",
    "Write-Host ('worker console visible: ' + (& $probe))",
    "Write-Host ('child console visible: ' + (& powershell.exe -NoProfile -NonInteractive -File $probe))",
    '& $env:ComSpec /d /c echo native-command-output',
    '[IO.File]::WriteAllText($ProgressPath, \'{"phase":"inspected"}\')',
  ].join('\n'))
  const script = [
    'Unicode true', 'RequestExecutionLevel user', 'SilentInstall silent', 'Name "Background worker regression"',
    'OutFile "${OUTPUT_FILE}"', '!include LogicLib.nsh', 'Var PowerShell', launcher, 'Section',
    'StrCpy $PowerShell "$SYSDIR\\WindowsPowerShell\\v1.0\\powershell.exe"',
    'StrCpy $0 \'"$PowerShell" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$EXEDIR\\setup-worker.ps1" -RunRoot "$EXEDIR" -InstallDirectory "$EXEDIR" -Action Inspect\'',
    'Call StartBackgroundPowerShell', 'StrCmp $0 0 failed',
    "System::Call 'kernel32::WaitForSingleObject(p r0, i 20000) i .r1'",
    "System::Call 'kernel32::CloseHandle(p r0)'", 'StrCmp $1 0 done',
    'failed:', 'SetErrorLevel 1', 'done:', 'SectionEnd',
  ].join('\n')
  const src = join(temp, 'worker.nsi'), exe = join(temp, 'worker.exe')
  await writeFile(src, '\ufeff' + script)
  execFileSync(compiler, ['/V1', '/DOUTPUT_FILE=' + join(build, 'worker.exe'), src], { windowsHide: true })
  await copyFile(join(build, 'worker.exe'), exe)
  execFileSync(exe, [], { windowsHide: true, timeout: 25000 })
  assert.match(await readFile(join(temp, 'result.ini'), 'utf16le'), /code=0/)
  const activity = await readFile(join(temp, 'activity.log'), 'utf16le')
  assert.match(activity, /worker console visible: False/)
  assert.match(activity, /child console visible: False/)
  assert.match(activity, /native-command-output/)
})

test('the native installer follows live output and displays only measured file percentages', { skip: process.platform !== 'win32' }, async t => {
  const root = fileURLToPath(new URL('../../', import.meta.url))
  const compiler = await nsisToolchain(root)
  const build = await mkdtemp(join(root, '.build-cache', 'activity-page-'))
  const temp = await mkdtemp(join(tmpdir(), 'cannbot-activity-page-'))
  t.after(() => Promise.all([build, temp].map(dir => rm(dir, { recursive: true, force: true }))))
  const setup = await readFile(join(root, 'installers/windows/setup.nsi'), 'utf8')
  const functions = ['SetupShow', 'RefreshActivity', 'UpdateProgress', '.onGUIEnd'].map(name =>
    setup.match(new RegExp('^Function ' + name + '\\b[^]*?^FunctionEnd', 'm'))[0])
  // Start the production page and drive its controls without installing any software.
  functions[0] = functions[0].replace('BeginEnvironmentCheck 30', 'Exercise 30')
  const fixture = [
    'Unicode true', 'RequestExecutionLevel user', 'Name "Setup activity regression"', 'OutFile "${OUTPUT_FILE}"',
    '!include MUI2.nsh', '!include nsDialogs.nsh', ...setup.match(/^Var \w+/gm), 'Var Report',
    'Page custom SetupShow', 'Page custom FinishTest', '!insertmacro MUI_PAGE_INSTFILES', '!insertmacro MUI_LANGUAGE "SimpChinese"',
    ...functions, 'Function StopAgreementDownload', 'FunctionEnd',
    'Function FinishTest', 'SetErrorLevel 0', 'Quit', 'FunctionEnd',
    'Function CaptureProgress', 'Call UpdateProgress',
    '${NSD_GetText} $ProgressLabel $R0', 'SendMessage $ProgressBar ${PBM_GETPOS} 0 0 $R1',
    "System::Call 'user32::GetWindowLongW(p $ProgressBar, i -16) i .R2'", 'IntOp $R2 $R2 & ${WS_VISIBLE}',
    "System::Call 'user32::GetWindowLongW(p $BusyBar, i -16) i .R3'", 'IntOp $R3 $R3 & ${WS_VISIBLE}',
    'FileWriteUTF16LE $Report "progress|$Phase|$R1|$R2|$R3|$R0|end$\\r$\\n"', 'FunctionEnd',
    'Function CaptureLog', 'Call RefreshActivity', '${NSD_GetText} $ActivityBox $R0',
    'FileWriteUTF16LE $Report "activity|$R0|end$\\r$\\n"', 'FunctionEnd',
    'Function Exercise', '${NSD_KillTimer} Exercise', 'ShowWindow $HWNDPARENT ${SW_HIDE}',
    'StrCpy $RunRoot $EXEDIR', 'FileOpen $Report "$EXEDIR\\result.txt" w',
    'InitPluginsDir', 'SetOutPath "$PLUGINSDIR\\package\\release"',
    'FileOpen $R4 "$OUTDIR\\client.tgz" w', 'FileClose $R4', 'FileWriteUTF16LE $Report "temporary|$PLUGINSDIR|end$\\r$\\n"',
    'Call CaptureLog', 'SendMessage $ActivityBox ${EM_SETSEL} 0 3',
    'FileOpen $R4 "$EXEDIR\\activity.log" a', 'FileSeek $R4 0 END', 'FileWriteUTF16LE $R4 "来自工作台的实时输出$\\r$\\n"', 'FileClose $R4',
    'Call CaptureLog', 'SendMessage $ActivityBox ${EM_SETSEL} -1 -1', 'Call CaptureLog',
    "System::Call 'kernel32::CopyFileW(w \"$EXEDIR\\long.log\", w \"$EXEDIR\\activity.log\", i 0)'", 'Call RefreshActivity',
    'System::Alloc 60', 'Pop $R4', "System::Call '*$R4(i 60)'", // sizeof(SCROLLBARINFO)
    "System::Call 'user32::GetScrollBarInfo(p $ActivityBox, i -5, p R4) i .R5'",
    "System::Call '*$R4(i, i, i, i .R6, i .R7)'",
    'FileWriteUTF16LE $Report "scrollbar|$R5|$R6|$R7"',
    "System::Call 'user32::GetWindowRect(p $Dialog, p R4)'", "System::Call '*$R4(i, i, i .R6, i .R7)'",
    'FileWriteUTF16LE $Report "|$R6|$R7$\\r$\\n"', 'System::Free $R4',
    'SendMessage $ActivityBox ${WM_GETTEXTLENGTH} 0 0 $R5', 'FileWriteUTF16LE $Report "tail|$R5$\\r$\\n"',
    'SendMessage $ActivityBox ${WM_VSCROLL} 6 0', // SB_TOP
    'FileOpen $R4 "$EXEDIR\\activity.log" a', 'FileSeek $R4 0 END', 'FileWriteUTF16LE $R4 "last line$\\r$\\n"', 'FileClose $R4',
    'StrCpy $R5 $ActivitySize', 'Call RefreshActivity', 'FileWriteUTF16LE $Report "scroll|$R5|$ActivitySize"',
    'SendMessage $ActivityBox ${WM_VSCROLL} 7 0', 'Call RefreshActivity', 'FileWriteUTF16LE $Report "|$ActivitySize$\\r$\\n"', // SB_BOTTOM
    'StrCpy $SetupStep 1', 'StrCpy $Phase download',
    'WriteINIStr "$RunRoot\\progress.json.ini" setup metrics "40 MB / 100 MB, 2 MB/s"',
    'WriteINIStr "$RunRoot\\progress.json.ini" setup remaining "30 s"', 'WriteINIStr "$RunRoot\\progress.json.ini" setup percent 40',
    'Call CaptureProgress', 'StrCpy $Phase client-download', 'WriteINIStr "$RunRoot\\progress.json.ini" setup percent 8', 'Call CaptureProgress',
    'StrCpy $Phase npm-download', 'WriteINIStr "$RunRoot\\progress.json.ini" setup metrics "4 MB, 1 MB/s"',
    'WriteINIStr "$RunRoot\\progress.json.ini" setup percent -1', 'DeleteINIStr "$RunRoot\\progress.json.ini" setup remaining', 'Call CaptureProgress',
    'StrCpy $Phase packages', 'Call CaptureProgress', 'StrCpy $Phase install', 'Call CaptureProgress',
    'FileClose $Report', 'GetDlgItem $0 $HWNDPARENT 1', 'EnableWindow $0 1',
    "System::Call 'user32::PostMessageW(p $HWNDPARENT, i ${WM_COMMAND}, p 1, p 0)'", 'FunctionEnd', 'Section', 'SectionEnd',
  ].join('\n')
  const src = join(temp, 'page.nsi'), exe = join(temp, 'page.exe')
  await writeFile(src, '\ufeff' + fixture)
  await writeFile(join(temp, 'activity.log'), '\ufeff> npm install\r\n', 'utf16le')
  await writeFile(join(temp, 'long.log'), '\ufeff' + 'package download completed\r\n'.repeat(1000), 'utf16le')
  execFileSync(compiler, ['/V1', '/DOUTPUT_FILE=' + join(build, 'page.exe'), src], { windowsHide: true })
  await copyFile(join(build, 'page.exe'), exe)
  try {
    execFileSync(exe, [], { cwd: temp, timeout: 15000, windowsHide: true })
  } catch (error) {
    const partial = await readFile(join(temp, 'result.txt'), 'utf16le').catch(() => '')
    throw new Error('Native page did not finish. Captured controls: ' + partial, { cause: error })
  }
  const result = await readFile(join(temp, 'result.txt'), 'utf16le')
  await assert.rejects(access(result.match(/temporary\|([^|]+)\|end/)[1]), { code: 'ENOENT' })
  const logs = [...result.matchAll(/activity\|([^]*?)\|end/g)].map(match => match[1])
  assert.deepEqual(logs, ['> npm install\r\n', '> npm install\r\n', '> npm install\r\n来自工作台的实时输出\r\n'])
  const bounds = result.match(/scrollbar\|([^\r\n]+)/)[1].split('|').map(Number)
  const [found, scrollRight, scrollBottom, pageRight, pageBottom] = bounds
  assert.ok(found && scrollRight <= pageRight && scrollBottom <= pageBottom, 'scrollbar must fit inside the page: ' + bounds)
  const length = Number(result.match(/tail\|(\d+)/)[1])
  assert.ok(length > 15000 && length <= 16384, 'the viewer retains a bounded tail')
  const [, before, readingHistory, followingAgain] = result.match(/scroll\|(\d+)\|(\d+)\|(\d+)/)
  assert.equal(readingHistory, before)
  assert.ok(Number(followingAgain) > Number(before), 'scrolling back to the bottom resumes live output')
  const rows = [...result.matchAll(/progress\|([^]*?)\|end/g)].map(match => match[1].split('|'))
  assert.deepEqual(rows.map(([phase, position, bar, busy]) => [phase, bar !== '0', busy !== '0', bar === '0' ? null : Number(position)]), [
    ['download', true, false, 40], ['client-download', true, false, 8],
    ['npm-download', false, true, null], ['packages', false, true, null], ['install', false, true, null],
  ])
  assert.match(rows[0][4], /当前文件 40%[\s\S]*2 MB\/s[\s\S]*预计还需 30 s/)
  assert.match(rows[2][4], /1 MB\/s/)
  assert.doesNotMatch(rows[2][4], /%|预计还需/)
  assert.doesNotMatch(rows.slice(3).map(row => row[4]).join(' '), /已准备|已用时|用时|秒|%/)
})
