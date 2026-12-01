; Copyright (c) 2026 Huawei Technologies Co., Ltd.
; This program is free software, you can redistribute it and/or modify it under the terms and conditions of
; CANN Open Software License Agreement Version 2.0 (the "License").
; Please refer to the License for details. You may not use this file except in compliance with the License.
; THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
; INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
; See LICENSE in the root of the software repository for the full text of the License.

Unicode true
ManifestDPIAware true
RequestExecutionLevel user
SetCompressor zlib
Name "CANNBot工作台"
Caption "CANNBot工作台 安装向导"
OutFile "${OUTPUT}"
InstallDir "$LOCALAPPDATA\Programs\CANNBot"
BrandingText "CANNBot工作台"
ShowInstDetails show
SetFont "Microsoft YaHei UI" 9
!include MUI2.nsh
!include nsDialogs.nsh
!include FileFunc.nsh
!include Win\COM.nsh
!include LogicLib.nsh
!include StrFunc.nsh
${StrStr}
!define MUI_ICON "${ASSETS}\setup-icon.ico"
!define MUI_HEADERIMAGE
!define MUI_HEADERIMAGE_RIGHT
!define MUI_HEADERIMAGE_BITMAP "${ASSETS}\header.bmp"
!define MUI_WELCOMEFINISHPAGE_BITMAP "${ASSETS}\sidebar.bmp"
!define MUI_BGCOLOR FFFFFF
!define MUI_TEXTCOLOR 242424
!define MUI_INSTFILESPAGE_COLORS "242424 FFFFFF"
!define MUI_CUSTOMFUNCTION_ABORT OnCancel

Var Dialog
Var Consent
Var ConsentValue
Var ExistingExe
Var InstalledExe
Var RunRoot
Var Running
Var Phase
Var Action
Var PageState
Var SetupStep
Var FailureMessage
Var LogPath
Var StartupError
Var StartTicks
Var PowerShell
Var WorkerHandle
Var ProgressBar
Var BusyBar
Var ProgressLabel
Var ActivityBox
Var ActivitySize
Var ExtractDirectory
Var DisclosureText
Var DisclosureBrowser
Var DisclosureSelect
Var DisclosurePath
Var DisclosureUrl
Var DocumentIndex
Var DirectoryInput
Var DirectoryHint
Var ExistingConsent
Var ExistingConsentValue

Page custom BootstrapShow BootstrapLeave
Page custom WelcomeShow WelcomeLeave
Page custom DirectoryShow DirectoryLeave
Page custom SetupShow SetupLeave
!define MUI_PAGE_CUSTOMFUNCTION_PRE SkipInstFiles
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_TITLE "CANNBot工作台安装完成"
!define MUI_FINISHPAGE_TEXT "已安装 CANNBot工作台，可创建工作区或连接远程服务器。$\r$\n$\r$\n点击“完成”应用以下选项。"
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_TEXT "启动 CANNBot工作台"
!define MUI_FINISHPAGE_RUN_FUNCTION LaunchWorkbench
!define MUI_FINISHPAGE_SHOWREADME
!define MUI_FINISHPAGE_SHOWREADME_TEXT "创建桌面快捷方式"
!define MUI_FINISHPAGE_SHOWREADME_FUNCTION CreateDesktopShortcut
!define MUI_FINISHPAGE_NOREBOOTSUPPORT
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_LANGUAGE "SimpChinese"

Function .onInit
  SetShellVarContext current
  StrCpy $ConsentValue ${BST_UNCHECKED}
  StrCpy $ExistingConsentValue ${BST_UNCHECKED}
  StrCpy $DocumentIndex 0
  InitPluginsDir
  ${GetParameters} $0
  ClearErrors
  ${GetOptions} $0 "/EXTRACTONLY=" $ExtractDirectory
  ${IfNot} ${Errors}
    ; A fresh destination is required: extraction never overwrites user files.
    ${GetRoot} $ExtractDirectory $1
    ${If} $1 == ""
      SetErrorLevel 2
      Quit
    ${EndIf}
    IfFileExists "$ExtractDirectory" 0 +3
      SetErrorLevel 2
      Quit
    SetOutPath "$ExtractDirectory\package"
    File /r "${PAYLOAD}\*"
    SetErrorLevel 0
    Quit
  ${EndIf}
  IfSilent 0 +3
    SetErrorLevel 2
    Quit
  System::Call 'kernel32::CreateMutexW(p 0, i 0, w "Local\CANNBot.Workbench.Setup") p .r1 ?e'
  Pop $0
  ${If} $0 == 183
    MessageBox MB_ICONINFORMATION "另一个 CANNBot 安装向导正在运行，请先完成该次安装。"
    SetErrorLevel 1
    Quit
  ${EndIf}
  SetOutPath "$PLUGINSDIR\package"
  File /r "${PAYLOAD}\*"
  ; NSIS runs as x86. Use native PowerShell for x64 registry entries and tar.exe.
  StrCpy $PowerShell "$SYSDIR\WindowsPowerShell\v1.0\powershell.exe"
  IfFileExists "$WINDIR\Sysnative\WindowsPowerShell\v1.0\powershell.exe" 0 +2
    StrCpy $PowerShell "$WINDIR\Sysnative\WindowsPowerShell\v1.0\powershell.exe"
FunctionEnd

Function .onGUIEnd
  ; Release the extraction directory before NSIS removes its temporary tree.
  SetOutPath "$TEMP"
FunctionEnd

Function LoadWelcomeData
  StrCpy $StartupError ""
  StrCpy $LogPath "$PLUGINSDIR\startup.log"
  nsExec::ExecToStack '"$PowerShell" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$PLUGINSDIR\package\installers\windows\install-all.ps1" -InspectPath "$PLUGINSDIR\detected.ini"'
  Pop $0
  Pop $1
  ${If} $0 != 0
    StrCpy $StartupError "无法读取本机安装信息。请确认 Windows PowerShell 可以运行，然后重试。"
    Goto startupFailed
  ${EndIf}
  ReadINIStr $ExistingExe "$PLUGINSDIR\detected.ini" "setup" "executable"
  Banner::show /NOUNLOAD "正在获取版本和安装协议…"
  nsExec::ExecToStack /TIMEOUT=240000 '"$PowerShell" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$PLUGINSDIR\package\installers\windows\release.ps1" -Action prepare -DshExecutable "$ExistingExe" -StartupDetail "$PLUGINSDIR\startup-detail.ini"'
  Pop $0
  Pop $1
  Banner::destroy
  ${If} $0 != 0
    ReadINIStr $2 "$PLUGINSDIR\startup-detail.ini" "error" "message"
    ${If} $2 != ""
      StrCpy $1 $2
    ${EndIf}
    ${StrStr} $2 $1 "HTTP 429"
    ${If} $2 != ""
      StrCpy $StartupError "下载站暂时限制了请求次数，请稍后重试。"
    ${Else}
      StrCpy $StartupError "请检查网络或代理设置后重试。"
    ${EndIf}
    Goto startupFailed
  ${EndIf}
  ${If} $ExistingExe != ""
    ${GetParent} $ExistingExe $INSTDIR
  ${EndIf}
  Return
startupFailed:
  FileOpen $0 $LogPath w
  FileWriteUTF16LE /BOM $0 "$StartupError$\r$\n$1"
  FileClose $0
  StrCpy $StartupError "$StartupError$\r$\n$1"
FunctionEnd

Function OpenDisclosureBrowser
  Pop $0
  ${If} $DisclosureUrl == ""
    Return
  ${EndIf}
  ClearErrors
  ExecShell "open" "$DisclosureUrl"
  ${If} ${Errors}
    MessageBox MB_ICONEXCLAMATION "无法打开默认浏览器，请复制以下地址查看原文：$\r$\n$DisclosureUrl"
  ${EndIf}
FunctionEnd


Function LoadDisclosureText
  ; Read the complete UTF-16 file into a native edit control. Do not truncate
  ; full license texts to NSIS's per-string length limit.
  System::Call 'kernel32::CreateFileW(w "$DisclosurePath", i 0x80000000, i 1, p 0, i 3, i 0, p 0) p .r0'
  ${If} $0 == -1
    MessageBox MB_ICONSTOP "安装告知文件不可用，请重新下载安装包。"
    Quit
  ${EndIf}
  System::Call 'kernel32::GetFileSize(p r0, p 0) i .r1'
  ${If} $1 < 2
  ${OrIf} $1 > 2097152
    System::Call 'kernel32::CloseHandle(p r0)'
    MessageBox MB_ICONSTOP "安装告知文件无效，请重新下载安装包。"
    Quit
  ${EndIf}
  IntOp $2 $1 + 2
  System::Alloc $2
  Pop $2
  ${If} $2 == 0
    System::Call 'kernel32::CloseHandle(p r0)'
    MessageBox MB_ICONSTOP "内存不足，无法读取安装告知。"
    Quit
  ${EndIf}
  System::Call 'kernel32::ReadFile(p r0, p r2, i r1, *i .r4, p 0) i .r3'
  System::Call 'kernel32::CloseHandle(p r0)'
  ${If} $3 == 0
  ${OrIf} $4 != $1
    System::Free $2
    MessageBox MB_ICONSTOP "无法读取完整安装告知，请重新下载安装包。"
    Quit
  ${EndIf}
  IntOp $3 $2 + 2
  SendMessage $DisclosureText ${EM_SETLIMITTEXT} 0x7ffffffe 0
  SendMessage $DisclosureText ${WM_SETTEXT} 0 $3
  System::Free $2
FunctionEnd

Function BootstrapShow
  IfFileExists "$PLUGINSDIR\package\installation-documents\index.ini" 0 +2
    Abort
  Call LoadWelcomeData
  ${If} $StartupError == ""
    Abort
  ${EndIf}
  !insertmacro MUI_HEADER_TEXT "检查安装来源" "获取当前版本和安装协议后可以继续。"
  nsDialogs::Create 1018
  Pop $Dialog
  ${NSD_CreateLabel} 0 8u 100% 45u "$StartupError"
  Pop $ProgressLabel
  ${NSD_CreateButton} 0 62u 66u 16u "查看日志"
  Pop $0
  ${NSD_OnClick} $0 ViewLog
  StrCpy $PageState failed
  GetDlgItem $0 $HWNDPARENT 2
  SendMessage $0 ${WM_SETTEXT} 0 "STR:退出"
  GetDlgItem $0 $HWNDPARENT 1
  SendMessage $0 ${WM_SETTEXT} 0 "STR:重试"
  nsDialogs::Show
FunctionEnd

Function BootstrapLeave
  Call LoadWelcomeData
  ${If} $StartupError != ""
    ${NSD_SetText} $ProgressLabel "$StartupError"
    Abort
  ${EndIf}
FunctionEnd

Function WelcomeShow
  StrCpy $PageState ""
  GetDlgItem $0 $HWNDPARENT 2
  SendMessage $0 ${WM_SETTEXT} 0 "STR:$(^CancelBtn)"
  !insertmacro MUI_HEADER_TEXT "欢迎安装 CANNBot" "基于开源的 harness 软件，接入 CANNBot 插件，$\r$\n一站式完成算子开发"
  nsDialogs::Create 1018
  Pop $Dialog
  ; The page keeps the standard gray background. Only document contents are white.
  ${NSD_CreateDropList} 0 0 100% 90u ""
  Pop $DisclosureSelect
  ReadINIStr $R0 "$PLUGINSDIR\package\installation-documents\index.ini" "documents" "count"
  StrCpy $R1 0
  ${DoWhile} $R1 < $R0
    ReadINIStr $R2 "$PLUGINSDIR\package\installation-documents\index.ini" "$R1" "title"
    ${NSD_CB_AddString} $DisclosureSelect $R2
    IntOp $R1 $R1 + 1
  ${Loop}
  ${NSD_CB_SetSelectionIndex} $DisclosureSelect $DocumentIndex
  ${NSD_OnChange} $DisclosureSelect DisclosureChanged
  nsDialogs::CreateControl EDIT ${WS_CHILD}|${WS_VISIBLE}|${WS_TABSTOP}|${WS_VSCROLL}|${ES_MULTILINE}|${ES_READONLY}|${ES_AUTOVSCROLL} ${WS_EX_CLIENTEDGE} 0 22u 100% 86u ""
  Pop $DisclosureText
  SetCtlColors $DisclosureText 242424 FFFFFF
  ${NSD_CreateLink} 210u 112u 90u 12u "查看在线原文"
  Pop $DisclosureBrowser
  ${NSD_OnClick} $DisclosureBrowser OpenDisclosureBrowser
  ${NSD_CreateCheckbox} 0 128u 100% 12u "我同意用户协议，并已阅读隐私政策和开源软件声明"
  Pop $Consent
  ${NSD_SetState} $Consent $ConsentValue
  ${NSD_OnClick} $Consent ConsentChanged
  Call SelectDisclosure
  Call UpdateConsent
  nsDialogs::Show
FunctionEnd

Function DisclosureChanged
  Pop $0
  Call SelectDisclosure
FunctionEnd

Function SelectDisclosure
  ${NSD_CB_GetSelectionIndex} $DisclosureSelect $DocumentIndex
  ReadINIStr $0 "$PLUGINSDIR\package\installation-documents\index.ini" "$DocumentIndex" "file"
  StrCpy $DisclosurePath "$PLUGINSDIR\package\installation-documents\$0"
  ReadINIStr $DisclosureUrl "$PLUGINSDIR\package\installation-documents\index.ini" "$DocumentIndex" "url"
  ${If} $DisclosureUrl == ""
    ShowWindow $DisclosureBrowser ${SW_HIDE}
  ${Else}
    ShowWindow $DisclosureBrowser ${SW_SHOW}
  ${EndIf}
  Call LoadDisclosureText
  SendMessage $DisclosureText ${EM_SETSEL} 0 0
  SendMessage $DisclosureText ${EM_SCROLLCARET} 0 0
FunctionEnd

Function ConsentChanged
  Pop $0
  Call UpdateConsent
FunctionEnd

Function UpdateConsent
  ${NSD_GetState} $Consent $ConsentValue
  GetDlgItem $0 $HWNDPARENT 1
  EnableWindow $0 $ConsentValue
FunctionEnd

Function WelcomeLeave
  ${If} $ConsentValue != ${BST_CHECKED}
    Abort
  ${EndIf}
FunctionEnd

Function DirectoryShow
  StrCpy $PageState ""
  GetDlgItem $0 $HWNDPARENT 2
  SendMessage $0 ${WM_SETTEXT} 0 "STR:$(^CancelBtn)"
  !insertmacro MUI_HEADER_TEXT "安装位置" "确认安装方式及程序位置。"
  nsDialogs::Create 1018
  Pop $Dialog
  ${If} $ExistingExe != ""
    ${NSD_CreateLabel} 0 0 100% 36u "检测到您已安装 DeepSeek Harness。$\r$\nCANNBot工作台将以插件的形式扩展现有 DeepSeek Harness 软件。"
    Pop $0
    ${NSD_CreateLabel} 0 48u 100% 12u "DeepSeek Harness 安装位置"
    Pop $0
    ${NSD_CreateText} 0 64u 100% 14u "$INSTDIR"
    Pop $DirectoryInput
    SendMessage $DirectoryInput ${EM_SETREADONLY} 1 0
    ${NSD_CreateCheckbox} 0 105u 100% 26u "我同意在现有 DeepSeek Harness 中安装 CANNBot工作台插件"
    Pop $ExistingConsent
    ${NSD_SetState} $ExistingConsent $ExistingConsentValue
    ${NSD_OnClick} $ExistingConsent ExistingConsentChanged
  ${Else}
    ${NSD_CreateLabel} 0 0 100% 42u "CANNBot工作台当前以 DeepSeek Harness 插件形式提供。$\r$\n下面将先下载安装 DeepSeek Harness，再接入 CANNBot 插件。$\r$\n请选择 DeepSeek Harness 的安装文件夹。"
    Pop $0
    ${NSD_CreateLabel} 0 55u 100% 12u "目标文件夹"
    Pop $0
    ${NSD_CreateDirRequest} 0 71u 225u 14u "$INSTDIR"
    Pop $DirectoryInput
    ${NSD_OnChange} $DirectoryInput DirectoryChanged
    ${NSD_CreateBrowseButton} 235u 70u 65u 16u "浏览…"
    Pop $0
    ${NSD_OnClick} $0 BrowseDirectory
    ${NSD_CreateLabel} 0 96u 100% 24u ""
    Pop $DirectoryHint
  ${EndIf}
  GetDlgItem $0 $HWNDPARENT 1
  SendMessage $0 ${WM_SETTEXT} 0 "STR:开始安装(&I)"
  Call UpdateDirectory
  nsDialogs::Show
FunctionEnd

Function ExistingConsentChanged
  Pop $0
  ${NSD_GetState} $ExistingConsent $ExistingConsentValue
  Call UpdateDirectory
FunctionEnd

Function DirectoryChanged
  Pop $0
  Call UpdateDirectory
FunctionEnd

Function BrowseDirectory
  Pop $0
  ${NSD_GetText} $DirectoryInput $0
  nsDialogs::SelectFolderDialog "选择 DeepSeek Harness 安装文件夹" "$0"
  Pop $0
  ${If} $0 != error
    ; WM_SETTEXT synchronously triggers DirectoryChanged, which uses $0.
    ; The edit control is the source of truth for both typing and browsing.
    ${NSD_SetText} $DirectoryInput "$0"
  ${EndIf}
FunctionEnd

Function UpdateDirectory
  ${If} $ExistingExe != ""
    GetDlgItem $0 $HWNDPARENT 1
    EnableWindow $0 $ExistingConsentValue
  ${Else}
    ${NSD_GetText} $DirectoryInput $INSTDIR
    ; NSIS strips trailing separators when assigning its special $INSTDIR variable.
    StrCpy $0 $INSTDIR "" 1
    ${If} $0 == ":\Program Files"
    ${OrIf} $0 == ":\Program Files (x86)"
      StrCpy $INSTDIR "$INSTDIR\DSH"
      ${NSD_SetText} $DirectoryHint "将安装到 $INSTDIR"
    ${Else}
      ${NSD_SetText} $DirectoryHint ""
    ${EndIf}
    GetDlgItem $0 $HWNDPARENT 1
    ${If} $INSTDIR == ""
      EnableWindow $0 0
    ${Else}
      EnableWindow $0 1
    ${EndIf}
  ${EndIf}
FunctionEnd

Function DirectoryLeave
  ${If} $ExistingExe != ""
  ${AndIf} $ExistingConsentValue != ${BST_CHECKED}
    Abort
  ${EndIf}
  ${If} $ExistingExe == ""
    Call UpdateDirectory
    ${NSD_GetText} $DirectoryInput $0
    StrCpy $1 $0 2 1
    System::Call 'shlwapi::PathGetDriveNumberW(w r0) i .r2'
    ${If} $1 != ":\"
    ${OrIf} $2 < 0
      MessageBox MB_ICONEXCLAMATION "请输入本机磁盘上的绝对路径，例如 D:\Program Files\DSH。"
      Abort
    ${EndIf}
    StrLen $0 $INSTDIR
    ${If} $0 <= 3
      MessageBox MB_ICONEXCLAMATION "所选位置是磁盘根目录，请选择盘内的文件夹。"
      Abort
    ${EndIf}
  ${EndIf}
FunctionEnd

Function SetupShow
  !insertmacro MUI_HEADER_TEXT "安装环境检查" "第 1 步，共 3 步"
  nsDialogs::Create 1018
  Pop $Dialog
  ${NSD_CreateLabel} 0 2u 100% 28u "正在检查本机环境…"
  Pop $ProgressLabel
  nsDialogs::CreateControl "msctls_progress32" ${WS_CHILD} ${WS_EX_CLIENTEDGE} 0 31u 100% 10u ""
  Pop $ProgressBar
  System::Call 'uxtheme::SetWindowTheme(p $ProgressBar, w "", w "")'
  SendMessage $ProgressBar ${PBM_SETRANGE32} 0 100
  SendMessage $ProgressBar ${PBM_SETBKCOLOR} 0 0xE2E2E2
  SendMessage $ProgressBar ${PBM_SETBARCOLOR} 0 0x251B8E
  ; PBS_MARQUEE is for commands and transfers without a measurable total.
  nsDialogs::CreateControl "msctls_progress32" ${WS_CHILD}|${WS_VISIBLE}|0x08 ${WS_EX_CLIENTEDGE} 0 31u 100% 10u ""
  Pop $BusyBar
  System::Call 'uxtheme::SetWindowTheme(p $BusyBar, w "", w "")'
  SendMessage $BusyBar ${PBM_SETBKCOLOR} 0 0xE2E2E2
  SendMessage $BusyBar ${PBM_SETBARCOLOR} 0 0x251B8E
  ; Negative heights are relative to the whole page. Subtract the top offset
  ; and bottom margin so both ends of the native scrollbar remain visible.
  nsDialogs::CreateControl "EDIT" ${WS_CHILD}|${WS_VISIBLE}|${WS_TABSTOP}|${WS_VSCROLL}|${ES_MULTILINE}|${ES_READONLY}|${ES_AUTOVSCROLL} ${WS_EX_CLIENTEDGE} 0 46u 100% -48u ""
  Pop $ActivityBox
  StrCpy $ActivitySize 0
  StrCpy $PageState busy
  GetDlgItem $0 $HWNDPARENT 1
  SendMessage $0 ${WM_SETTEXT} 0 "STR:检查中"
  EnableWindow $0 0
  GetDlgItem $0 $HWNDPARENT 3
  EnableWindow $0 0
  ; Paint the check page before an immediate startup error can open a modal.
  ${NSD_CreateTimer} BeginEnvironmentCheck 30
  nsDialogs::Show
FunctionEnd

Function BeginEnvironmentCheck
  ${NSD_KillTimer} BeginEnvironmentCheck
  StrCpy $Action Prepare
  Call StartWorker
FunctionEnd

Function ViewLog
  Pop $0
  Call OpenSetupLog
FunctionEnd

Function OpenSetupLog
  IfFileExists "$LogPath" 0 missing
  ExecShell "open" "notepad.exe" '"$LogPath"'
  Return
missing:
  MessageBox MB_ICONINFORMATION "暂时无法读取日志文件。"
FunctionEnd

; Show a bounded tail of the UTF-16 activity stream. The worker flushes each
; record; sharing the file lets the viewer read while a command is still running.
Function RefreshActivity
  System::Call 'kernel32::CreateFileW(w "$RunRoot\activity.log", i 0x80000000, i 7, p 0, i 3, i 0, p 0) p .r0'
  ${If} $0 == -1
    Return
  ${EndIf}
  System::Call 'kernel32::GetFileSize(p r0, p 0) i .r1'
  ${If} $1 <= 2
  ${OrIf} $1 == $ActivitySize
    Goto closeActivity
  ${EndIf}
  ; Do not move the viewport or overwrite a selection while the user reads or copies.
  SendMessage $ActivityBox ${EM_GETSEL} 0 0 $2
  IntOp $3 $2 & 0xFFFF
  IntOp $2 $2 >> 16
  ${If} $2 != $3
    Goto closeActivity
  ${EndIf}
  System::Call '*(i 28, i 7, i 0, i 0, i 0, i 0, i 0) p .r2'
  System::Call 'user32::GetScrollInfo(p $ActivityBox, i 1, p r2) i .r3'
  System::Call '*$2(i, i, i, i .r4, i .r5, i .r6)'
  System::Free $2
  IntOp $6 $6 + $5
  ${If} $3 != 0
  ${AndIf} $5 > 0
  ${AndIf} $6 <= $4
    Goto closeActivity
  ${EndIf}
  StrCpy $2 2 ; skip the BOM
  ${If} $1 > 32770
    IntOp $2 $1 - 32768
  ${EndIf}
  System::Call 'kernel32::SetFilePointer(p r0, i r2, p 0, i 0) i .r3'
  IntOp $4 $1 - $2
  IntOp $5 $4 + 2
  System::Alloc $5
  Pop $5
  System::Call 'kernel32::ReadFile(p r0, p r5, i r4, *i .r6, p 0) i .r3'
  ${If} $3 != 0
  ${AndIf} $6 == $4
    IntOp $7 $5 + $6
    System::Call '*$7(&i2 0)'
    StrCpy $7 $5
    ${If} $2 > 2
      System::Call 'shlwapi::StrChrW(p r5, i 10) p .r8'
      ${If} $8 != 0
        IntOp $7 $8 + 2
      ${EndIf}
    ${EndIf}
    SendMessage $ActivityBox ${WM_SETTEXT} 0 $7
    SendMessage $ActivityBox ${EM_SETSEL} 0x7FFFFFFF 0x7FFFFFFF
    SendMessage $ActivityBox ${EM_SCROLLCARET} 0 0
    StrCpy $ActivitySize $1
  ${EndIf}
  System::Free $5
closeActivity:
  System::Call 'kernel32::CloseHandle(p r0)'
FunctionEnd

Function SetupLeave
  ${If} $PageState == "complete"
    Return
  ${ElseIf} $PageState == "failed"
    StrCpy $Action Prepare
    Call StartWorker
  ${EndIf}
  Abort
FunctionEnd

; $0 is a candidate log root. Only publish a run directory after a write succeeds.
Function TryCreateRunDirectory
  CreateDirectory "$0"
  System::Call 'ole32::CoCreateGuid(g .r1) i .r2'
  StrCmp $2 0 0 done
  StrCpy $1 "$0\$1"
  System::Call 'kernel32::CreateDirectoryW(w r1, p 0) i .r2'
  StrCmp $2 0 done
  ClearErrors
  FileOpen $2 "$1\installation.log" a
  IfErrors unusable
  FileClose $2
  StrCpy $RunRoot "$1"
  Return
unusable:
  RMDir "$1"
done:
FunctionEnd

Function StartWorker
  StrCpy $PageState "busy"
  StrCpy $Phase ""
  StrCpy $WorkerHandle 0
  StrCpy $StartTicks 0
  GetDlgItem $0 $HWNDPARENT 2
  SendMessage $0 ${WM_SETTEXT} 0 "STR:$(^CancelBtn)"
  GetDlgItem $0 $HWNDPARENT 1
  EnableWindow $0 0
  GetDlgItem $0 $HWNDPARENT 3
  EnableWindow $0 0
  ShowWindow $ProgressBar ${SW_HIDE}
  ShowWindow $BusyBar ${SW_SHOW}
  SendMessage $BusyBar ${PBM_SETMARQUEE} 1 45
  ${If} $Action == "Apply"
    StrCpy $SetupStep 3
    !insertmacro MUI_HEADER_TEXT "安装 CANNBot工作台" "第 3 步，共 3 步"
    GetDlgItem $0 $HWNDPARENT 1
    SendMessage $0 ${WM_SETTEXT} 0 "STR:安装中"
    ${NSD_SetText} $ProgressLabel "正在复核运行环境…"
  ${Else}
    StrCpy $SetupStep 1
    !insertmacro MUI_HEADER_TEXT "安装环境检查" "第 1 步，共 3 步"
    GetDlgItem $0 $HWNDPARENT 1
    SendMessage $0 ${WM_SETTEXT} 0 "STR:检查中"
    ${NSD_SetText} $ProgressLabel "正在检查本机环境…"
  ${EndIf}
  ${If} $RunRoot == ""
    StrCpy $0 "$LOCALAPPDATA\CANNBot\Installer"
    Call TryCreateRunDirectory
    ${If} $RunRoot == ""
      StrCpy $0 "$TEMP\CANNBot\Installer"
      Call TryCreateRunDirectory
      StrCmp $RunRoot "" directoryFailed
    ${EndIf}
  ${EndIf}
  StrCpy $LogPath "$RunRoot\installation.log"
  Delete "$RunRoot\result.ini"
  Delete "$RunRoot\worker.ini"
  ; Never accept a previous attempt's result when another process holds the file.
  IfFileExists "$RunRoot\result.ini" stateLocked
  IfFileExists "$RunRoot\worker.ini" stateLocked
  Delete "$RunRoot\progress.json.ini"
  Delete "$RunRoot\progress.json.cancel"
  ClearErrors
  Exec '"$PowerShell" -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "$PLUGINSDIR\package\installers\windows\setup-worker.ps1" -RunRoot "$RunRoot" -InstallDirectory "$INSTDIR" -Action $Action'
  IfErrors launchFailed
  StrCpy $Running 1
  ${NSD_CreateTimer} PollWorker 250
  Return
directoryFailed:
  StrCpy $RunRoot ""
  StrCpy $LogPath "$PLUGINSDIR\startup.log"
  StrCpy $0 "无法写入安装日志。请确认当前用户可写入以下任一目录后重试：$\r$\n$LOCALAPPDATA\CANNBot\Installer$\r$\n$TEMP\CANNBot\Installer"
  FileOpen $1 $LogPath w
  FileWriteUTF16LE /BOM $1 "$0"
  FileClose $1
  Call ShowFailure
  Return
launchFailed:
  StrCpy $0 "无法启动安装程序。请确认 Windows PowerShell 可以运行，然后重试。"
  Call LogWorkerFailure
  Call ShowFailure
  Return
stateLocked:
  StrCpy $0 "上一次检查的临时文件仍被占用。请关闭占用该目录的程序，再点击“重试”。"
  Call ShowFailure
FunctionEnd

Function PollWorker
  Call RefreshActivity
  ReadINIStr $Phase "$RunRoot\progress.json.ini" "setup" "phase"
  Call UpdateProgress
  IfFileExists "$RunRoot\result.ini" workerDone
  ${If} $WorkerHandle == 0
    ReadINIStr $0 "$RunRoot\worker.ini" "setup" "pid"
    ${If} $0 != ""
      System::Call 'kernel32::OpenProcess(i 0x100000, i 0, i r0) p .r1'
      StrCpy $WorkerHandle $1
      StrCmp $WorkerHandle 0 workerStopped
    ${EndIf}
    IntOp $StartTicks $StartTicks + 1
    IntCmp $StartTicks 240 workerStopped
  ${Else}
    System::Call 'kernel32::WaitForSingleObject(p $WorkerHandle, i 0) i .r1'
    StrCmp $1 0 workerStopped
  ${EndIf}
  Return
workerStopped:
  IfFileExists "$RunRoot\result.ini" workerDone
  Call StopPolling
  StrCpy $0 "安装程序意外退出。请确认 Windows PowerShell 可以运行，然后重试。"
  Call LogWorkerFailure
  Call ShowFailure
  Return
workerDone:
  Call StopPolling
  ReadINIStr $0 "$RunRoot\result.ini" "setup" "code"
  ${If} $0 != "0"
    Call ExplainFailure
    Call ShowFailure
    Return
  ${EndIf}
  ${If} $Action == "Prepare"
    StrCpy $Action Apply
    Call StartWorker
  ${Else}
    ShowWindow $BusyBar ${SW_HIDE}
    ShowWindow $ProgressBar ${SW_SHOW}
    SendMessage $ProgressBar ${PBM_SETPOS} 100 0
    ReadINIStr $InstalledExe "$RunRoot\result.ini" "setup" "executable"
    StrCpy $PageState complete
    GetDlgItem $0 $HWNDPARENT 1
    EnableWindow $0 1
    System::Call 'user32::PostMessageW(p $HWNDPARENT, i ${WM_COMMAND}, p 1, p 0)'
  ${EndIf}
FunctionEnd

Function StopPolling
  SendMessage $BusyBar ${PBM_SETMARQUEE} 0 0
  ${NSD_KillTimer} PollWorker
  StrCpy $Running 0
  ${If} $WorkerHandle != 0
    System::Call 'kernel32::CloseHandle(p $WorkerHandle)'
    StrCpy $WorkerHandle 0
  ${EndIf}
FunctionEnd

Function ShowFailure
  StrCpy $FailureMessage $0
  SendMessage $BusyBar ${PBM_SETMARQUEE} 0 0
  ${NSD_SetText} $ProgressLabel "$0"
  StrCpy $PageState failed
  GetDlgItem $0 $HWNDPARENT 1
  SendMessage $0 ${WM_SETTEXT} 0 "STR:重试"
  EnableWindow $0 1
  SendMessage $HWNDPARENT ${WM_NEXTDLGCTL} $0 1
  GetDlgItem $0 $HWNDPARENT 3
  EnableWindow $0 1
  GetDlgItem $0 $HWNDPARENT 2
  SendMessage $0 ${WM_SETTEXT} 0 "STR:退出"
  EnableWindow $0 1
  Call ShowFailureDialog
FunctionEnd

Function ShowFailureDialog
  ${If} $SetupStep == 1
    StrCpy $0 "安装环境检查未通过"
  ${ElseIf} $SetupStep == 2
    StrCpy $0 "安装文件准备未完成"
  ${Else}
    StrCpy $0 "工作台安装未完成"
  ${EndIf}
  ; The task dialog owns neither its text buffers nor its custom button array.
  System::Call '*(&w16 "重试") p .r1'
  System::Call '*(&w16 "查看日志") p .r2'
  System::Call '*(&w32 r0) p .r3'
  System::Call '*(&w${NSIS_MAX_STRLEN} "$FailureMessage") p .r4'
  System::Call '*(&w32 "CANNBot工作台") p .R1'
  ; Retry and Exit are always available. Offer the diagnostic log on errors.
  System::Call '*(&w16 "退出") p .R2'
  System::Call '*(i 4, p r1, i 1002, p R2, i 1001, p r2) p .r5'
  StrCpy $6 2
  IfFileExists "$LogPath" 0 +2
    StrCpy $6 3
  ; TASKDIALOGCONFIG: owner-relative modal with warning icon. Esc dismisses it.
  System::Call '*(i 0, p $HWNDPARENT, p 0, i 0x1008, i 0, p R1, p 65535, p r3, p r4, \
    i r6, p r5, i 4, i 0, p 0, i 0, p 0, p 0, p 0, p 0, p 0, p 0, p 0, p 0, i 0, &l .R0) p .r7'
  System::Call '*$7(i R0)' ; cbSize is the size of the complete structure.
  StrCpy $8 -1
  StrCpy $9 0
  System::Call 'comctl32::TaskDialogIndirect(p r7, *i .r9, p 0, p 0) i .r8 ?r'
  Pop $6
  System::Free $7
  System::Free $R2
  System::Free $R1
  System::Free $5
  System::Free $4
  System::Free $3
  System::Free $2
  System::Free $1
  ${If} $6 == "error"
  ${OrIf} $8 != 0
    MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "$0$\r$\n$\r$\n$FailureMessage" IDRETRY retry
    Goto exitSetup
  ${ElseIf} $9 == 4
    Goto retry
  ${ElseIf} $9 == 1001
    Call OpenSetupLog
  ${ElseIf} $9 == 1002
    Goto exitSetup
  ${EndIf}
  Return
retry:
  ; Navigate after this modal and any current page-leave callback have returned.
  System::Call 'user32::PostMessageW(p $HWNDPARENT, i ${WM_COMMAND}, p 1, p 0)'
  Return
exitSetup:
  System::Call 'user32::PostMessageW(p $HWNDPARENT, i ${WM_COMMAND}, p 2, p 0)'
FunctionEnd

Function LogWorkerFailure
  ; Preserve the worker's transcript and supply a log if it never started.
  IfFileExists "$LogPath" done
  FileOpen $1 "$LogPath" w
  FileWriteUTF16LE /BOM $1 "$0$\r$\n$PowerShell"
  FileClose $1
done:
FunctionEnd

Function ExplainFailure
  ReadINIStr $1 "$RunRoot\result.ini" "setup" "error"
  ${If} $1 == "DSH_RUNNING"
    StrCpy $0 "DeepSeek Harness 仍在运行。$\r$\n$\r$\n请先保存工作，在任务栏右下角右键单击 DeepSeek Harness 图标，选择“退出”。退出后点击“重试”。"
  ${ElseIf} $1 == "DISK_FULL"
    StrCpy $0 "用户配置所在磁盘的可用空间不足。请释放磁盘空间，然后重试。"
  ${ElseIf} $1 == "WINDOWS_X64"
    StrCpy $0 "当前系统不支持此安装包。请在 64 位 Windows 上运行安装向导。"
  ${ElseIf} $1 == "LOW_INTEGRITY"
    StrCpy $0 "Windows 当前以受限权限运行此向导，无法写入安装所需目录。请关闭向导，通过组织批准的软件分发渠道获取安装包，再从普通用户桌面会话启动。"
  ${ElseIf} $1 == "INCOMPATIBLE_DSH"
    StrCpy $0 "当前 DeepSeek Harness 版本与插件不兼容。请安装受支持的版本，然后重试。"
  ${ElseIf} $1 == "PREPARE_AGAIN"
    StrCpy $0 "本机安装状态或已下载的文件发生变化。请点击“重试”更新安装准备。"
  ${ElseIf} $1 == "CANCELLED"
    ${If} $Phase == "host-open"
      StrCpy $0 "已取消等待。请退出 DeepSeek Harness 后点击“重试”，继续安装 CANNBot。"
    ${Else}
      StrCpy $0 "已取消下载。点击“重试”可再次下载。"
    ${EndIf}
  ${ElseIf} $Phase == "directory"
    StrCpy $0 "无法写入安装位置 $INSTDIR。请返回上一步选择当前用户有写权限的文件夹。"
  ${ElseIf} $Phase == "profile-directory"
    StrCpy $0 "无法写入当前用户的工作台配置目录。请在日志中查看具体路径，确认该目录可写后重试。"
  ${ElseIf} $Phase == "measure"
    StrCpy $0 "无法读取已下载的安装文件。请点击“查看日志”确认对应的文件或目录可读，然后重试。"
  ${ElseIf} $Phase == "capacity"
    StrCpy $0 "无法检查剩余磁盘空间。请确认用户配置所在磁盘可用，然后重试。"
  ${ElseIf} $Phase == "profile-check"
    StrCpy $0 "无法读取或更新桌面配置。请检查配置文件格式和写权限，具体路径见日志。"
  ${ElseIf} $Phase == "packages"
  ${OrIf} $Phase == "download"
  ${OrIf} $Phase == "client-download"
  ${OrIf} $Phase == "npm-download"
  ${OrIf} $Phase == "npm-extract"
    StrCpy $0 "未能备齐安装文件。请检查网络或代理设置、临时目录的可用空间，然后重试。"
  ${ElseIf} $Phase == "install"
  ${OrIf} $Phase == "host-wizard"
  ${OrIf} $Phase == "host-check"
    StrCpy $0 "未能在所选目录完成 DeepSeek Harness 安装。请查看日志中的原因，处理后点击“重试”。"
  ${ElseIf} $Phase == "profile"
    StrCpy $0 "无法创建桌面配置。请确认用户配置目录可以写入，然后点击“重试”。"
  ${ElseIf} $Phase == "plugin"
    StrCpy $0 "无法启用 CANNBot 工作台或保存安装记录。请确认 DeepSeek Harness 已退出，用户配置目录可以写入，然后点击“重试”。"
  ${Else}
    StrCpy $0 "未能完成当前步骤。请查看日志中的具体原因，处理后点击“重试”。"
  ${EndIf}
FunctionEnd

Function UpdateProgress
  ${If} $SetupStep == 1
    ${If} $Phase == "download"
    ${OrIf} $Phase == "client-download"
    ${OrIf} $Phase == "npm-download"
    ${OrIf} $Phase == "npm-extract"
    ${OrIf} $Phase == "packages"
    ${OrIf} $Phase == "measure"
    ${OrIf} $Phase == "capacity"
      StrCpy $SetupStep 2
      !insertmacro MUI_HEADER_TEXT "准备安装文件" "第 2 步，共 3 步"
      GetDlgItem $0 $HWNDPARENT 1
      SendMessage $0 ${WM_SETTEXT} 0 "STR:准备中"
    ${EndIf}
  ${EndIf}
  StrCpy $1 -1 ; a percentage is valid only when the current file size is known
  ${If} $Phase == "detect"
    StrCpy $0 "正在检查本机环境…"
  ${ElseIf} $Phase == "directory"
  ${OrIf} $Phase == "profile-directory"
  ${OrIf} $Phase == "profile-check"
    StrCpy $0 "正在检查安装目录和桌面配置…"
  ${ElseIf} $Phase == "version"
    StrCpy $0 "正在检查 DeepSeek Harness 版本…"
  ${ElseIf} $Phase == "download"
  ${OrIf} $Phase == "client-download"
  ${OrIf} $Phase == "npm-download"
    ReadINIStr $2 "$RunRoot\progress.json.ini" "setup" "metrics"
    ReadINIStr $3 "$RunRoot\progress.json.ini" "setup" "percent"
    ${If} $Phase == "download"
      StrCpy $0 "正在下载 DeepSeek Harness"
    ${ElseIf} $Phase == "client-download"
      StrCpy $0 "正在下载 CANNBot 工作台"
    ${Else}
      StrCpy $0 "正在下载 npm"
    ${EndIf}
    ${If} $3 != ""
    ${AndIf} $3 >= 0
      StrCpy $1 $3
      StrCpy $0 "$0　当前文件 $3%"
    ${EndIf}
    ${If} $2 != ""
      StrCpy $0 "$0$\r$\n已下载 $2"
      ReadINIStr $4 "$RunRoot\progress.json.ini" "setup" "remaining"
      ${If} $4 != ""
        StrCpy $0 "$0　预计还需 $4"
      ${EndIf}
    ${Else}
      StrCpy $0 "$0，正在连接下载源…"
    ${EndIf}
  ${ElseIf} $Phase == "npm-extract"
    StrCpy $0 "正在解包 npm…"
  ${ElseIf} $Phase == "packages"
    StrCpy $0 "正在解析并安装 CANNBot 工作台依赖…"
  ${ElseIf} $Phase == "measure"
    StrCpy $0 "正在统计已下载文件的大小…"
  ${ElseIf} $Phase == "capacity"
    StrCpy $0 "正在确认安装所需空间…"
  ${ElseIf} $Phase == "install"
    StrCpy $0 "正在安装 DeepSeek Harness…$\r$\n安装目录：$INSTDIR"
  ${ElseIf} $Phase == "host-wizard"
    StrCpy $0 "已将所选目录传给 DeepSeek Harness。请在官方窗口中完成此版本要求的确认。"
  ${ElseIf} $Phase == "host-check"
    StrCpy $0 "正在确认 DeepSeek Harness 的安装结果…"
  ${ElseIf} $Phase == "host-open"
    StrCpy $0 "DeepSeek Harness 已安装并正在运行。请保存工作，在任务栏右下角右键单击其图标，选择“退出”。退出后将自动继续安装 CANNBot。"
  ${ElseIf} $Phase == "profile"
    StrCpy $0 "正在准备桌面配置…"
  ${ElseIf} $Phase == "plugin"
    StrCpy $0 "正在启用 CANNBot 工作台…"
  ${Else}
    Return
  ${EndIf}
  ${If} $1 >= 0
    SendMessage $ProgressBar ${PBM_SETPOS} $1 0
    ShowWindow $BusyBar ${SW_HIDE}
    ShowWindow $ProgressBar ${SW_SHOW}
  ${Else}
    ShowWindow $ProgressBar ${SW_HIDE}
    ShowWindow $BusyBar ${SW_SHOW}
  ${EndIf}
  ${NSD_SetText} $ProgressLabel "$0"
FunctionEnd

Function OnCancel
  ; A failed worker has already stopped. Exit directly from its error page.
  ${If} $PageState == "failed"
    Return
  ${EndIf}
  MessageBox MB_YESNO|MB_ICONQUESTION "确认取消安装 CANNBot工作台？" IDYES confirmed
  Abort
confirmed:
  ${If} $Running == 1
    ${If} $Phase == "download"
    ${OrIf} $Phase == "client-download"
    ${OrIf} $Phase == "npm-download"
    ${OrIf} $Phase == "host-open"
      FileOpen $0 "$RunRoot\progress.json.cancel" w
      FileClose $0
    ${Else}
      MessageBox MB_ICONINFORMATION "正在写入安装文件，请等待当前步骤结束。"
    ${EndIf}
    Abort
  ${EndIf}
FunctionEnd

; Installation runs on the custom page, which also owns retry and log access.
Function SkipInstFiles
  Abort
FunctionEnd

Section "CANNBot"
SectionEnd

Function LaunchWorkbench
  ExecShell "open" "$InstalledExe"
FunctionEnd

Function CreateDesktopShortcut
  CreateDirectory "$LOCALAPPDATA\CANNBot"
  CopyFiles /SILENT "$PLUGINSDIR\package\installers\windows\setup-icon.ico" "$LOCALAPPDATA\CANNBot\cannbot.ico"
  ${GetParent} $InstalledExe $0
  SetOutPath $0
  ClearErrors
  CreateShortcut "$DESKTOP\CANNBot工作台.lnk" "$InstalledExe" "" "$LOCALAPPDATA\CANNBot\cannbot.ico" 0 SW_SHOWNORMAL "" "CANNBot工作台"
  IfErrors done
  StrCpy $0 "$DESKTOP\CANNBot开发工作台.lnk"
  IfFileExists "$0" 0 done
  ; Only retire the old installer shortcut when it still opens this workbench.
  !insertmacro ComHlpr_CreateInProcInstance ${CLSID_ShellLink} ${IID_IShellLink} r1 ""
  ${If} $1 P<> 0
    ${IUnknown::QueryInterface} $1 '("${IID_IPersistFile}",.r2)'
    ${If} $2 P<> 0
      ${IPersistFile::Load} $2 '(r0,0).r3'
      ${If} $3 == 0
        ${IShellLink::GetPath} $1 '(.r3,${NSIS_MAX_STRLEN},0,0)'
        ${IShellLink::GetIconLocation} $1 '(.r4,${NSIS_MAX_STRLEN},.r5)'
        ${IShellLink::GetArguments} $1 '(.r6,${NSIS_MAX_STRLEN})'
        ${If} $3 == $InstalledExe
        ${AndIf} $4 == "$LOCALAPPDATA\CANNBot\cannbot.ico"
        ${AndIf} $6 == ""
          Delete "$0"
        ${EndIf}
      ${EndIf}
      ${IUnknown::Release} $2 ""
    ${EndIf}
    ${IUnknown::Release} $1 ""
  ${EndIf}
done:
FunctionEnd
