[CmdletBinding()]
param([string]$InstallRoot = (Split-Path $PSScriptRoot -Parent), [string]$Version, [string]$Backup, [switch]$RegisterAhl)
. (Join-Path $PSScriptRoot 'Release-Common.ps1')
$InstallRoot = Resolve-ReleaseRoot $InstallRoot
$taskPointer = Release-Child $InstallRoot 'current-release.json'
if (-not $Version -and -not $Backup) {
    if (-not (Test-Path -LiteralPath $taskPointer)) { throw 'No release pointer. Supply -Version of an installed release.' }
    $taskCurrent = Get-Content -LiteralPath $taskPointer -Raw | ConvertFrom-Json
    $Version = $taskCurrent.previousVersion
    if (-not $Version) { $Backup = $taskCurrent.backup }
}
if ($Backup) {
    $taskBackupRoot = Release-Child $InstallRoot 'upgrade-backups'
    $Backup = Resolve-ReleaseRoot $Backup
    if (-not $Backup.StartsWith($taskBackupRoot + '\', [StringComparison]::OrdinalIgnoreCase)) { throw 'Rollback backup must be inside this installation\upgrade-backups.' }
    $taskRecord = Get-Content -LiteralPath (Release-Child $Backup 'upgrade-backup.json') -Raw | ConvertFrom-Json
    foreach ($taskFile in $taskRecord.files) {
        $taskSource = Release-Child $Backup $taskFile.backupFile
        [void](Release-Child $InstallRoot $taskFile.relative)
        if ((Release-Hash $taskSource) -ne $taskFile.sha256) { throw ('Backup checksum mismatch: ' + $taskFile.backupFile) }
    }
    $taskArchive = Release-Child $InstallRoot ('upgrade-backups\before-rollback-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
    New-Item -ItemType Directory -Path $taskArchive -Force | Out-Null
    # Only explicit app aliases are moved. User projects and other executables stay.
    foreach ($taskFile in Get-ChildItem -LiteralPath $InstallRoot -File | Where-Object { $_.Name -like 'potassium-rojo*.exe' -or $_.Name -eq 'manifest_to_rojo.exe' }) {
        Move-Item -LiteralPath $taskFile.FullName -Destination (Release-Child $taskArchive $taskFile.Name)
    }
    foreach ($taskFile in $taskRecord.files) {
        $taskDestination = Release-Child $InstallRoot $taskFile.relative
        New-Item -ItemType Directory -Path (Split-Path $taskDestination -Parent) -Force | Out-Null
        Copy-Item -LiteralPath (Release-Child $Backup $taskFile.backupFile) -Destination $taskDestination -Force
    }
    if ($taskRecord.hadPointer) { Copy-Item -LiteralPath (Release-Child $Backup 'current-release.json') -Destination $taskPointer -Force }
    elseif (Test-Path -LiteralPath $taskPointer) { Remove-Item -LiteralPath $taskPointer -Force }
    if ($RegisterAhl) { Set-AhlAssociation (Join-Path $InstallRoot 'potassium-rojo-tui.exe') }
    Write-Host ('Restored pre-upgrade files from ' + $Backup + '. Current binaries saved in ' + $taskArchive)
    return
}
if ($Version -notmatch '^\d+\.\d+\.\d+$') { throw 'Supply a valid installed release version.' }
$taskPackage = Release-Child $InstallRoot ('releases\' + $Version)
& (Join-Path $PSScriptRoot 'Install-Release.ps1') -Package $taskPackage -InstallRoot $InstallRoot -RegisterAhl:$RegisterAhl
