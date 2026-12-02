; Copyright (c) 2026 Huawei Technologies Co., Ltd.
; This program is free software, you can redistribute it and/or modify it under the terms and conditions of
; CANN Open Software License Agreement Version 2.0 (the "License").
; Please refer to the License for details. You may not use this file except in compliance with the License.
; THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
; INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
; See LICENSE in the root of the software repository for the full text of the License.

Function LegalButtons
  Exch $0
  StrCpy $PageState legal
  GetDlgItem $1 $HWNDPARENT 1
  SendMessage $1 ${WM_SETTEXT} 0 "STR:$0"
  EnableWindow $1 1
  GetDlgItem $1 $HWNDPARENT 2
  SendMessage $1 ${WM_SETTEXT} 0 "STR:取消安装"
  GetDlgItem $1 $HWNDPARENT 3
  EnableWindow $1 0
  Pop $0
FunctionEnd

Function HostNoticeShow
  StrCmp $ExistingExe "" +2
    Abort
  !insertmacro MUI_HEADER_TEXT "将为您下载并安装宿主软件" ""
  nsDialogs::Create 1018
  Pop $Dialog
  ${NSD_CreateLabel} 0 0 100% 60u "CANNBot 需要运行在宿主软件 DeepSeek Harness（DSH）之上。$\r$\n本安装程序将从 DeepSeek 官方地址下载 DSH 安装包，不会修改该安装包。DSH 由杭州深度求索人工智能基础技术研究有限公司开发，依据 MIT 许可证开源，并适用《DeepSeek 用户协议》。"
  Pop $0
  ${NSD_CreateLabel} 0 61u 100% 11u "MIT 许可证："
  Pop $0
  ${NSD_CreateLink} 0 73u 100% 12u "https://github.com/deepseek-ai/deepseek-harness/blob/master/LICENSE"
  Pop $0
  ${NSD_OnClick} $0 OpenHostLicense
  ${NSD_CreateLabel} 0 86u 100% 11u "DeepSeek 用户协议："
  Pop $0
  ${NSD_CreateLink} 0 98u 100% 12u "https://www.deepseek.com/harness/terms-of-use/"
  Pop $0
  ${NSD_OnClick} $0 OpenHostTerms
  ${NSD_CreateLabel} 0 114u 100% -114u "如下载或安装过程中 DSH 官方安装程序呈现协议确认内容，请您自行阅读并确认，本安装程序不会代您作出确认。"
  Pop $0
  Push "继续下载"
  Call LegalButtons
  nsDialogs::Show
FunctionEnd

Function OpenHostLicense
  Pop $0
  ExecShell "open" "https://github.com/deepseek-ai/deepseek-harness/blob/master/LICENSE"
FunctionEnd
Function OpenHostTerms
  Pop $0
  ExecShell "open" "https://www.deepseek.com/harness/terms-of-use/"
FunctionEnd

Function HostNoticeLeave
  CreateDirectory "$PLUGINSDIR\package\release"
  FileOpen $0 "$PLUGINSDIR\package\release\host-download-approved" w
  FileClose $0
FunctionEnd

Function StartAgreementDownload
  StrCpy $0 '"$PowerShell" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$PLUGINSDIR\package\installers\windows\agreements.ps1"'
  System::Alloc 68 ; sizeof(STARTUPINFOW) for the x86 NSIS executable
  Pop $1
  System::Call '*$1(i 68)'
  System::Call '*(p 0, p 0, i 0, i 0) p .r2'
  System::Call 'kernel32::CreateProcessW(p 0, w r0, p 0, p 0, i 0, i 0x08000000, p 0, p 0, p r1, p r2) i .r3'
  ${If} $3 != 0
    System::Call '*$2(p .r3, p .r4)'
    StrCpy $AgreementDownload $3
    System::Call 'kernel32::CloseHandle(p r4)'
  ${EndIf}
  System::Free $2
  System::Free $1
FunctionEnd

Function AgreementShow
  StrCmp $AgreementDirectory "" 0 +2
    Abort
  StrCpy $ConsentValue 0
  !insertmacro MUI_HEADER_TEXT "请阅读并同意 CANNBot 用户协议与隐私政策" ""
  nsDialogs::Create 1018
  Pop $Dialog
  ${NSD_CreateLabel} 0 0 100% 11u "安装前请您阅读以下两份文件："
  Pop $0
  ${NSD_CreateDropList} 0 12u 100% 48u ""
  Pop $DisclosureSelect
  ${NSD_CB_AddString} $DisclosureSelect "CANNBot 用户协议"
  ${NSD_CB_AddString} $DisclosureSelect "CANNBot 隐私政策"
  ${NSD_CB_SetSelectionIndex} $DisclosureSelect 0
  ${NSD_OnChange} $DisclosureSelect DisclosureChanged
  ; Anchor the text to the actual closed combo box, whose height depends on DPI and font.
  System::Call '*(i, i, i, i) p .r0'
  System::Call 'user32::GetWindowRect(p $DisclosureSelect, p r0)'
  System::Call 'user32::MapWindowPoints(p 0, p $Dialog, p r0, i 2)'
  System::Call '*$0(i, i, i, i .r1)'
  System::Free $0
  nsDialogs::CreateControl EDIT ${WS_CHILD}|${WS_VISIBLE}|${WS_TABSTOP}|${WS_VSCROLL}|${ES_MULTILINE}|${ES_READONLY}|${ES_AUTOVSCROLL} ${WS_EX_CLIENTEDGE} 0 $1 100% -61u ""
  Pop $DisclosureText
  SetCtlColors $DisclosureText 242424 FFFFFF
  Call SelectDisclosure
  ${NSD_CreateLabel} 0 -32u 100% 16u "* 请您特别注意《CANNBot 用户协议》第十条（免责声明）与第十一条（责任限制）"
  Pop $0
  ${If} $AgreementNoteFont == ""
    CreateFont $AgreementNoteFont "Microsoft YaHei UI" 8 400
  ${EndIf}
  SendMessage $0 ${WM_SETFONT} $AgreementNoteFont 1
  SetCtlColors $0 775460 transparent
  ${NSD_CreateCheckbox} 0 -14u 100% 14u "我同意《CANNBot 用户协议》和《CANNBot 隐私政策》"
  Pop $AgreementCheckbox
  ${NSD_SetState} $AgreementCheckbox ${BST_UNCHECKED}
  ${NSD_OnClick} $AgreementCheckbox AgreementChanged
  Push "下一步"
  Call LegalButtons
  GetDlgItem $0 $HWNDPARENT 1
  EnableWindow $0 0
  nsDialogs::Show
FunctionEnd

Function AgreementDownloadShow
  StrCmp $AgreementDirectory "" +2
    Abort
  !insertmacro MUI_HEADER_TEXT "准备安装" ""
  nsDialogs::Create 1018
  Pop $Dialog
  ${NSD_CreateLabel} 0 4u 100% 30u ""
  Pop $ProgressLabel
  nsDialogs::CreateControl "msctls_progress32" ${WS_CHILD}|${WS_VISIBLE}|0x08 ${WS_EX_CLIENTEDGE} 0 36u 100% 9u ""
  Pop $BusyBar
  Call LoadAgreements
  nsDialogs::Show
FunctionEnd

Function LoadAgreements
  ${NSD_SetText} $ProgressLabel "正在获取官网最新资料…"
  ShowWindow $BusyBar ${SW_SHOW}
  SendMessage $BusyBar ${PBM_SETMARQUEE} 1 45
  Push "获取中"
  Call LegalButtons
  GetDlgItem $0 $HWNDPARENT 1
  EnableWindow $0 0
  Call StartAgreementDownload
  System::Call 'kernel32::GetTickCount() i .r0'
  StrCpy $StartTicks $0
  ${NSD_CreateTimer} AgreementsReady 100
FunctionEnd

Function AgreementsReady
  ${If} $AgreementDownload != 0
    System::Call 'kernel32::WaitForSingleObject(p $AgreementDownload, i 0) i .r0'
    ${If} $0 == 258
      System::Call 'kernel32::GetTickCount() i .r1'
      IntOp $1 $1 - $StartTicks
      ${If} $1 < 45000
        Return
      ${EndIf}
    ${EndIf}
    Call StopAgreementDownload
  ${EndIf}
  ${NSD_KillTimer} AgreementsReady
  SendMessage $BusyBar ${PBM_SETMARQUEE} 0 0
  IfFileExists "$PLUGINSDIR\package\legal\version.json" ready
  StrCpy $PageState agreementFailed
  ShowWindow $BusyBar ${SW_HIDE}
  ${NSD_SetText} $ProgressLabel "安装失败。无法获取官网最新资料，请检查网络或代理设置后重试。"
  GetDlgItem $0 $HWNDPARENT 1
  SendMessage $0 ${WM_SETTEXT} 0 "STR:重试"
  EnableWindow $0 1
  GetDlgItem $0 $HWNDPARENT 2
  SendMessage $0 ${WM_SETTEXT} 0 "STR:退出"
  Return
ready:
  StrCpy $AgreementDirectory "$PLUGINSDIR\package\legal"
  GetDlgItem $0 $HWNDPARENT 1
  EnableWindow $0 1
  System::Call 'user32::PostMessageW(p $HWNDPARENT, i ${WM_COMMAND}, p 1, p 0)'
FunctionEnd

Function DisclosureChanged
  Pop $0
  Call SelectDisclosure
FunctionEnd
Function SelectDisclosure
  ${NSD_CB_GetSelectionIndex} $DisclosureSelect $0
  StrCpy $DisclosurePath "$AgreementDirectory\user-agreement.txt.utf16"
  ${If} $0 == 1
    StrCpy $DisclosurePath "$AgreementDirectory\privacy-policy.txt.utf16"
  ${EndIf}
  Call LoadDisclosureText
  SendMessage $DisclosureText ${EM_SETSEL} 0 0
  SendMessage $DisclosureText ${EM_SCROLLCARET} 0 0
FunctionEnd

Function AgreementChanged
  Pop $0
  ${NSD_GetState} $AgreementCheckbox $1
  GetDlgItem $0 $HWNDPARENT 1
  EnableWindow $0 $1
FunctionEnd

Function AgreementDownloadLeave
  ${If} $PageState == "agreementFailed"
    Call LoadAgreements
    Abort
  ${EndIf}
  StrCmp $AgreementDirectory "" 0 +2
    Abort
FunctionEnd

Function AgreementLeave
  ${NSD_GetState} $AgreementCheckbox $ConsentValue
  ${If} $ConsentValue != ${BST_CHECKED}
    Abort
  ${EndIf}
FunctionEnd

Function StopAgreementDownload
  ${If} $AgreementDownload != 0
    System::Call 'kernel32::WaitForSingleObject(p $AgreementDownload, i 0) i .r0'
    ${If} $0 == 258
      System::Call 'kernel32::TerminateProcess(p $AgreementDownload, i 1)'
      System::Call 'kernel32::WaitForSingleObject(p $AgreementDownload, i -1)'
    ${EndIf}
    System::Call 'kernel32::CloseHandle(p $AgreementDownload)'
    StrCpy $AgreementDownload 0
  ${EndIf}
FunctionEnd
