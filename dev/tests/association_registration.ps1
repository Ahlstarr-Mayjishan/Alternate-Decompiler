[CmdletBinding()]
param([string]$Application, [string]$Report)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path (Split-Path $PSScriptRoot -Parent) 'scripts\Release-Common.ps1')
$taskRoot = 'HKCU:\Software\Potassium-Association-QA-' + [guid]::NewGuid().ToString('N')
$taskChecks = @()
function Assert([bool]$Condition, [string]$Message) { if (-not $Condition) { throw $Message } }
function Value([string]$Key, [string]$Name = '') { return (Get-Item -LiteralPath $Key).GetValue($Name) }
$taskTemp = Join-Path ([IO.Path]::GetTempPath()) ('potassium-association-' + [guid]::NewGuid().ToString('N'))
try {
    New-Item -ItemType Directory -Path $taskTemp | Out-Null
    $taskApp = Join-Path $taskTemp 'Potassium kiểm thử.exe'
    Copy-Item -LiteralPath $Application -Destination $taskApp
    $taskExtension = "$taskRoot\Classes\.ahl"
    $taskChoice = "$taskRoot\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.ahl\UserChoice"
    New-Item -Path $taskExtension, "$taskExtension\OpenWithProgids", $taskChoice, "$taskRoot\RegisteredApplications" -Force | Out-Null
    Set-Item -LiteralPath $taskExtension -Value 'OtherApp.Export'
    New-ItemProperty -LiteralPath "$taskExtension\OpenWithProgids" -Name 'OtherApp.Export' -Value '' -PropertyType String | Out-Null
    New-ItemProperty -LiteralPath $taskChoice -Name 'ProgId' -Value 'OtherApp.Export' -PropertyType String | Out-Null
    New-ItemProperty -LiteralPath $taskChoice -Name 'Hash' -Value 'QA sentinel, never a real protected hash' -PropertyType String | Out-Null
    New-ItemProperty -LiteralPath "$taskRoot\RegisteredApplications" -Name 'Other App' -Value 'Software\OtherApp\Capabilities' -PropertyType String | Out-Null
    foreach ($taskIteration in 1..2) {
        Set-AhlAssociation -Application $taskApp -RegistrationRoot $taskRoot -SkipNotify
        Assert ((Value $taskExtension) -eq 'OtherApp.Export') 'An existing different default was replaced.'
        Assert ((Value $taskChoice 'ProgId') -eq 'OtherApp.Export' -and (Value $taskChoice 'Hash') -eq 'QA sentinel, never a real protected hash') 'UserChoice was modified.'
        Assert ((Value "$taskRoot\RegisteredApplications" 'Other App') -eq 'Software\OtherApp\Capabilities') 'Another registered application was removed.'
        Assert ($null -ne (Value "$taskExtension\OpenWithProgids" 'OtherApp.Export')) 'Another Open With handler was removed.'
    }
    $taskChecks += 'Repeated registration preserves another app default, protected-choice sentinel and unrelated handlers/applications'
    $taskProg = "$taskRoot\Classes\Ahlstarr.PotassiumExport.1"
    $taskApplication = "$taskRoot\Classes\Applications\$([IO.Path]::GetFileName($taskApp))"
    $taskExpectedCommand = '"' + $taskApp + '" --input "%1"'
    Assert ((Value "$taskProg\shell\open\command") -eq $taskExpectedCommand -and (Value "$taskApplication\shell\open\command") -eq $taskExpectedCommand) 'Executable/input quoting is incorrect.'
    Assert ((Value $taskApplication 'FriendlyAppName') -eq 'Potassium Rojo TUI' -and $null -ne (Value "$taskApplication\SupportedTypes" '.ahl')) 'Friendly name or supported file type is missing.'
    $taskCapabilityReference = Value "$taskRoot\RegisteredApplications" 'Potassium Rojo TUI'
    Assert ((Value "HKCU:\$taskCapabilityReference\FileAssociations" '.ahl') -eq 'Ahlstarr.PotassiumExport.1') 'Registered application capabilities do not resolve.'
    $taskChecks += 'Unicode/space executable paths and input argument are quoted; app name, supported type and capabilities resolve'
    Set-Item -LiteralPath $taskExtension -Value ''
    Set-AhlAssociation -Application $taskApp -RegistrationRoot $taskRoot -SkipNotify
    Assert ((Value $taskExtension) -eq 'Ahlstarr.PotassiumExport.1') 'Empty extension default was not registered.'
    $taskChecks += 'An unclaimed extension receives the handler without writing UserChoice'
    $taskRejected = $false
    try { Set-AhlAssociation -Application $taskApp -RegistrationRoot 'HKLM:\Software' -SkipNotify } catch { $taskRejected = $true }
    Assert $taskRejected 'An unsafe registry target was accepted.'
    $taskAbsentRoot = 'HKCU:\Software\Potassium-Association-QA-' + [guid]::NewGuid().ToString('N')
    $taskRejected = $false
    try { Set-AhlAssociation -Application (Join-Path $taskTemp 'missing.exe') -RegistrationRoot $taskAbsentRoot -SkipNotify } catch { $taskRejected = $true }
    Assert ($taskRejected -and -not (Test-Path -LiteralPath $taskAbsentRoot)) 'Missing executable created registration state.'
    $taskChecks += 'Machine-wide/unsafe targets and missing executables are rejected before registration'
} finally {
    Assert ($taskRoot -match '^HKCU:\\Software\\Potassium-Association-QA-[0-9a-f]{32}$') 'Invalid QA cleanup scope.'
    if (Test-Path -LiteralPath $taskRoot) { Remove-Item -LiteralPath $taskRoot -Recurse -Force }
    $taskResolvedTemp = [IO.Path]::GetFullPath($taskTemp)
    Assert ($taskResolvedTemp.StartsWith([IO.Path]::GetFullPath([IO.Path]::GetTempPath()), [StringComparison]::OrdinalIgnoreCase) -and [IO.Path]::GetFileName($taskResolvedTemp) -match '^potassium-association-[0-9a-f]{32}$') 'Invalid temporary cleanup scope.'
    if (Test-Path -LiteralPath $taskResolvedTemp) { Remove-Item -LiteralPath $taskResolvedTemp -Recurse -Force }
}
Assert (-not (Test-Path -LiteralPath $taskRoot) -and -not (Test-Path -LiteralPath $taskTemp)) 'Owned QA state was not cleaned.'
$taskChecks += 'Owned QA registry namespace and temporary executable are removed; real associations are outside the test scope'
[ordered]@{ passed = $true; checks = $taskChecks; realAssociationChanged = $false; cleanupVerified = $true } | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $Report -Encoding UTF8
Write-Host ('AHL association: ' + $taskChecks.Count + ' checks passed.')
