# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

# One-click installer: install DeepSeek Harness and this checkout's CANNBot build.
#
#   .\install-all.ps1          install everything
#   .\install-all.ps1 -Check   detect only, change nothing
#   .\install-all.ps1 -Upgrade reinstall the latest DSH even if one is installed
#
# ASCII-only on purpose: PowerShell 5.1 parses BOM-less .ps1 as ANSI, so non-ASCII
# string literals break the parser.
[CmdletBinding()]
param(
    [switch]$Check,
    [switch]$Upgrade,
    [switch]$DisclosureAccepted,
    [ValidateSet('Inspect','Prepare','Apply','Both')][string]$Action = 'Both',
    [string]$ProgressPath = '',
    [string]$InstallDirectory = '',
    [string]$InspectPath = ''
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'network.ps1')
if ($ProgressPath) { $env:CANNBOT_SETUP_PROGRESS_PATH = $ProgressPath }
$repoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$provisionScript = Join-Path $repoRoot 'installers\windows\provision.ps1'
$dshHome = if ($env:DSH_HOME -and $env:DSH_HOME.Trim()) { $env:DSH_HOME.Trim() } else { Join-Path $env:USERPROFILE '.dsh' }
$profilePkg = Join-Path $dshHome 'profiles\desktop\package.json'
$appProcessName = 'DeepSeek Harness'

function Say([string]$text, [string]$color = 'Gray') { Write-Host $text -ForegroundColor $color }

function Get-UninstallEntries {
    $roots = @(
        'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*',
        'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*',
        'HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*'
    )
    $found = @()
    foreach ($root in $roots) {
        try {
            $found += Get-ItemProperty -Path $root -ErrorAction SilentlyContinue |
                Where-Object {
                    ($_.DisplayName -and $_.DisplayName -like '*DeepSeek*Harness*') -or
                    ($_.Publisher -and $_.Publisher -like '*DeepSeek*' -and $_.DisplayName -and $_.DisplayName -like '*Harness*')
                }
        } catch { }
    }
    return $found
}

function Find-Dsh {
    foreach ($entry in (Get-UninstallEntries)) {
        foreach ($candidate in @($entry.DisplayIcon, $entry.InstallLocation)) {
            if (-not $candidate) { continue }
            $path = $candidate.Trim('"')
            if ($path -match '\.exe$') {
                if (Test-Path -LiteralPath $path) { return (Resolve-Path -LiteralPath $path).Path }
            } elseif (Test-Path -LiteralPath $path) {
                $exe = Join-Path $path 'DeepSeek Harness.exe'
                if (Test-Path -LiteralPath $exe) { return (Resolve-Path -LiteralPath $exe).Path }
            }
        }
    }
    $fallbacks = @(
        $(if ($InstallDirectory) { Join-Path $InstallDirectory 'DeepSeek Harness.exe' }),
        (Join-Path $env:LOCALAPPDATA 'Programs\DeepSeek Harness\DeepSeek Harness.exe'),
        (Join-Path $env:ProgramFiles 'DeepSeek Harness\DeepSeek Harness.exe'),
        (Join-Path ${env:ProgramFiles(x86)} 'DeepSeek Harness\DeepSeek Harness.exe')
    )
    foreach ($candidate in $fallbacks) {
        if ($candidate -and (Test-Path -LiteralPath $candidate)) { return (Resolve-Path -LiteralPath $candidate).Path }
    }
    return $null
}

function Get-InstalledVersion($uninstallEntry) {
    if ($uninstallEntry -and $uninstallEntry.DisplayVersion) { return $uninstallEntry.DisplayVersion }
    return ''
}

# npm packages can contain paths beyond MAX_PATH on Windows PowerShell 5.1.
function Get-LongFileSystemPath([string]$Path) {
    if ($Path.StartsWith('\\?\')) { return $Path }
    if ($Path.StartsWith('\\')) { return '\\?\UNC\' + $Path.Substring(2) }
    return '\\?\' + $Path
}

function Assert-DshClosed {
    if (Get-Process -Name $appProcessName -ErrorAction SilentlyContinue) { throw 'DSH_RUNNING' }
}

# Probe the nearest existing parent; preparation must not create the profile
# or program directory. An existing file along the path is an obstruction.
function Assert-WritableDirectory([string]$Path) {
    $target = [IO.Path]::GetFullPath($Path)
    $parent = $target
    while (-not [IO.Directory]::Exists($parent)) {
        if ([IO.File]::Exists($parent)) { throw "A file occupies the required directory: $parent" }
        $parent = [IO.Path]::GetDirectoryName($parent)
        if (-not $parent) { throw "Drive is unavailable: $Path" }
    }
    $probe = Join-Path $parent ('.cannbot-write-' + [Guid]::NewGuid().ToString('N'))
    # A parent can permit creation of subdirectories without allowing files
    # directly in the parent. Probe the same operation that setup will use.
    $newDirectory = $null
    try {
        if ($parent -ne $target) {
            [void][IO.Directory]::CreateDirectory($probe)
            $newDirectory = $probe
            $probe = Join-Path $newDirectory 'write'
        }
        $stream = [IO.File]::Open($probe, 'CreateNew', 'Write', 'None')
        try { $stream.Dispose() } finally { [IO.File]::Delete($probe) }
    } catch [UnauthorizedAccessException] {
        Write-Warning "Access denied while checking directory: $target"
        # whoami emits integrity SIDs independently of the Windows UI language.
        $groups = & "$env:SystemRoot\System32\whoami.exe" /groups /fo csv /nh
        if ($groups -match '"S-1-16-(0|4096)"') { throw 'LOW_INTEGRITY' }
        throw
    } finally {
        if ($newDirectory) { [IO.Directory]::Delete($newDirectory) }
    }
}

function Assert-Environment([string]$Executable) {
    Report-Setup 'detect'
    Assert-DshClosed
    if (-not [Environment]::Is64BitOperatingSystem) { throw 'WINDOWS_X64' }
    Report-Setup 'directory'
    if ((-not $Executable -or $Upgrade) -and $InstallDirectory) {
        Assert-InstallDirectory $InstallDirectory
        if (-not $Executable -and [IO.Directory]::Exists($InstallDirectory)) {
            $firstEntry = Get-ChildItem -LiteralPath $InstallDirectory -Force -ErrorAction Stop | Select-Object -First 1
            if ($null -ne $firstEntry) {
                Say "  fresh DSH installation requires an empty directory: $InstallDirectory"
                throw 'INSTALL_DIRECTORY_NOT_EMPTY'
            }
        }
        Assert-WritableDirectory $InstallDirectory
    }
    if ($InstallDirectory -and (Test-Path -LiteralPath (Join-Path $repoRoot 'legal\version.json'))) {
        Assert-WritableDirectory (Join-Path $InstallDirectory 'CANNBot\legal')
    }
    $profileDirectory = Split-Path -Parent $profilePkg
    Report-Setup 'profile-directory'
    foreach ($relative in @('.', '.cannbot-workbench', 'node_modules\@cannbot-plugin')) {
        Assert-WritableDirectory (Join-Path $profileDirectory $relative)
    }
    if (Test-Path -LiteralPath $profilePkg) {
        Report-Setup 'profile-check'
        $profileData = Get-Content -Raw -Encoding UTF8 -LiteralPath $profilePkg | ConvertFrom-Json
        if ($profileData -isnot [PSCustomObject]) { throw 'Invalid desktop profile JSON.' }
        $stream = [IO.File]::Open($profilePkg, 'Open', 'ReadWrite', 'Read')
        $stream.Dispose()
    }
    if ($Executable -and -not $Upgrade -and $Action -ne 'Inspect') { Assert-HostVersion $Executable }
}

function Install-LegalSnapshot([string]$HostExe) {
    $source = Join-Path $repoRoot 'legal'
    $metadata = Join-Path $source 'version.json'
    if (-not [IO.File]::Exists($metadata)) {
        return # Source/legacy installation.
    }
    $target = Join-Path (Split-Path -Parent $HostExe) 'CANNBot\legal'
    [void][IO.Directory]::CreateDirectory($target)
    foreach ($name in @('LICENSE','THIRD_PARTY_NOTICES.md','user-agreement.txt','privacy-policy.txt','version.json')) {
        $parent = if ($name -in @('LICENSE','THIRD_PARTY_NOTICES.md')) { $repoRoot } else { $source }
        $temp = Join-Path $target ([guid]::NewGuid().ToString('N') + '.tmp')
        $destination = Join-Path $target $name
        try {
            [IO.File]::Copy((Join-Path $parent $name), $temp)
            if ([IO.File]::Exists($destination)) { [IO.File]::Replace($temp, $destination, [System.Management.Automation.Language.NullString]::Value) }
            else { [IO.File]::Move($temp, $destination) }
        } finally { [IO.File]::Delete($temp) }
    }
}

function Assert-HostVersion([string]$Executable) {
    Report-Setup 'version'
    $entry = Get-UninstallEntries | Where-Object {
        ($_.DisplayIcon -and $_.DisplayIcon.Trim('"') -eq $Executable) -or
        ($_.InstallLocation -and $_.InstallLocation.TrimEnd('\') -eq (Split-Path -Parent $Executable))
    } | Select-Object -First 1
    $version = Get-InstalledVersion $entry
    if (-not $version) { $version = (Get-Item -LiteralPath $Executable).VersionInfo.ProductVersion }
    & $releaseScript -Action host-version -DshExecutable $Executable -HostVersion $version
    if ($LASTEXITCODE -ne 0) { throw 'INCOMPATIBLE_DSH' }
}

function Download-Installer {
    Report-Setup 'download'
    $target = Join-Path $releaseDir 'official-dsh-setup.exe'
    Say '  downloading DeepSeek Harness (about 280 MB, this can take a few minutes) ...' Gray
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Receive-Installer $officialHost.url $target
    if (-not (Test-Path -LiteralPath $target)) { throw 'download failed' }
    Say "  saved: $target ($([math]::Round((Get-Item -LiteralPath $target).Length / 1MB)) MB)" DarkGray
    return $target
}

function Invoke-OfficialInstaller([string]$Path, [string]$Arguments) {
    $start = [Diagnostics.ProcessStartInfo]::new($Path, $Arguments)
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $process = [Diagnostics.Process]::Start($start)
    try {
        # Start-Process -Wait also waits for the desktop app launched by the wizard.
        $process.WaitForExit()
        return $process.ExitCode
    } finally { $process.Dispose() }
}

function Install-Dsh([string]$installerPath) {
    Assert-DownloadActive
    $version = [Diagnostics.FileVersionInfo]::GetVersionInfo($installerPath).ProductVersion
    # Older feeds omit unattendedVersions. This release has no separate consent page.
    $reviewed = $officialHost.unattendedVersions
    if ($null -eq $reviewed) { $reviewed = @('0.2.2-rc.5') }
    $arguments = @()
    if ($version -and $version -in $reviewed) {
        $arguments += '/S'
        Report-Setup 'install'
        Say "  installing DeepSeek Harness $version in the background" Gray
    } else {
        Report-Setup 'host-wizard'
        Say "  opening the official installer for $version for any required user confirmation" Gray
    }
    # NSIS requires /D= to be the last argument, without quotes even with spaces.
    if ($InstallDirectory) {
        Assert-InstallDirectory $InstallDirectory
        $arguments += '/D=' + $InstallDirectory
    }
    Say ("> {0} {1}" -f [IO.Path]::GetFileName($installerPath), ($arguments -join ' '))
    $exitCode = Invoke-OfficialInstaller $installerPath ($arguments -join ' ')
    Say "  installer exit code: $exitCode" DarkGray
    if ($exitCode -notin @(0, 3010)) { throw "Official installer was cancelled or failed (exit $exitCode)." }
    Report-Setup 'host-check'
    if ($InstallDirectory) {
        $expected = Join-Path $InstallDirectory 'DeepSeek Harness.exe'
        if (-not [IO.File]::Exists($expected)) { throw "Host executable missing from selected folder: $expected" }
        return $expected
    }
    return (Find-Dsh)
}

function Wait-ForInstalledDshToClose {
    if (-not (Get-Process -Name $appProcessName -ErrorAction SilentlyContinue)) { return }
    Report-Setup 'host-open'
    Say '  DeepSeek Harness is open. Save your work and quit it from the tray. Setup will resume automatically.'
    do {
        Assert-DownloadActive
        Start-Sleep -Milliseconds 400
    } while (Get-Process -Name $appProcessName -ErrorAction SilentlyContinue)
    Assert-DownloadActive
}

function Assert-InstallDirectory([string]$Path) {
    if ($Path -notmatch '^[A-Za-z]:\\' -or $Path -match '["\r\n]' -or $Path.TrimEnd('\\') -match '^[A-Za-z]:$') {
        throw 'Choose an absolute local installation folder, not a drive root.'
    }
    if ([IO.Path]::GetFullPath($Path).TrimEnd('\\') -ne $Path.TrimEnd('\\')) { throw 'Choose a normalized installation folder.' }
}

function Ensure-Profile([string]$exe) {
    if (Test-Path -LiteralPath $profilePkg) { return $true }
    Say '  creating the DSH profile in the background ...' Gray
    # Match Desktop's createPluginProfile / initProfile metadata. Desktop owns
    # runtime preparation on its first real launch; no Electron window is needed
    # to install an external bundle. Never replace existing user configuration.
    $directory = Split-Path -Parent $profilePkg
    [void][IO.Directory]::CreateDirectory($directory)
    $manifest = [ordered]@{
        name = 'dsh-profile-desktop'; private = $true; dependencies = @{}
        dsh = @{ profile = @{ bundles = @('@deepseek-ai/dsh-base', '@deepseek-ai/dsh-web-app') } }
    } | ConvertTo-Json -Depth 8
    $files = [ordered]@{
        'cordis.patch.yml' = "[]`n"
        'pnpm-workspace.yaml' = "packages:`n  - .`n`nnodeLinker: hoisted`nautoInstallPeers: false`n"
        'package.json' = $manifest + "`n"
    }
    foreach ($name in $files.Keys) {
        $path = Join-Path $directory $name
        if (Test-Path -LiteralPath $path) { continue }
        $temporary = Join-Path $directory ('.cannbot-profile-' + [Guid]::NewGuid().ToString('N') + '.tmp')
        try {
            [IO.File]::WriteAllText($temporary, $files[$name], [Text.UTF8Encoding]::new($false))
            try { [IO.File]::Move($temporary, $path) }
            catch { if (-not (Test-Path -LiteralPath $path)) { throw } }
        } finally { if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary -Force } }
    }
    return (Test-Path -LiteralPath $profilePkg)
}

function Invoke-CannbotCheck {
    param([string]$ProfilePackage, [string]$ProvisionScript, [string]$DshExecutable)
    if (-not (Test-Path -LiteralPath $ProfilePackage)) {
        Say '  Desktop profile is missing. Run the installer to prepare it.' Yellow
        return 1
    }
    if (-not (Test-Path -LiteralPath $ProvisionScript)) { throw "missing $ProvisionScript" }
    $arguments = @('-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', $ProvisionScript, '-Check')
    if ($DshExecutable) { $arguments += @('-DshExecutable', $DshExecutable) }
    & powershell @arguments | ForEach-Object { Write-Host $_ }
    return [int]$LASTEXITCODE
}

# ---------------------------------------------------------------- main
if ($InspectPath) {
    $detected = Find-Dsh
    [IO.File]::WriteAllText($InspectPath, "[setup]`r`nexecutable=$detected`r`n", [Text.Encoding]::Unicode)
    return
}
$dshExe = Find-Dsh
if ($Check) {
    $checkCode = Invoke-CannbotCheck -ProfilePackage $profilePkg -ProvisionScript $provisionScript -DshExecutable $dshExe
    if (-not $dshExe -or $checkCode -ne 0) { exit 1 }
    Say '  CHECK PASSED - DSH and the CANNBot profile are ready.' Green
    return
}

$releaseDir = Join-Path $repoRoot 'release'
$releaseScript = Join-Path $PSScriptRoot 'release.ps1'
if ($Action -eq 'Inspect') {
    Assert-Environment $dshExe
    Report-Setup 'inspected' -Executable $dshExe
    return
}
if (-not $DisclosureAccepted) { throw 'Open the CANNBot setup wizard to review the release agreements.' }
$snapshot = [IO.File]::Exists((Join-Path $repoRoot 'legal\version.json'))
if (-not $snapshot -and [IO.File]::Exists((Join-Path $PSScriptRoot 'setup-icon.ico'))) { throw 'The accepted agreements are missing. Restart setup.' }
if ($snapshot -and $Action -ne 'Apply') {
    Assert-DshClosed
    Report-Setup 'manifest'
    & $releaseScript -Action manifest -DshExecutable $dshExe
    if ($LASTEXITCODE -ne 0) { throw 'Could not obtain the release manifest.' }
}
$release = Get-Content -LiteralPath (Join-Path $releaseDir 'manifest.json') -Encoding UTF8 -Raw | ConvertFrom-Json
$officialHost = $release.hosts.'win32-x64'
$planFile = Join-Path $releaseDir 'prepared.json'
$installer = Join-Path $releaseDir 'official-dsh-setup.exe'
$archive = Join-Path $releaseDir 'client.tgz'
$stage = Join-Path $releaseDir 'workbench'

Assert-Environment $dshExe
if ($Action -ne 'Apply') {
    if ($snapshot -and -not $dshExe) {
        if (-not [IO.File]::Exists((Join-Path $releaseDir 'host-download-approved'))) { throw 'HOST_NOTICE_REQUIRED' }
    }
    if (Test-Path -LiteralPath $planFile) { [IO.File]::Delete($planFile) }
    if ((-not $dshExe -or $Upgrade) -and -not [IO.File]::Exists($installer)) { $null = Download-Installer }
    if (-not [IO.File]::Exists($archive)) {
        Report-Setup 'client-download'
        Say '> release.ps1 -Action download'
        & $releaseScript -Action download -DshExecutable $dshExe
        if ($LASTEXITCODE -ne 0) { Assert-DownloadActive; throw 'Client download failed.' }
    }
    Report-Setup 'packages'
    Say '> release.ps1 -Action stage'
    & $releaseScript -Action stage -DshExecutable $dshExe
    if ($LASTEXITCODE -ne 0) { throw 'Could not prepare the client dependencies.' }
    Report-Setup 'measure'
    $files = Get-ChildItem -LiteralPath (Get-LongFileSystemPath $stage) -File -Recurse -Force |
        Measure-Object -Property Length -Sum
    $archiveBytes = [IO.FileInfo]::new((Get-LongFileSystemPath $archive)).get_Length()
    $requiredBytes = [long]$files.Sum + $archiveBytes
    Report-Setup 'capacity'
    $volume = [IO.Path]::GetPathRoot($profilePkg)
    if ($volume -match '^[a-z]:') {
        $availableBytes = [IO.DriveInfo]::new($volume).get_AvailableFreeSpace()
        Say "  profile disk $volume - required $requiredBytes bytes, available $availableBytes bytes"
        if ($availableBytes -lt $requiredBytes) { throw 'DISK_FULL' }
    }
    Assert-DshClosed
    @{ buildId = $release.buildId; target = $InstallDirectory; executable = $dshExe; upgrade = [bool]$Upgrade } |
        ConvertTo-Json | Set-Content -LiteralPath $planFile -Encoding UTF8
    Report-Setup 'ready'
    if ($Action -eq 'Prepare') { return }
}

$plan = Get-Content -LiteralPath $planFile -Raw -Encoding UTF8 | ConvertFrom-Json
if ($plan.buildId -ne $release.buildId -or $plan.target -ne $InstallDirectory -or $plan.executable -ne $dshExe -or
    $plan.upgrade -ne [bool]$Upgrade -or -not [IO.File]::Exists((Join-Path $stage 'ready')) -or -not [IO.File]::Exists($archive)) { throw 'PREPARE_AGAIN' }
if (-not $dshExe -or $Upgrade) {
    if (-not [IO.File]::Exists($installer)) { throw 'PREPARE_AGAIN' }
    $dshExe = Install-Dsh $installer
    if (-not $dshExe) { throw 'DeepSeek Harness installation could not be verified.' }
    Assert-HostVersion $dshExe
    Wait-ForInstalledDshToClose
}
# The user or the official installer may have opened DSH since preparation.
Assert-DshClosed
Report-Setup 'profile'
if (-not (Ensure-Profile $dshExe)) { throw 'Cannot create the desktop profile.' }
Report-Setup 'plugin'
Say '> provision.ps1'
& powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $provisionScript -DshExecutable $dshExe -PluginArchive $archive -PluginVersion $release.version -BuildId $release.buildId -PreparedWorkbench $stage
if ($LASTEXITCODE -ne 0) { Assert-DshClosed; throw 'Could not activate the prepared workbench.' }
Install-LegalSnapshot $dshExe
& $releaseScript -Action receipt -DshExecutable $dshExe -HostVersion (Split-Path -Parent $profilePkg)
if ($LASTEXITCODE -ne 0) { throw 'Could not save the installation receipt.' }
Report-Setup 'complete' -Executable $dshExe
