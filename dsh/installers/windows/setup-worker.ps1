# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

[CmdletBinding()]
param([Parameter(Mandatory)][string]$RunRoot, [Parameter(Mandatory)][string]$InstallDirectory,
    [Parameter(Mandatory)][ValidateSet('Inspect','Prepare','Apply')][string]$Action,
    [switch]$DisclosureAccepted)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
# Node and npm write UTF-8 to their native output pipes.
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$progressPath = Join-Path $RunRoot 'progress.json'
$resultPath = Join-Path $RunRoot 'result.ini'
$code = 1
$executable = ''
$message = ''
$transcribing = $false
$activity = $null
function Write-Activity($record) {
    $line = [string]$record
    Write-Host $line
    if ($activity -and $line.Trim() -and -not $line.StartsWith('CANNBOT_WORKBENCH=')) {
        $activity.WriteLine($line)
    }
}
try {
    [IO.File]::WriteAllText((Join-Path $RunRoot 'worker.ini'), "[setup]`r`npid=$PID`r`n", [Text.Encoding]::Unicode)
    $log = Join-Path $RunRoot 'installation.log'
    if (-not [IO.File]::Exists($log)) { [IO.File]::WriteAllText($log, '', [Text.UTF8Encoding]::new($true)) }
    Start-Transcript -LiteralPath $log -Append | Out-Null
    $transcribing = $true
    $activity = [IO.StreamWriter]::new((Join-Path $RunRoot 'activity.log'), $true, [Text.Encoding]::Unicode)
    $activity.AutoFlush = $true
    Write-Activity "> install-all.ps1 -Action $Action"
    & (Join-Path $PSScriptRoot 'install-all.ps1') -Action $Action -DisclosureAccepted:$DisclosureAccepted -InstallDirectory $InstallDirectory -ProgressPath $progressPath 6>&1 |
        ForEach-Object { Write-Activity $_ }
    $state = Get-Content -LiteralPath $progressPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($Action -eq 'Inspect' -and $state.phase -ne 'inspected') { throw 'Environment check did not finish.' }
    if ($Action -eq 'Prepare' -and $state.phase -ne 'ready') { throw 'Preparation did not finish.' }
    if ($Action -eq 'Apply' -and ($state.phase -ne 'complete' -or -not (Test-Path -LiteralPath $state.executable -PathType Leaf))) { throw 'Installation verification failed.' }
    $executable = $state.executable
    $code = 0
} catch {
    $message = $_.Exception.Message
    if ($message -notin @('DSH_RUNNING','WINDOWS_X64','INCOMPATIBLE_DSH','DISK_FULL','PREPARE_AGAIN','LOW_INTEGRITY','HOST_NOTICE_REQUIRED')) {
        $message = if ($_.Exception -is [OperationCanceledException]) { 'CANCELLED' } else { 'STEP_FAILED' }
    }
    Write-Activity $_.Exception.Message
} finally {
    if ($activity) { $activity.Dispose() }
    if ($transcribing) { Stop-Transcript | Out-Null }
    [IO.File]::WriteAllText($resultPath + '.tmp', "[setup]`r`ncode=$code`r`nexecutable=$executable`r`nerror=$message`r`n", [Text.Encoding]::Unicode)
    Move-Item -LiteralPath ($resultPath + '.tmp') -Destination $resultPath -Force
}
exit $code
