# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

param([uri]$DownloadUrl, [long]$MaxBytes, [string]$ProgressPhase)

function Get-InstallerProxy([uri]$Target) {
    foreach ($entry in ($env:NO_PROXY -split '[,\s]+')) {
        if (-not $entry) { continue }
        if ($entry -eq '*') { return $null }
        if ($entry -match '^(\[[^\]]+\]|[^:]+):(\d+)$') {
            if ($Target.Port -ne [int]$Matches[2]) { continue }
            $entry = $Matches[1]
        }
        $domain = $entry.TrimStart('*','.').Trim('[',']')
        $hostName = $Target.DnsSafeHost.Trim('[',']')
        if ($domain -and ($hostName -eq $domain -or $hostName.EndsWith('.' + $domain, [StringComparison]::OrdinalIgnoreCase))) { return $null }
    }
    $address = if ($env:HTTPS_PROXY) { $env:HTTPS_PROXY } else { $env:HTTP_PROXY }
    if (-not $address) {
        $systemProxy = [Net.WebRequest]::GetSystemWebProxy()
        $systemProxy.Credentials = [Net.CredentialCache]::DefaultNetworkCredentials
        return $systemProxy
    }
    if ($address -notmatch '^[a-z][a-z0-9+.-]*://') { $address = 'http://' + $address }
    $uri = [uri]$address
    $proxy = [Net.WebProxy]::new([UriBuilder]::new($uri.Scheme, $uri.Host, $uri.Port).Uri)
    if ($uri.UserInfo) {
        $auth = $uri.UserInfo -split ':',2
        $proxy.Credentials = [Net.NetworkCredential]::new([uri]::UnescapeDataString($auth[0]), [uri]::UnescapeDataString([string]$auth[1]))
    }
    return $proxy
}

# The UI observes structured state, not localized console output. A same-folder
# rename publishes a complete snapshot; readers can retry while Windows locks it.
function Report-Setup([string]$Phase, [long]$Received = 0, [long]$Total = 0, [double]$Speed = 0, [string]$Executable = '') {
    if (-not $ProgressPath) { return }
    $eta = $null
    if ($Speed -gt 0 -and $Received -gt 0 -and $Total -gt $Received) { $eta = [long][Math]::Ceiling(($Total - $Received) / $Speed) }
    $json = @{ phase = $Phase; received = $Received; total = $Total; speed = $Speed; etaSeconds = $eta; executable = $Executable } | ConvertTo-Json -Compress
    $temporary = $ProgressPath + '.tmp'
    [IO.File]::WriteAllText($temporary, $json, [Text.UTF8Encoding]::new($false))
    for ($attempt = 0; $attempt -lt 6; $attempt++) {
        try { Move-Item -LiteralPath $temporary -Destination $ProgressPath -Force; break }
        catch { if ($attempt -eq 5) { throw }; Start-Sleep -Milliseconds 20 }
    }
    # NSIS reads Unicode INI snapshots without interpreting console output.
    $percent = if ($Total -gt 0) { [Math]::Min(100, [Math]::Floor(100.0 * $Received / $Total)) } else { -1 }
    $metrics = ''
    if ($Received -gt 0) {
        $metrics = '{0:N1} MB' -f ($Received / 1MB)
        if ($Total -gt 0) { $metrics += ' / {0:N1} MB' -f ($Total / 1MB) }
        if ($Speed -ge 1MB) { $metrics += '    {0:N1} MB/s' -f ($Speed / 1MB) }
        elseif ($Speed -gt 0) { $metrics += '    {0:N1} KB/s' -f ($Speed / 1KB) }
    }
    $remaining = if ($null -ne $eta) { [TimeSpan]::FromSeconds($eta).ToString('c') }
    $ini = "[setup]`r`nphase=$Phase`r`npercent=$percent`r`nmetrics=$metrics`r`nremaining=$remaining`r`nexecutable=$Executable`r`n"
    [IO.File]::WriteAllText($ProgressPath + '.ini.tmp', $ini, [Text.Encoding]::Unicode)
    for ($attempt = 0; $attempt -lt 6; $attempt++) {
        try { Move-Item -LiteralPath ($ProgressPath + '.ini.tmp') -Destination ($ProgressPath + '.ini') -Force; break }
        catch { if ($attempt -eq 5) { throw }; Start-Sleep -Milliseconds 20 }
    }
}

function Assert-DownloadActive {
    if ($ProgressPath -and (Test-Path -LiteralPath ($ProgressPath + '.cancel'))) {
        throw [OperationCanceledException]::new('Download cancelled by user.')
    }
}

function Copy-InstallerStream($Response, $OutputStream, [long]$Limit, [string]$Phase) {
    $total = [long]$Response.ContentLength
    if ($total -gt $Limit) { throw 'Download exceeds size limit.' }
    $stream = $Response.GetResponseStream()
    $buffer = New-Object byte[] 131072
    $received = 0L
    $watch = [Diagnostics.Stopwatch]::StartNew()
    $lastReport = -1000L
    while (($count = $stream.Read($buffer, 0, $buffer.Length)) -gt 0) {
        Assert-DownloadActive
        $received += $count
        if ($received -gt $Limit) { throw 'Download exceeds size limit.' }
        $OutputStream.Write($buffer, 0, $count)
        if ($Phase -and $watch.ElapsedMilliseconds - $lastReport -ge 250) {
            Report-Setup $Phase $received $total ($received / [Math]::Max(0.001, $watch.Elapsed.TotalSeconds))
            $lastReport = $watch.ElapsedMilliseconds
        }
    }
    Assert-DownloadActive
    if ($total -ge 0 -and $received -ne $total) { throw 'Incomplete download. Please retry.' }
    return $received
}

function Receive-Installer([string]$Uri, [string]$Destination, [string]$Phase = 'download') {
    $partial = $Destination + '.' + [Guid]::NewGuid().ToString('N') + '.partial'
    $response = $null; $outputStream = $null
    try {
        Assert-DownloadActive
        Report-Setup $Phase
        $request = [Net.HttpWebRequest]::Create($Uri)
        $request.Proxy = Get-InstallerProxy $Uri
        $request.Timeout = 30000
        $request.ReadWriteTimeout = 30000
        $response = $request.GetResponse()
        $outputStream = [IO.File]::Create($partial)
        $received = Copy-InstallerStream $response $outputStream ([long]::MaxValue) $Phase
        if ($received -eq 0) { throw 'Empty download. Please retry.' }
        $outputStream.Dispose(); $outputStream = $null
        Move-Item -LiteralPath $partial -Destination $Destination -Force
        Report-Setup $Phase $received $received
    } finally {
        if ($outputStream) { $outputStream.Dispose() }
        if ($response) { $response.Close() }
        if (Test-Path -LiteralPath $partial) { Remove-Item -LiteralPath $partial -Force }
    }
}

function Copy-ReleaseResource([uri]$DownloadUrl, [long]$MaxBytes, [IO.Stream]$Destination, [string]$ProgressPhase, [int]$TimeoutMs = 30000) {
    $response = $null
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        for ($hop = 0; $hop -le 5; $hop++) {
            if ($DownloadUrl.Scheme -ne 'https' -or $DownloadUrl.UserInfo -or $DownloadUrl.Fragment) { throw 'A secure HTTPS release address is required.' }
            $request = [Net.HttpWebRequest]::Create($DownloadUrl)
            $request.Proxy = Get-InstallerProxy $DownloadUrl
            $request.AllowAutoRedirect = $false
            $request.Timeout = $TimeoutMs
            $request.ReadWriteTimeout = $TimeoutMs
            $response = $request.GetResponse()
            $status = [int]$response.StatusCode
            if ($status -notin @(301,302,303,307,308)) { break }
            $location = $response.Headers['Location']
            $response.Dispose(); $response = $null
            if (-not $location -or $hop -eq 5) { throw 'Invalid release download redirect.' }
            $DownloadUrl = [uri]::new($DownloadUrl, $location)
        }
        if ($status -lt 200 -or $status -ge 300) { throw "HTTP $status" }
        $size = Copy-InstallerStream $response $Destination $MaxBytes $ProgressPhase
        if ($ProgressPhase) { Report-Setup $ProgressPhase $size $size }
    } catch {
        $reason = $_.Exception.GetBaseException()
        if ($reason -is [Net.WebException] -and $reason.Response) { $description = 'HTTP ' + [int]$reason.Response.StatusCode; $reason.Response.Dispose() }
        else { $description = $reason.Message }
        throw ($DownloadUrl.AbsoluteUri + ' - ' + $description)
    } finally {
        if ($response) { $response.Dispose() }
    }
}

# The Node release reader consumes stdout as bytes, including for tarballs.
if ($DownloadUrl) {
    $ErrorActionPreference = 'Stop'
    $ProgressPath = if ($ProgressPhase) { $env:CANNBOT_SETUP_PROGRESS_PATH }
    try { Copy-ReleaseResource $DownloadUrl $MaxBytes ([Console]::OpenStandardOutput()) $ProgressPhase }
    catch {
        [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
        [Console]::Error.WriteLine($_.Exception.Message)
        exit 1
    }
}
