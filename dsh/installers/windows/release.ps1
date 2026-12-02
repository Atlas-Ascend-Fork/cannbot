# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('prepare','manifest','download','stage','host-version','receipt')][string]$Action,
    [string]$DshExecutable,
    [string]$HostVersion,
    [string]$StartupDetail
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'network.ps1')
if ($StartupDetail) {
    $env:CANNBOT_SETUP_DETAIL = $StartupDetail
    [IO.File]::Delete($StartupDetail)
}
trap {
    if ($StartupDetail) {
        $message = $_.Exception.Message -replace '[\r\n]+',' '
        [IO.File]::WriteAllText($StartupDetail, "[error]`r`nmessage=$message`r`n", [Text.Encoding]::Unicode)
    }
    throw
}
$packageRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$releaseDirectory = Join-Path $packageRoot 'release'
$common = Join-Path $packageRoot 'installers\common'
$config = Get-Content -LiteralPath (Join-Path $common 'release-source.json') -Raw -Encoding UTF8 | ConvertFrom-Json
if (-not $config.manifestUrl) { throw 'The release download address has not been configured.' }
[IO.Directory]::CreateDirectory($releaseDirectory) | Out-Null
$runtime = $null
if ($DshExecutable) {
    $candidate = Join-Path (Split-Path -Parent $DshExecutable) 'resources\runtime\primary-runtime\dependencies\node\bin\node.exe'
    if (Test-Path -LiteralPath $candidate -PathType Leaf) { $runtime = $candidate }
}
if (-not $runtime) {
    if (-not [Environment]::Is64BitOperatingSystem) { throw 'The Windows installer requires a 64-bit operating system.' }
    $runtime = Join-Path $releaseDirectory 'node.exe'
    if (-not (Test-Path -LiteralPath $runtime -PathType Leaf)) {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        if ($Action -notin @('prepare','manifest')) { throw 'Prepared Node runtime is unavailable. Restart setup.' }
        $client = New-Object Net.WebClient
        try {
            $url = 'https://nodejs.org/dist/v24.22.3/win-x64/node.exe'
            $client.Proxy = Get-InstallerProxy $url
            try { $client.DownloadFile($url, $runtime + '.partial') }
            catch { throw "Node.js - $url - $($_.Exception.GetBaseException().Message)" }
            [IO.File]::Move($runtime + '.partial', $runtime)
        }
        finally { $client.Dispose() }
    }
}
function Find-InstalledNpm([string]$NodePath) {
    $commands = @(Get-Command npm -CommandType Application -All -ErrorAction SilentlyContinue |
        Where-Object { [IO.Path]::GetExtension($_.Source) -in @('.cmd', '.exe', '.bat') })
    foreach ($command in $commands) {
        $entry = Join-Path (Split-Path -Parent $command.Source) 'node_modules\npm\bin\npm-cli.js'
        try {
            if (-not (Test-Path -LiteralPath $entry -PathType Leaf)) {
                # Version managers can put just a launcher on PATH. npm supplies its
                # own JS entry to an explicitly invoked local package script.
                $probe = [IO.Directory]::CreateDirectory((Join-Path $releaseDirectory ('npm-probe-' + [guid]::NewGuid().ToString('N'))))
                $pkg = Join-Path $probe.FullName 'package.json'
                $script = Join-Path $probe.FullName 'locate.cjs'
                $result = Join-Path $probe.FullName 'entry.txt'
                try {
                    [IO.File]::WriteAllText($pkg, '{"name":"cannbot-npm-probe","private":true,"scripts":{"locate":"node locate.cjs"}}')
                    [IO.File]::WriteAllText($script, "require('fs').writeFileSync('entry.txt', process.env.npm_execpath, 'utf8')")
                    Push-Location -LiteralPath $probe.FullName
                    try { & $command.Source --offline --silent --ignore-scripts run locate 2>$null | Out-Null }
                    finally { Pop-Location }
                    if ($LASTEXITCODE -ne 0 -or -not [IO.File]::Exists($result)) { continue }
                    $entry = [IO.File]::ReadAllText($result)
                    if ([IO.Path]::GetFileName($entry) -ne 'npm-cli.js' -or -not (Test-Path -LiteralPath $entry -PathType Leaf)) { continue }
                } finally {
                    [IO.File]::Delete($pkg)
                    [IO.File]::Delete($script)
                    [IO.File]::Delete($result)
                    if ($probe.GetFileSystemInfos().Length -eq 0) { $probe.Delete() }
                }
            }
            $version = & $NodePath $entry --version 2>$null
            if ($LASTEXITCODE -eq 0 -and "$version" -match '^\d+\.\d+\.\d+') {
                Write-Host "[setup] Using local npm $version."
                return $entry
            }
        } catch { continue }
    }
}
if ($Action -eq 'stage') {
    $manifest = Get-Content -LiteralPath (Join-Path $releaseDirectory 'manifest.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    $npm = Find-InstalledNpm $runtime
    if (-not $npm) { $npm = Join-Path (Split-Path -Parent $runtime) 'node_modules\npm\bin\npm-cli.js' }
    if (-not (Test-Path -LiteralPath $npm -PathType Leaf)) {
        $npm = Join-Path $releaseDirectory 'npm\bin\npm-cli.js'
        if (-not (Test-Path -LiteralPath (Join-Path $releaseDirectory 'npm.ready'))) {
            $tar = Get-Command tar.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1
            $archive = Join-Path $releaseDirectory 'npm.tgz'
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            $url = 'https://registry.npmjs.org/npm/-/npm-11.6.2.tgz'
            Receive-Installer $url $archive 'npm-download'
            Report-Setup 'npm-extract'
            $directory = [IO.Directory]::CreateDirectory((Join-Path $releaseDirectory 'npm'))
            & $tar.Source -xzf $archive --strip-components=1 -C $directory.FullName
            if ($LASTEXITCODE -ne 0) { throw 'Cannot unpack npm for dependency preparation.' }
            [IO.File]::WriteAllText((Join-Path $releaseDirectory 'npm.ready'), '')
        }
    }
    $registry = [uri]'https://registry.npmjs.org/'
    $proxy = Get-InstallerProxy $registry
    if (-not $env:HTTPS_PROXY -and -not $env:HTTP_PROXY -and $proxy -and -not $proxy.IsBypassed($registry)) {
        $env:HTTPS_PROXY = $proxy.GetProxy($registry).AbsoluteUri
    }
    Report-Setup 'packages'
    & $runtime (Join-Path $PSScriptRoot 'ensure-workbench.mjs') --prepare (Join-Path $releaseDirectory 'workbench') (Join-Path $releaseDirectory 'client.tgz') $manifest.version $manifest.buildId $npm
    exit $LASTEXITCODE
}
$arguments = @((Join-Path $common 'release.mjs'), $Action, $releaseDirectory)
if ($Action -in @('host-version','receipt')) { $arguments += $HostVersion }
& $runtime @arguments
exit $LASTEXITCODE
