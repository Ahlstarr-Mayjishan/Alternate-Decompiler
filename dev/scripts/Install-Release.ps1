[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$Package, [string]$InstallRoot = (Split-Path $PSScriptRoot -Parent), [switch]$RegisterAhl, [switch]$VerifyOnly)
. (Join-Path $PSScriptRoot 'Release-Common.ps1')
$Package = Resolve-ReleaseRoot $Package; $InstallRoot = Resolve-ReleaseRoot $InstallRoot
$taskVersion = Verify-Release $Package
if ($VerifyOnly) { Write-Host ('Verified release ' + $taskVersion + '. No installation changes.'); return }
New-Item -ItemType Directory -Path $InstallRoot -Force | Out-Null
$taskTarget = Release-Child $InstallRoot ('releases\' + $taskVersion)
if (Test-Path -LiteralPath $taskTarget) {
    if ((Verify-Release $taskTarget) -ne $taskVersion -or (Release-Hash (Join-Path $taskTarget 'SHA256SUMS.txt')) -ne (Release-Hash (Join-Path $Package 'SHA256SUMS.txt'))) { throw 'This version is already installed with different contents. Use a new version.' }
} else {
    $taskReleaseParent = Release-Child $InstallRoot 'releases'; New-Item -ItemType Directory -Path $taskReleaseParent -Force | Out-Null
    $taskStage = Release-Child $taskReleaseParent ('.install-stage-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $taskStage | Out-Null
    try {
        foreach ($taskFile in Release-Files $Package) {
            $taskRelative = $taskFile.FullName.Substring($Package.Length + 1)
            $taskCopy = Release-Child $taskStage $taskRelative
            New-Item -ItemType Directory -Path (Split-Path $taskCopy -Parent) -Force | Out-Null
            Copy-Item -LiteralPath $taskFile.FullName -Destination $taskCopy
        }
        [void](Verify-Release $taskStage)
        # The version becomes visible only after every copied payload verifies.
        Move-Item -LiteralPath $taskStage -Destination $taskTarget
    } catch {
        # Preserve the owned incomplete staging tree for diagnosis. A retry gets
        # a new stage name; no partial version can become active or block retry.
        throw ('Release copy failed before activation. Current app unchanged; retry is safe. Inspect owned staging at ' + $taskStage + '. ' + $_.Exception.Message)
    }
}
$taskOldPointer = $null; $taskPointer = Release-Child $InstallRoot 'current-release.json'
if (Test-Path -LiteralPath $taskPointer) { $taskOldPointer = Get-Content -LiteralPath $taskPointer -Raw | ConvertFrom-Json }
$taskAlreadyActive = $taskOldPointer -and $taskOldPointer.version -eq $taskVersion
if ($taskAlreadyActive) {
    foreach ($taskName in @('potassium-rojo-tui.exe', 'manifest_to_rojo.exe', 'Start Potassium Rojo TUI.cmd', 'Potassium Decompiler.luau')) {
        $taskCurrentFile = Release-Child $InstallRoot $taskName
        if (-not (Test-Path -LiteralPath $taskCurrentFile -PathType Leaf) -or (Release-Hash $taskCurrentFile) -ne (Release-Hash (Join-Path $taskTarget $taskName))) { $taskAlreadyActive = $false; break }
    }
    if (@(Get-ChildItem -LiteralPath $InstallRoot -File | Where-Object { $_.Name -like 'potassium-rojo*.exe' -and $_.Name -ne 'potassium-rojo-tui.exe' }).Count) { $taskAlreadyActive = $false }
}
if ($taskAlreadyActive) {
    if ($RegisterAhl) { Set-AhlAssociation (Join-Path $InstallRoot 'potassium-rojo-tui.exe') }
    Write-Host ('Release ' + $taskVersion + ' is already active and verified; previous rollback target preserved.')
    return
}
$taskBackup = Release-Child $InstallRoot ('upgrade-backups\' + [DateTime]::UtcNow.ToString('yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $taskBackup -Force | Out-Null
if ($taskOldPointer) { Copy-Item -LiteralPath $taskPointer -Destination (Join-Path $taskBackup 'current-release.json') }
$taskMoved = @(); $taskPublished = @(); $taskReplaced = @()
try {
    # Archive exact old aliases, rather than leaving runnable old apps beside current.
    foreach ($taskFile in Get-ChildItem -LiteralPath $InstallRoot -File -Force | Where-Object { $_.Name -like 'potassium-rojo*.exe' -or $_.Name -eq 'manifest_to_rojo.exe' }) {
        [void](Release-Child $InstallRoot $taskFile.Name)
        $taskSaved = Release-Child $taskBackup $taskFile.Name
        Move-Item -LiteralPath $taskFile.FullName -Destination $taskSaved
        $taskMoved += @{ original = $taskFile.FullName; saved = $taskSaved }
    }
    foreach ($taskName in @('potassium-rojo-tui.exe', 'manifest_to_rojo.exe')) {
        $taskDestination = Release-Child $InstallRoot $taskName
        Copy-Item -LiteralPath (Join-Path $taskTarget $taskName) -Destination $taskDestination
        $taskPublished += $taskDestination
    }
    $taskRootScripts = Release-Child $InstallRoot 'scripts'; New-Item -ItemType Directory -Path $taskRootScripts -Force | Out-Null
    foreach ($taskName in @('Start-Current.ps1', 'Release-Common.ps1', 'Install-Release.ps1', 'Rollback-Release.ps1')) {
        $taskPath = Release-Child $taskRootScripts $taskName
        $taskSaved = Join-Path $taskBackup $taskName
        if (Test-Path -LiteralPath $taskPath) { Copy-Item -LiteralPath $taskPath -Destination $taskSaved }
        $taskReplaced += @{ original = $taskPath; saved = $taskSaved; relative = ('scripts\' + $taskName) }
        Copy-Item -LiteralPath (Join-Path $taskTarget ('scripts\' + $taskName)) -Destination $taskPath -Force
    }
    foreach ($taskName in @('Start Potassium Rojo TUI.cmd', 'Potassium Decompiler.luau')) {
        $taskPath = Release-Child $InstallRoot $taskName
        $taskSaved = Join-Path $taskBackup $taskName
        if (Test-Path -LiteralPath $taskPath) { Copy-Item -LiteralPath $taskPath -Destination $taskSaved }
        $taskReplaced += @{ original = $taskPath; saved = $taskSaved; relative = $taskName }
        Copy-Item -LiteralPath (Join-Path $taskTarget $taskName) -Destination $taskPath -Force
    }
    $taskRecords = @()
    foreach ($taskMove in $taskMoved) { $taskRecords += @{ relative = (Split-Path $taskMove.original -Leaf); backupFile = (Split-Path $taskMove.saved -Leaf); sha256 = (Release-Hash $taskMove.saved) } }
    foreach ($taskReplacedFile in $taskReplaced) {
        if (Test-Path -LiteralPath $taskReplacedFile.saved) { $taskRecords += @{ relative = $taskReplacedFile.relative; backupFile = (Split-Path $taskReplacedFile.saved -Leaf); sha256 = (Release-Hash $taskReplacedFile.saved) } }
    }
    @{ files = $taskRecords; hadPointer = [bool]$taskOldPointer } | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $taskBackup 'upgrade-backup.json') -Encoding UTF8
    if ($RegisterAhl) { Set-AhlAssociation (Join-Path $InstallRoot 'potassium-rojo-tui.exe') }
    $taskPrevious = if ($taskOldPointer -and $taskOldPointer.version -eq $taskVersion) { $taskOldPointer.previousVersion } elseif ($taskOldPointer) { $taskOldPointer.version } else { $null }
    $taskRollbackBackup = if ($taskOldPointer -and $taskOldPointer.version -eq $taskVersion) { $taskOldPointer.backup } else { $taskBackup }
    Publish-ReleasePointer $InstallRoot @{ version = $taskVersion; previousVersion = $taskPrevious; installedUtc = [DateTime]::UtcNow.ToString('o'); backup = $taskRollbackBackup }
    Write-Host ('Installed ' + $taskVersion + '. Launch Start Potassium Rojo TUI.cmd. Older aliases are saved in ' + $taskBackup)
} catch {
    foreach ($taskPath in $taskPublished) { if (Test-Path -LiteralPath $taskPath) { Remove-Item -LiteralPath $taskPath -Force } }
    foreach ($taskMove in $taskMoved) { if (Test-Path -LiteralPath $taskMove.saved) { Move-Item -LiteralPath $taskMove.saved -Destination $taskMove.original } }
    foreach ($taskReplacedFile in $taskReplaced) {
        if (Test-Path -LiteralPath $taskReplacedFile.saved) { Copy-Item -LiteralPath $taskReplacedFile.saved -Destination $taskReplacedFile.original -Force }
        elseif (Test-Path -LiteralPath $taskReplacedFile.original) { Remove-Item -LiteralPath $taskReplacedFile.original -Force }
    }
    throw ('Upgrade could not complete; previous app executables restored. Close old app windows if Windows locked a file, then retry. ' + $_.Exception.Message)
}
