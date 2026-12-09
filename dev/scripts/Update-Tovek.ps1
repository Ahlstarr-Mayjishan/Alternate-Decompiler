[CmdletBinding()]
param(
    [string]$InstallRoot,
    [string]$CurrentVersion = '',
    [switch]$CheckOnly,
    [switch]$Force,
    [switch]$Json,
    [int]$TimeoutSeconds = 30
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

if (-not $InstallRoot) {
    $localApp = $env:LOCALAPPDATA
    if (-not $localApp) {
        $localApp = [Environment]::GetFolderPath('LocalApplicationData')
    }
    $InstallRoot = Join-Path $localApp 'PotassiumRojoTUI\tools\tovek'
}

$Repo = 'Kiet1308/Tovek'
$ApiUrl = "https://api.github.com/repos/$Repo/releases/latest"
$Headers = @{
    'User-Agent' = 'PotassiumRojoTUI/0.5.0'
    'Accept'     = 'application/vnd.github+json'
}

function Emit-Result([hashtable]$Data) {
    if ($Json) {
        $Data | ConvertTo-Json -Depth 6 -Compress | Write-Output
    } else {
        Write-Host $Data.message
    }
}

function Normalize-Tag([string]$Value) {
    if (-not $Value) { return '' }
    $m = [regex]::Match($Value, '([0-9]+(?:\.[0-9]+)*)')
    if ($m.Success) { return 'v' + $m.Groups[1].Value }
    return $Value.Trim().ToLowerInvariant()
}

try {
    $release = Invoke-RestMethod -Uri $ApiUrl -Headers $Headers -TimeoutSec $TimeoutSeconds
    $latestTag = [string]$release.tag_name
    if (-not $latestTag) {
        throw 'GitHub release response did not include tag_name.'
    }

    $currentDir = Join-Path $InstallRoot 'current'
    $currentExe = Join-Path $currentDir 'luau-lifter.exe'
    $installedMeta = Join-Path $InstallRoot 'installed.json'

    if (-not $CurrentVersion -and (Test-Path -LiteralPath $installedMeta -PathType Leaf)) {
        try {
            $meta = Get-Content -LiteralPath $installedMeta -Raw | ConvertFrom-Json
            if ($meta.tag) { $CurrentVersion = [string]$meta.tag }
        } catch {}
    }

    $normCurrent = Normalize-Tag $CurrentVersion
    $normLatest = Normalize-Tag $latestTag

    if (-not $Force -and $normCurrent -and $normCurrent -eq $normLatest -and (Test-Path -LiteralPath $currentExe -PathType Leaf)) {
        Emit-Result @{
            status         = 'up_to_date'
            updated        = $false
            currentVersion = $CurrentVersion
            latestTag      = $latestTag
            executable     = $currentExe
            message        = "Tovek is already up to date ($latestTag)."
        }
        exit 0
    }

    $zipAsset = $release.assets | Where-Object { $_.name -match 'windows-x86_64\.zip$' } | Select-Object -First 1
    $sumsAsset = $release.assets | Where-Object { $_.name -eq 'SHA256SUMS.txt' } | Select-Object -First 1
    if (-not $zipAsset) {
        throw "Release $latestTag does not contain a windows-x86_64.zip asset."
    }
    if (-not $sumsAsset) {
        throw "Release $latestTag does not contain SHA256SUMS.txt; refusing unverified download."
    }

    if ($CheckOnly) {
        Emit-Result @{
            status         = 'update_available'
            updated        = $false
            currentVersion = $CurrentVersion
            latestTag      = $latestTag
            assetName      = [string]$zipAsset.name
            executable     = $(if (Test-Path -LiteralPath $currentExe -PathType Leaf) { $currentExe } else { '' })
            message        = "Tovek update available: $latestTag (current: $(if ($CurrentVersion) { $CurrentVersion } else { 'none' }))."
        }
        exit 0
    }

    New-Item -ItemType Directory -Path $InstallRoot -Force | Out-Null
    $stage = Join-Path $InstallRoot ('.stage-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
    New-Item -ItemType Directory -Path $stage -Force | Out-Null

    try {
        $zipPath = Join-Path $stage $zipAsset.name
        $sumsPath = Join-Path $stage 'SHA256SUMS.txt'
        Invoke-WebRequest -Uri $sumsAsset.browser_download_url -Headers $Headers -OutFile $sumsPath -TimeoutSec $TimeoutSeconds -UseBasicParsing
        Invoke-WebRequest -Uri $zipAsset.browser_download_url -Headers $Headers -OutFile $zipPath -TimeoutSec ([Math]::Max($TimeoutSeconds, 120)) -UseBasicParsing

        $expectedHash = ''
        foreach ($line in Get-Content -LiteralPath $sumsPath) {
            if ($line -match '^\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*$') {
                if ($Matches[2].Trim() -eq $zipAsset.name) {
                    $expectedHash = $Matches[1].ToLowerInvariant()
                    break
                }
            }
        }
        if (-not $expectedHash) {
            throw "SHA256SUMS.txt did not list checksum for $($zipAsset.name)."
        }

        $actualHash = (Get-FileHash -LiteralPath $zipPath -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actualHash -ne $expectedHash) {
            throw "SHA-256 mismatch for $($zipAsset.name): expected $expectedHash, got $actualHash."
        }

        $extractDir = Join-Path $stage 'extracted'
        Expand-Archive -LiteralPath $zipPath -DestinationPath $extractDir -Force
        $lifter = Get-ChildItem -LiteralPath $extractDir -Recurse -Filter 'luau-lifter.exe' -File | Select-Object -First 1
        if (-not $lifter) {
            throw "Downloaded archive $($zipAsset.name) did not contain luau-lifter.exe."
        }

        # Smoke-test the new binary before promoting it to current.
        $verOut = (& $lifter.FullName --version 2>&1 | Out-String).Trim()
        if ($LASTEXITCODE -ne 0) {
            throw "Downloaded luau-lifter.exe failed --version check (exit $LASTEXITCODE): $verOut"
        }

        $versionedDir = Join-Path $InstallRoot ('versions\' + ($latestTag -replace '[^a-zA-Z0-9._-]', '_'))
        if (Test-Path -LiteralPath $versionedDir) {
            Remove-Item -LiteralPath $versionedDir -Recurse -Force
        }
        New-Item -ItemType Directory -Path (Split-Path $versionedDir -Parent) -Force | Out-Null
        Copy-Item -LiteralPath $lifter.DirectoryName -Destination $versionedDir -Recurse -Force

        # Preserve rollback copy of previous current before swapping.
        $prevDir = Join-Path $InstallRoot 'previous'
        if (Test-Path -LiteralPath $currentDir) {
            if (Test-Path -LiteralPath $prevDir) {
                Remove-Item -LiteralPath $prevDir -Recurse -Force
            }
            Move-Item -LiteralPath $currentDir -Destination $prevDir -Force
        }

        try {
            Copy-Item -LiteralPath $versionedDir -Destination $currentDir -Recurse -Force
        } catch {
            if ((Test-Path -LiteralPath $prevDir) -and -not (Test-Path -LiteralPath $currentDir)) {
                Move-Item -LiteralPath $prevDir -Destination $currentDir -Force
            }
            throw
        }

        $metaObj = [ordered]@{
            tag          = $latestTag
            versionOut   = $verOut
            assetName    = [string]$zipAsset.name
            sha256       = $actualHash
            executable   = $currentExe
            updatedUtc   = [DateTime]::UtcNow.ToString('o')
            rollbackPath = $(if (Test-Path -LiteralPath $prevDir) { $prevDir } else { '' })
        }
        $metaObj | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $installedMeta -Encoding UTF8

        Emit-Result @{
            status         = 'updated'
            updated        = $true
            currentVersion = $CurrentVersion
            latestTag      = $latestTag
            versionOut     = $verOut
            sha256         = $actualHash
            executable     = $currentExe
            message        = "Updated Tovek to $latestTag ($verOut, SHA-256 verified)."
        }
        exit 0
    } finally {
        if (Test-Path -LiteralPath $stage) {
            Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
} catch {
    Emit-Result @{
        status  = 'error'
        updated = $false
        message = "Tovek update failed: $($_.Exception.Message)"
    }
    exit 1
}
