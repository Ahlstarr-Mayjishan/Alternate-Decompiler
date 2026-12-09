$ErrorActionPreference = 'Stop'
$taskInstall = Split-Path $PSScriptRoot -Parent
$taskPointer = Join-Path $taskInstall 'current-release.json'
$taskApplication = Join-Path $taskInstall 'potassium-rojo-tui.exe'
if (Test-Path -LiteralPath $taskPointer -PathType Leaf) {
    $taskCurrent = Get-Content -LiteralPath $taskPointer -Raw | ConvertFrom-Json
    if ($taskCurrent.version -notmatch '^\d+\.\d+\.\d+$') { throw 'Invalid current release pointer.' }
    $taskApplication = Join-Path $taskInstall ('releases\' + $taskCurrent.version + '\potassium-rojo-tui.exe')
}
if (-not (Test-Path -LiteralPath $taskApplication -PathType Leaf)) { throw 'Current app is missing. Run Install-Release.ps1 or Rollback-Release.ps1.' }
# Keep source browsing/config relative to the installation root across releases.
Push-Location $taskInstall
try { & $taskApplication @args; $taskResult = $LASTEXITCODE } finally { Pop-Location }
exit $taskResult
