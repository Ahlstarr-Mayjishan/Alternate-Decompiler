[CmdletBinding()]
param([switch]$OpenSettings)
$ErrorActionPreference = 'Stop'
$taskApp = Join-Path $PSScriptRoot 'potassium-rojo-tui.exe'
$taskCommon = Join-Path $PSScriptRoot 'scripts\Release-Common.ps1'
if (-not (Test-Path $taskCommon)) {
    $taskCommon = Join-Path $PSScriptRoot 'dev\scripts\Release-Common.ps1'
}
. $taskCommon
Set-AhlAssociation $taskApp
Write-Host 'Registered Potassium Rojo TUI for AHL files.'
Write-Host 'In Windows Open with, select Potassium Rojo TUI and choose Always.'
Write-Host 'Registration does not replace your existing Windows default-app choice.'
if ($OpenSettings) {
    Start-Process ('ms-settings:defaultapps?registeredAppUser=' + [Uri]::EscapeDataString('Potassium Rojo TUI'))
}
