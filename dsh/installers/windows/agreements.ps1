# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'network.ps1')

function Read-AgreementResource([uri]$Url, [long]$Limit) {
    $stream = [IO.MemoryStream]::new()
    try {
        try {
            Copy-ReleaseResource $Url $Limit $stream '' 6000
            return ,$stream.ToArray()
        } catch {
            $stream.SetLength(0)
            if ($Url.Host -eq 'api.gitcode.com' -and $Url.Query -eq '?ref=master' -and
                $Url.AbsolutePath -match '^/api/v5/repos/cann/cannbot/raw/(\.gitcode/portal/legal/[^/]+\.md)$') {
                Copy-ReleaseResource ('https://raw.gitcode.com/cann/cannbot/raw/master/' + $Matches[1]) $Limit $stream '' 6000
                return ,$stream.ToArray()
            }
            # The raw service can deny anonymous requests for individual files.
            # Its public repository API serves the same master revision.
            if ($Url.Host -ne 'raw.gitcode.com' -or $Url.AbsolutePath -notmatch '^/cann/cannbot/raw/master/(dsh/.+)$') { throw }
            $apiUrl = 'https://api.gitcode.com/api/v5/repos/cann/cannbot/contents/' + $Matches[1] + '?ref=master'
            Copy-ReleaseResource $apiUrl (2 * $Limit) $stream '' 6000
            $file = [Text.Encoding]::UTF8.GetString($stream.ToArray()) | ConvertFrom-Json
            if ($file.encoding -ne 'base64' -or -not $file.content) { throw 'Missing official file content.' }
            $bytes = [Convert]::FromBase64String($file.content)
            if ($bytes.Length -gt $Limit) { throw 'Official document exceeds size limit.' }
            return ,$bytes
        }
    } finally { $stream.Dispose() }
}

$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$destination = Join-Path $root 'legal'
if ([IO.Directory]::Exists($destination)) { return }
$stage = Join-Path $root 'pending-legal'
[void][IO.Directory]::CreateDirectory($stage)
$utf8 = [Text.UTF8Encoding]::new($false, $true)
$source = Get-Content -LiteralPath (Join-Path $root 'installers\common\release-source.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$manifest = $utf8.GetString((Read-AgreementResource $source.manifestUrl 262144)) | ConvertFrom-Json
$version = $manifest.legal.version
if ($version -isnot [string] -or -not $version.Trim()) { throw 'Missing legal version.' }
$effective = $null
foreach ($id in @('user-agreement','privacy-policy')) {
    $doc = @($manifest.legal.documents | Where-Object { $_.id -eq $id })
    if ($doc.Count -ne 1) { throw "Missing $id." }
    $bytes = Read-AgreementResource $doc[0].url 458752
    $text = $utf8.GetString($bytes).TrimStart([char]0xFEFF)
    # Both the legacy text and the portal Markdown carry the same effective-date heading.
    if ($text -notmatch '(?m)^\u751f\u6548\u65e5\u671f\uff1a(\d{4})\u5e74(\d{1,2})\u6708(\d{1,2})\u65e5\s*$') { throw "Invalid $id effective date." }
    $date = [datetime]::new([int]$Matches[1], [int]$Matches[2], [int]$Matches[3]).ToString('yyyy-MM-dd', [Globalization.CultureInfo]::InvariantCulture)
    if (($effective -and $date -ne $effective) -or ($version -match '^\d{4}-\d\d-\d\d$' -and $date -ne $version)) { throw 'Agreement versions differ.' }
    $effective = $date
    [IO.File]::WriteAllBytes((Join-Path $stage ($id + '.txt')), $bytes)
    if (([uri]$doc[0].url).AbsolutePath.EndsWith('.md')) {
        # The Windows agreement reader shows the two prose documents in a native edit control.
        $text = $text -replace '(?m)^#{1,6}[ \t]+','' -replace '<(https?://[^<>\s]+)>','$1'
    }
    [IO.File]::WriteAllText((Join-Path $stage ($id + '.txt.utf16')), ($text -replace '\r?\n', "`r`n"), [Text.Encoding]::Unicode)
}
$metadata = @{ version = $version; effectiveDate = $effective; files = @('LICENSE','THIRD_PARTY_NOTICES.md','user-agreement.txt','privacy-policy.txt') }
[IO.File]::WriteAllText((Join-Path $stage 'version.json'), ($metadata | ConvertTo-Json), $utf8)
# Readers switch only after both original documents, display copies and metadata exist.
[IO.Directory]::Move($stage, $destination)
