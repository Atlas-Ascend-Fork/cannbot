// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { copyFile, mkdtemp, readFile, rm, stat, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { nsisToolchain } from '../../tools/nsis-toolchain.mjs'

test('reviewed installers run silently in the selected folder and new versions retain their official UI', { skip: process.platform !== 'win32' }, () => {
  const script = String.raw`
$ErrorActionPreference='Stop'
$tokens=$null; $errors=$null
foreach($scriptPath in $env:TEST_INSTALLER,(Join-Path (Split-Path -Parent $env:TEST_INSTALLER) 'network.ps1')){
$ast=[Management.Automation.Language.Parser]::ParseFile($scriptPath,[ref]$tokens,[ref]$errors)
if($errors.Count){throw 'PowerShell parse failure'}
foreach($statement in $ast.EndBlock.Statements){if($statement -is [Management.Automation.Language.FunctionDefinitionAst]){Invoke-Expression $statement.Extent.Text}}
}
$ProgressPath=''
$InstallDirectory=Join-Path $env:TEMP ("CANNBot & user's folder-" + [Guid]::NewGuid())
$fixture=(Get-Process -Id $PID).Path
$officialHost=@{ unattendedVersions=@([Diagnostics.FileVersionInfo]::GetVersionInfo($fixture).ProductVersion) }
$script:captured=$null
function Invoke-OfficialInstaller($Path,$Arguments) { $script:captured=@{FilePath=$Path;ArgumentList=$Arguments}; return 0 }
function Find-Dsh { return 'D:\apps\host.exe' }
$missing=$false
try { $null=Install-Dsh $fixture } catch { $missing=$_.Exception.Message -like 'Host executable missing*' }
if(-not $missing){throw 'Accepted an app from a different folder'}
$exe=Join-Path $InstallDirectory 'DeepSeek Harness.exe'
[void][IO.Directory]::CreateDirectory($InstallDirectory)
try {
  [IO.File]::WriteAllText($exe,'fixture')
  if((Install-Dsh $fixture) -ne $exe){throw 'Wrong executable'}
  if($captured.ArgumentList -cne ('/S /D='+$InstallDirectory)){throw 'Wrong silent command line'}
  $officialHost.unattendedVersions=@()
  $null=Install-Dsh $fixture
  if($captured.ArgumentList -cne ('/D='+$InstallDirectory)){throw 'Unknown version skipped official interaction'}
} finally { [IO.File]::Delete($exe); [IO.Directory]::Delete($InstallDirectory) }
foreach($bad in @('C:\','relative','C:\one\..\two','C:\bad"path',('C:\bad' + [char]10 + 'path'))) {
  $failed=$false; try {Assert-InstallDirectory $bad} catch {$failed=$true}
  if(-not $failed){throw ('Accepted invalid folder: '+$bad)}
}
$InstallDirectory=''
$null=Install-Dsh $fixture
if($captured.ArgumentList){throw 'Default path must stay unset for legacy CLI callers'}
'PASS'
`
  const result = spawnSync('powershell.exe', ['-NoProfile', '-NonInteractive', '-EncodedCommand', Buffer.from(script, 'utf16le').toString('base64')], { encoding: 'utf8', windowsHide: true, env: { ...process.env, TEST_INSTALLER: fileURLToPath(new URL('../../installers/windows/install-all.ps1', import.meta.url)) } })
  assert.equal(result.status, 0, result.stdout + result.stderr)
})

test('the native directory page uses the visible choice after Browse, typing, and cancelling the picker', { skip: process.platform !== 'win32' }, async t => {
  const root = fileURLToPath(new URL('../../', import.meta.url))
  const compiler = await nsisToolchain(root)
  const build = await mkdtemp(join(root, '.build-cache', 'directory-page-'))
  t.after(() => rm(build, { recursive: true, force: true }))
  const temp = await mkdtemp(join(tmpdir(), 'cannbot-directory-page-'))
  t.after(() => rm(temp, { recursive: true, force: true }))
  const setup = await readFile(join(root, 'installers/windows/setup.nsi'), 'utf8')
  // Exercise actual edit notifications and page validation. Substitute only
  // the OS folder picker result and capture modal messages without user input.
  const page = setup.slice(setup.indexOf('Function DirectoryShow'), setup.indexOf('Function SetupShow'))
    .replace(/nsDialogs::SelectFolderDialog [^\r\n]+/, 'Push $PickerResult')
    .replace(/MessageBox MB_ICONEXCLAMATION ("[^\r\n]+")/g, 'StrCpy $Warning $1')
    .replace('nsDialogs::Show', '${NSD_CreateTimer} Exercise 1\n  nsDialogs::Show')
  const variables = setup.match(/^Var \w+/gm).join('\n')
  const legal = await readFile(join(root, 'installers/windows/legal-pages.nsh'), 'utf8')
  const notice = ['LegalButtons', 'RenderHostDownloadNotice', 'OpenHostLicense', 'OpenHostTerms']
    .map(name => legal.match(new RegExp('^Function ' + name + '\\b[^]*?^FunctionEnd', 'm'))[0])
  const script = [
    'Unicode true', 'RequestExecutionLevel user', 'AutoCloseWindow true', 'Name "Directory callback regression"',
    'OutFile "${OUTPUT_FILE}"', 'InstallDir "C:\\Initial"', '!include MUI2.nsh', '!include nsDialogs.nsh', '!include FileFunc.nsh',
    variables, 'Var PickerResult', 'Var Warning', 'Var Report', 'Var Attempt',
    'Page custom DirectoryShow DirectoryLeave', 'Page custom FinishTest', '!insertmacro MUI_PAGE_INSTFILES', '!insertmacro MUI_LANGUAGE "SimpChinese"', page, ...notice,
    'Function .onInit', 'InitPluginsDir', 'FunctionEnd',
    'Function FinishTest', 'IfFileExists "$PLUGINSDIR\\package\\release\\host-download-approved" 0 +2',
    'FileWriteUTF16LE $Report "accepted|$INSTDIR$\\r$\\n"', 'FileClose $Report', 'SetErrorLevel 0', 'Quit', 'FunctionEnd',
    'Function Capture', 'Exch $R9', 'Call UpdateDirectory',
    '${NSD_GetText} $DirectoryInput $R8', '${NSD_GetText} $DirectoryHint $R7',
    'FileWriteUTF16LE $Report "$R9|$R8|$INSTDIR|$Warning|$R7$\\r$\\n"', 'Pop $R9', 'FunctionEnd',
    'Function Exercise', '${NSD_KillTimer} Exercise', 'ShowWindow $HWNDPARENT ${SW_HIDE}',
    'FileOpen $Report "$EXEDIR\\result.txt" w',
    'StrCpy $PickerResult "D:\\Program Files"', 'Push 0', 'Call BrowseDirectory', 'Push browse', 'Call Capture',
    '${NSD_SetText} $DirectoryInput "D:\\Program Files (x86)\\"', 'Push shared', 'Call Capture',
    '${NSD_SetText} $DirectoryInput "D:\\开发 工具\\DSH"', 'Push typed', 'Call Capture',
    'StrCpy $PickerResult error', 'Push 0', 'Call BrowseDirectory', 'Push cancelled', 'Call Capture',
    'StrCpy $PickerResult "D:\\Program Files\\DSH"', 'Push 0', 'Call BrowseDirectory', 'Push dedicated', 'Call Capture',
    'CreateDirectory "$EXEDIR\\occupied\\resources"', 'CreateDirectory "$EXEDIR\\hidden only"',
    'FileOpen $0 "$EXEDIR\\hidden only\\leftover" w', 'FileClose $0', 'SetFileAttributes "$EXEDIR\\hidden only\\leftover" HIDDEN',
    'CreateDirectory "$EXEDIR\\empty"', 'StrCpy $Attempt 0', '${NSD_CreateTimer} TryDirectory 60', 'FunctionEnd',
    'Function TryDirectory', 'IfFileExists "$PLUGINSDIR\\package\\release\\host-download-approved" 0 +3', 'SetErrorLevel 3', 'Quit',
    '${If} $Attempt > 0', '${NSD_GetText} $DirectoryInput $R0', 'FileWriteUTF16LE $Report "rejected|$R0|$Warning$\\r$\\n"', '${EndIf}',
    '${If} $Attempt == 0', '${NSD_SetText} $DirectoryInput "D:\\"',
    '${ElseIf} $Attempt == 1', '${NSD_SetText} $DirectoryInput "relative"',
    '${ElseIf} $Attempt == 2', '${NSD_SetText} $DirectoryInput "$EXEDIR\\occupied"',
    '${ElseIf} $Attempt == 3', '${NSD_SetText} $DirectoryInput "$EXEDIR\\hidden only"',
    '${Else}', '${NSD_KillTimer} TryDirectory', '${NSD_SetText} $DirectoryInput "$EXEDIR\\empty"', '${EndIf}',
    'StrCpy $Warning ""', 'IntOp $Attempt $Attempt + 1',
    'System::Call \'user32::PostMessageW(p $HWNDPARENT, i ${WM_COMMAND}, p 1, p 0)\'', 'FunctionEnd', 'Section', 'SectionEnd',
  ].join('\n')
  const file = join(temp, 'page.nsi')
  await writeFile(file, '\ufeff' + script)
  const run = (exe, args) => {
    const result = spawnSync(exe, args, { cwd: temp, windowsHide: true, timeout: 15000, encoding: 'utf8' })
    assert.ifError(result.error)
    assert.equal(result.status, 0, result.stdout + result.stderr)
  }
  run(compiler, ['/V1', '/DOUTPUT_FILE=' + join(build, 'page.exe'), file])
  await copyFile(join(build, 'page.exe'), join(temp, 'page.exe'))
  run(join(temp, 'page.exe'), [])
  const rows = (await readFile(join(temp, 'result.txt'), 'utf16le')).trimEnd().split(/\r?\n/).map(line => line.split('|'))
  assert.deepEqual(rows[0], ['browse', 'D:\\Program Files', 'D:\\Program Files\\DSH', '', '将安装到 D:\\Program Files\\DSH'])
  assert.equal(rows[1][2], 'D:\\Program Files (x86)\\DSH')
  assert.equal(rows[1][3], '')
  for (const [kind, input, target, warning] of rows.slice(2, 4)) {
    assert.equal(input, 'D:\\开发 工具\\DSH', kind)
    assert.equal(target, input, kind)
    assert.equal(warning, '', kind)
  }
  assert.deepEqual(rows[4], ['dedicated', 'D:\\Program Files\\DSH', 'D:\\Program Files\\DSH', '', ''])
  assert.match(rows[5][2], /磁盘根目录/)
  assert.match(rows[6][2], /绝对路径/)
  for (const [row,folder] of [[rows[7],'occupied'],[rows[8],'hidden only']]) {
    assert.deepEqual(row.slice(0,2), ['rejected', join(temp,folder)])
    assert.match(row[2], /空文件夹/)
  }
  assert.deepEqual(rows[9], ['accepted', join(temp,'empty')])
})

test('native log allocation reports a writable unique directory and recovers from an unusable root', { skip: process.platform !== 'win32' }, async t => {
  const root = fileURLToPath(new URL('../../', import.meta.url))
  const compiler = await nsisToolchain(root)
  const build = await mkdtemp(join(root, '.build-cache', 'log-allocation-'))
  t.after(() => rm(build, { recursive: true, force: true }))
  const temp = await mkdtemp(join(tmpdir(), 'cannbot-logs-'))
  t.after(() => rm(temp, { recursive: true, force: true }))
  const setup = await readFile(join(root, 'installers/windows/setup.nsi'), 'utf8')
  const allocation = setup.match(/Function TryCreateRunDirectory\b[^]*?FunctionEnd/)[0]
  const script = [
    'Unicode true', 'RequestExecutionLevel user', 'SilentInstall silent', 'Name "Log allocation fixture"',
    'OutFile "${OUTPUT_FILE}"', 'Var RunRoot', allocation, 'Section',
    'FileOpen $R0 "$EXEDIR\\blocked" w', 'FileClose $R0', 'StrCpy $0 "$EXEDIR\\blocked\\child"',
    'Call TryCreateRunDirectory', 'FileOpen $R0 "$EXEDIR\\result" w',
    'FileWriteUTF16LE $R0 "$RunRoot$\\r$\\n"', 'StrCpy $0 "$EXEDIR\\日志"',
    'Call TryCreateRunDirectory', 'FileWriteUTF16LE $R0 "$RunRoot$\\r$\\n"',
    'StrCpy $RunRoot ""', 'Call TryCreateRunDirectory', 'FileWriteUTF16LE $R0 "$RunRoot"',
    'FileClose $R0', 'SectionEnd',
  ].join('\n')
  const source = join(temp, 'logs.nsi'), built = join(build, 'fixture.exe'), exe = join(temp, 'fixture.exe')
  await writeFile(source, '\ufeff' + script)
  const compiled = spawnSync(compiler, ['/V1', '/DOUTPUT_FILE=' + built, source], { windowsHide: true, encoding: 'utf8' })
  assert.equal(compiled.status, 0, compiled.stderr)
  await copyFile(built, exe)
  const run = spawnSync(exe, [], { windowsHide: true, timeout: 15000 })
  assert.equal(run.status, 0)
  const [blocked, first, second] = (await readFile(join(temp, 'result'), 'utf16le')).split('\r\n')
  assert.equal(blocked, '')
  assert.notEqual(first, second)
  for (const dir of [first, second]) {
    assert.equal(dir.startsWith(join(temp, '日志') + '\\'), true)
    assert.ok((await stat(join(dir, 'installation.log'))).isFile())
  }
})
