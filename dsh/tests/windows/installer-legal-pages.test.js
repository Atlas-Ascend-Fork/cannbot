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
import { execFileSync, spawnSync } from 'node:child_process'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { nsisToolchain } from '../../tools/nsis-toolchain.mjs'

test('the first native page requires both online agreements and supports retry and cancellation', { skip: process.platform !== 'win32' }, async t => {
  const root = fileURLToPath(new URL('../../', import.meta.url))
  const compiler = await nsisToolchain(root)
  const build = await mkdtemp(join(root, '.build-cache/legal-pages-'))
  const temp = await mkdtemp(join(tmpdir(), 'cannbot-legal-pages-'))
  t.after(() => Promise.all([build, temp].map(dir => rm(dir, {recursive: true, force: true, maxRetries: 3}))))
  const setup = await readFile(join(root, 'installers/windows/setup.nsi'), 'utf8')
  const fn = name => setup.match(new RegExp('^Function ' + name + '\\b[^]*?^FunctionEnd', 'm'))[0]
  const legal = (await readFile(join(root, 'installers/windows/legal-pages.nsh'), 'utf8'))
    .replaceAll('\r\n','\n')
    .replace(/^Function RenderHostDownloadNotice\b[^]*?^FunctionEnd/m, block =>
      block.replaceAll('  Pop $0', '  Pop $0\n  Push $0\n  Call MeasureHostText'))
    .replace('${NSD_CreateTimer} AgreementsReady 100','${NSD_CreateTimer} AgreementsReady 100\n  ${NSD_CreateTimer} InspectDownload 50')
    .replace('ready:\n  StrCpy $AgreementDirectory','ready:\n  ${NSD_KillTimer} InspectDownload\n  StrCpy $AgreementDirectory')
    .replace('EnableWindow $0 0\n  nsDialogs::Show','EnableWindow $0 0\n  ${NSD_CreateTimer} InspectAgreement 50\n  nsDialogs::Show')
  const names = ['user-agreement.txt','privacy-policy.txt'], lengths = []
  const directoryPage = fn('DirectoryShow').replace('nsDialogs::Show', '${NSD_CreateTimer} InspectHost 10\n  nsDialogs::Show')
  const originals = { 'user-agreement.txt': 'terms.md', 'privacy-policy.txt': 'privacy.md' }
  for (const name of names) {
    const text = (await readFile(join(root, '../.gitcode/portal/legal', originals[name]), 'utf8')).replace(/\r?\n/g, '\r\n')
    lengths.push(text.length)
    await writeFile(join(temp, name + '.utf16'), '\ufeff' + text, 'utf16le')
  }
  // Publish both documents together, simulate a failed request, or hold it pending.
  await writeFile(join(temp, 'agreements.ps1'), [
    "$dir = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'test-dir.txt'))",
    "if (Test-Path (Join-Path $dir 'cancel-pending')) {",
    "    [IO.File]::WriteAllText((Join-Path $dir 'child'), $PID.ToString())",
    "    Start-Sleep -Seconds 30",
    "}",
    "if ((Test-Path (Join-Path $dir 'offline')) -or ((Test-Path (Join-Path $dir 'retry')) -and -not (Test-Path (Join-Path $dir 'retried')))) { exit 1 }",
    "$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)",
    "[IO.File]::WriteAllText((Join-Path $root 'staged/version.json'), '{}')",
    "[IO.Directory]::Move((Join-Path $root 'staged'), (Join-Path $root 'legal'))",
  ].join('\n'))
  const script = [
    'Unicode true','RequestExecutionLevel user','Name "CANNBot legal page regression"',
    'AutoCloseWindow true','SetFont "Microsoft YaHei UI" 9','ManifestDPIAware true','OutFile "${OUTPUT_FILE}"','!include MUI2.nsh','!include nsDialogs.nsh',
    ...setup.match(/^Var \w+/gm),'!define MUI_CUSTOMFUNCTION_ABORT OnCancel',
    'Page custom AgreementDownloadShow AgreementDownloadLeave','Page custom AgreementShow AgreementLeave',
    'Page custom DirectoryShow DirectoryLeave','!insertmacro MUI_PAGE_INSTFILES',
    '!insertmacro MUI_LANGUAGE "SimpChinese"',legal, fn('StartBackgroundPowerShell'),fn('LoadDisclosureText'),fn('OnCancel'),fn('.onGUIEnd'),
    directoryPage, ...['DirectoryLeave','DirectoryChanged','UpdateDirectory','BrowseDirectory','ExistingConsentChanged'].map(fn),
    'Function .onInit','InitPluginsDir','StrCpy $PowerShell "$SYSDIR\\WindowsPowerShell\\v1.0\\powershell.exe"',
    'StrCpy $INSTDIR "$EXEDIR\\chosen folder"',
    'StrCpy $RunRoot "$EXEDIR"','StrCpy $AgreementDownload 0','StrCpy $ConsentValue 0',
    'IfFileExists "$EXEDIR\\reuse" 0 +2','StrCpy $ExistingExe "$EXEPATH"',
    'SetOutPath "$PLUGINSDIR\\package\\staged"',...names.map(name => 'File "' + join(temp,name+'.utf16') + '"'),
    'SetOutPath "$PLUGINSDIR\\package\\installers\\windows"','File "' + join(temp, 'agreements.ps1') + '"',
    'FileOpen $0 "$OUTDIR\\test-dir.txt" w','FileWriteUTF16LE /BOM $0 "$EXEDIR"','FileClose $0','FunctionEnd',
    'Function Buttons','GetDlgItem $R0 $HWNDPARENT 1','${NSD_GetText} $R0 $R1','GetDlgItem $R0 $HWNDPARENT 2',
    '${NSD_GetText} $R0 $R2','FileOpen $R3 "$EXEDIR\\observed" a','FileSeek $R3 0 END',
    'FileWriteUTF16LE $R3 "$R1|$R2$\\r$\\n"','FileClose $R3','FunctionEnd',
    'Function InspectHost','${NSD_KillTimer} InspectHost','Call Buttons',
    'IfFileExists "$PLUGINSDIR\\package\\release\\host-download-approved" 0 +3','SetErrorLevel 5','Quit',
    'StrCmp $ExistingExe "" +2','SendMessage $ExistingConsent ${BM_CLICK} 0 0',
    'IfFileExists "$EXEDIR\\cancel-a" 0 +3',
    "System::Call 'user32::PostMessageW(p $HWNDPARENT, i ${WM_COMMAND}, p 2, p 0)'",'Return',
    "System::Call 'user32::PostMessageW(p $HWNDPARENT, i ${WM_COMMAND}, p 1, p 0)'",'FunctionEnd',
    'Function MeasureHostText','Pop $R1','${NSD_GetText} $R1 $R0',
    "System::Call '*(i, i, i, i) p .R2'","System::Call 'user32::GetClientRect(p R1, p R2)'",
    "System::Call '*$R2(i, i, i .R3, i .R4)'","System::Call 'user32::GetDC(p R1) p .R5'",
    'SendMessage $R1 ${WM_GETFONT} 0 0 $R6',"System::Call 'gdi32::SelectObject(p R5, p R6) p .R7'",
    "System::Call 'user32::DrawTextW(p R5, w R0, i -1, p R2, i 0xC10)'",
    "System::Call '*$R2(i, i, i .R8, i .R9)'","System::Call 'gdi32::SelectObject(p R5, p R7)'",
    "System::Call 'user32::ReleaseDC(p R1, p R5)'",'System::Free $R2',
    'FileOpen $R2 "$EXEDIR\\host-layout" a','FileSeek $R2 0 END','FileWrite $R2 "$R3|$R4|$R8|$R9$\\r$\\n"','FileClose $R2','FunctionEnd',
    'Function InspectDownload',
    "System::Call 'user32::FindWindowExW(p $Dialog, p 0, w \"ComboBox\", p 0) p .r0'",
    'StrCmp $0 0 +3','SetErrorLevel 3','Quit',
    'IfFileExists "$EXEDIR\\child" 0 checkReady','${NSD_KillTimer} InspectDownload','Call Buttons',
    "System::Call 'user32::PostMessageW(p $HWNDPARENT, i ${WM_COMMAND}, p 2, p 0)'",'Return',
    'checkReady:','StrCmp $PageState "agreementFailed" +2','Return','Call Buttons',
    'IfFileExists "$EXEDIR\\retry" retryNow','${NSD_KillTimer} InspectDownload',
    "System::Call 'user32::PostMessageW(p $HWNDPARENT, i ${WM_COMMAND}, p 2, p 0)'",'Return',
    'retryNow:','FileOpen $R3 "$EXEDIR\\retried" w','FileClose $R3','${NSD_KillTimer} InspectDownload',
    "System::Call 'user32::PostMessageW(p $HWNDPARENT, i ${WM_COMMAND}, p 1, p 0)'",'FunctionEnd',
    'Function InspectAgreement','${NSD_KillTimer} InspectAgreement','Call Buttons',
    'Call InspectNotice',
    "System::Call '*(i, i, i, i) p .r0'",
    "System::Call 'user32::GetWindowRect(p $DisclosureSelect, p r0)'","System::Call '*$0(i, i, i, i .r1)'",
    "System::Call 'user32::GetWindowRect(p $DisclosureText, p r0)'","System::Call '*$0(i, i .r2, i, i .r3)'",
    "System::Call 'user32::GetWindowRect(p $AgreementCheckbox, p r0)'","System::Call '*$0(i, i .r4, i, i)'",
    'System::Free $0','IntOp $2 $2 - $1','IntOp $4 $4 - $3',
    'FileOpen $R3 "$EXEDIR\\geometry" w','FileWrite $R3 "$2|$4"','FileClose $R3',
    'SendMessage $DisclosureText ${WM_GETTEXTLENGTH} 0 0 $R1','${NSD_CB_SetSelectionIndex} $DisclosureSelect 1','Call SelectDisclosure',
    'SendMessage $DisclosureText ${WM_GETTEXTLENGTH} 0 0 $R2','FileOpen $R3 "$EXEDIR\\lengths" w',
    'FileWrite $R3 "$R1|$R2|$ConsentValue"','FileClose $R3',
    'GetDlgItem $R0 $HWNDPARENT 1','${NSD_GetState} $AgreementCheckbox $R1',
    "System::Call 'user32::IsWindowEnabled(p R0) i .R2'",
    'SendMessage $AgreementCheckbox ${BM_CLICK} 0 0',"System::Call 'user32::IsWindowEnabled(p R0) i .R3'",
    'SendMessage $AgreementCheckbox ${BM_CLICK} 0 0',"System::Call 'user32::IsWindowEnabled(p R0) i .R4'",
    'FileOpen $R5 "$EXEDIR\\checkbox" w','FileWrite $R5 "$R1|$R2|$R3|$R4"','FileClose $R5',
    'IfFileExists "$EXEDIR\\cancel-b" 0 +3',
    "System::Call 'user32::PostMessageW(p $HWNDPARENT, i ${WM_COMMAND}, p 2, p 0)'",'Return',
    'SendMessage $AgreementCheckbox ${BM_CLICK} 0 0',
    "System::Call 'user32::PostMessageW(p $HWNDPARENT, i ${WM_COMMAND}, p 1, p 0)'",'FunctionEnd',
    'Function InspectNotice',
    'StrCpy $R0 "* 请您特别注意《CANNBot 用户协议》第十条（免责声明）与第十一条（责任限制）"',
    "System::Call 'user32::FindWindowExW(p $Dialog, p 0, w \"Static\", w R0) p .r0'",
    "System::Call '*(i, i, i, i) p .r1'","System::Call 'user32::GetClientRect(p r0, p r1)'","System::Call '*$1(i, i, i, i .r2)'",
    "System::Call 'user32::GetDC(p r0) p .r3'",'SendMessage $0 ${WM_GETFONT} 0 0 $4',
    "System::Call 'gdi32::SelectObject(p r3, p r4) p .r5'","System::Call 'user32::DrawTextW(p r3, w R0, i -1, p r1, i 0xC10) i .r6'",
    "System::Call 'gdi32::SelectObject(p r3, p r5)'","System::Call 'user32::ReleaseDC(p r0, p r3)'",
    "System::Call 'user32::GetWindowRect(p r0, p r1)'","System::Call '*$1(i, i .r3, i, i .r4)'",
    "System::Call 'user32::GetWindowRect(p $DisclosureText, p r1)'","System::Call '*$1(i, i, i, i .r5)'",
    "System::Call 'user32::GetWindowRect(p $AgreementCheckbox, p r1)'","System::Call '*$1(i, i .r7, i, i)'",
    'System::Free $1','FileOpen $R3 "$EXEDIR\\notice" w','FileWrite $R3 "$2|$6|$5|$3|$4|$7"','FileClose $R3','FunctionEnd',
    'Section','FileOpen $R3 "$EXEDIR\\apply" w','FileWrite $R3 "$ConsentValue"','FileClose $R3',
    'IfFileExists "$PLUGINSDIR\\package\\release\\host-download-approved" 0 +3','FileOpen $R3 "$EXEDIR\\host-approved" w','FileClose $R3','SectionEnd',
  ].join('\n')
  const input = join(temp,'fixture.nsi'), built = join(build,'fixture.exe')
  await writeFile(input, '\ufeff'+script)
  execFileSync(compiler, ['/V1','/DOUTPUT_FILE='+built,input], {windowsHide: true})
  for (const mode of ['cancel-pending','offline','retry','cancel-b','cancel-a','reuse','fresh']) {
    const dir = join(temp, mode), exe = join(dir,'fixture.exe')
    await mkdir(dir); await copyFile(built,exe)
    await writeFile(join(dir,mode),'')
    const run = spawnSync(exe, [], {cwd: dir, windowsHide: true, timeout: 15000})
    assert.ifError(run.error)
    const completes = ['reuse','fresh','retry'].includes(mode)
    assert.equal(run.status, completes ? 0 : 1, mode)
    const buttons = (await readFile(join(dir,'observed'),'utf16le')).trim().split('\r\n')
    const expected = []
    if (mode === 'offline' || mode === 'retry') expected.push('重试|退出')
    if (mode === 'cancel-pending') expected.push('获取中|取消安装')
    else if (mode !== 'offline') expected.push('下一步|取消安装')
    if (['cancel-a','fresh','retry'].includes(mode)) expected.push('继续下载|取消安装')
    if (mode === 'reuse') expected.push('开始安装(&I)|取消(&C)')
    assert.deepEqual(buttons, expected)
    if (['cancel-a','fresh','retry'].includes(mode)) {
      const rows = (await readFile(join(dir,'host-layout'), 'utf8')).trim().split('\r\n')
      assert.equal(rows.length, 4)
      for (const row of rows) {
        const [width,height,textWidth,textHeight] = row.split('|').map(Number)
        assert.ok(textWidth > 0 && textHeight > 0 && textWidth <= width && textHeight <= height, 'Clipped host notice: ' + row)
      }
    } else await assert.rejects(readFile(join(dir,'host-layout')), {code:'ENOENT'})
    if (['fresh','retry'].includes(mode)) await readFile(join(dir,'host-approved'))
    else await assert.rejects(readFile(join(dir,'host-approved')), {code:'ENOENT'})
    if (mode !== 'cancel-pending' && mode !== 'offline') {
      assert.equal(await readFile(join(dir,'lengths'),'utf8'), lengths.join('|')+'|0')
      assert.equal(await readFile(join(dir,'checkbox'),'utf8'), '0|0|1|0')
      const [textGap, checkboxGap] = (await readFile(join(dir,'geometry'),'utf8')).split('|').map(Number)
      assert.equal(textGap, 0, 'the closed selector touches the text box')
      assert.ok(checkboxGap >= 0, 'the text box leaves room for the consent checkbox')
      const [labelHeight, requiredHeight, bodyBottom, noteTop, noteBottom, checkboxTop] =
        (await readFile(join(dir,'notice'),'utf8')).split('|').map(Number)
      assert.ok(requiredHeight > 0 && labelHeight >= requiredHeight, `clause reminder needs ${requiredHeight}px of ${labelHeight}px`)
      assert.ok(bodyBottom <= noteTop && noteBottom <= checkboxTop, 'the reminder sits between the text and consent')
    }
    if (completes) assert.equal(await readFile(join(dir,'apply'),'utf8'),'1')
    else await assert.rejects(readFile(join(dir,'apply')),{code:'ENOENT'})
    if (mode === 'cancel-pending') {
      const pid = Number(await readFile(join(dir,'child'),'utf8'))
      assert.throws(() => process.kill(pid, 0), {code:'ESRCH'})
    } else await assert.rejects(readFile(join(dir,'child')), {code:'ENOENT'})
  }
})
