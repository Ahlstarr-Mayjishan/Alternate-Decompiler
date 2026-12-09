Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
function Release-Hash([string]$Path) {
    $taskStream = [IO.File]::OpenRead($Path)
    $taskSha = [Security.Cryptography.SHA256]::Create()
    try { return ([BitConverter]::ToString($taskSha.ComputeHash($taskStream))).Replace('-', '').ToLowerInvariant() }
    finally { $taskSha.Dispose(); $taskStream.Dispose() }
}
function Resolve-ReleaseRoot([string]$Path) {
    $taskResolved = [IO.Path]::GetFullPath($Path).TrimEnd('\', '/')
    if ($taskResolved -eq [IO.Path]::GetPathRoot($taskResolved).TrimEnd('\', '/')) { throw 'A drive root cannot be an installation root.' }
    $taskCursor = $taskResolved
    while ($taskCursor) {
        if (Test-Path -LiteralPath $taskCursor) {
            $taskInfo = Get-Item -LiteralPath $taskCursor -Force
            if ($taskInfo.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw ('Reparse points are not accepted in release paths: ' + $taskCursor) }
        }
        $taskParent = Split-Path $taskCursor -Parent
        if ($taskParent -eq $taskCursor) { break }
        $taskCursor = $taskParent
    }
    return $taskResolved
}
function Release-Child([string]$Root, [string]$Relative) {
    if ([IO.Path]::IsPathRooted($Relative) -or $Relative.Contains(':') -or ([regex]::Split($Relative, '[\\/]') -contains '..')) { throw ('Invalid relative release path: ' + $Relative) }
    $taskChild = [IO.Path]::GetFullPath((Join-Path $Root $Relative))
    if (-not $taskChild.StartsWith($Root.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) { throw ('Release path escapes root: ' + $taskChild) }
    [void](Resolve-ReleaseRoot $taskChild)
    return $taskChild
}
function Release-Files([string]$Root) {
    $taskQueue = New-Object 'System.Collections.Generic.Queue[string]'; $taskQueue.Enqueue($Root)
    while ($taskQueue.Count) {
        foreach ($taskInfo in Get-ChildItem -LiteralPath $taskQueue.Dequeue() -Force) {
            if ($taskInfo.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw ('Reparse point in package: ' + $taskInfo.FullName) }
            if ($taskInfo.PSIsContainer) { $taskQueue.Enqueue($taskInfo.FullName) } else { $taskInfo }
        }
    }
}
function Verify-Release([string]$Package) {
    $Package = Resolve-ReleaseRoot $Package
    $taskSums = Join-Path $Package 'SHA256SUMS.txt'
    if (-not (Test-Path -LiteralPath $taskSums -PathType Leaf)) { throw 'Missing SHA256SUMS.txt.' }
    $taskExpected = @{}
    foreach ($taskLine in Get-Content -LiteralPath $taskSums -Encoding UTF8) {
        if ($taskLine -notmatch '^([0-9a-f]{64})  (.+)$') { throw ('Malformed checksum line: ' + $taskLine) }
        $taskHash = $Matches[1]; $taskRelative = $Matches[2]
        if ($taskExpected.ContainsKey($taskRelative.Replace('/', '\'))) { throw ('Duplicate checksum path: ' + $taskRelative) }
        $taskFile = Release-Child $Package $taskRelative
        if (-not (Test-Path -LiteralPath $taskFile -PathType Leaf)) { throw ('Missing package file: ' + $taskRelative) }
        if ((Release-Hash $taskFile) -ne $taskHash) { throw ('Checksum mismatch: ' + $taskRelative) }
        $taskExpected[$taskRelative.Replace('/', '\')] = $taskHash
    }
    foreach ($taskFile in Release-Files $Package) {
        $taskRelative = $taskFile.FullName.Substring($Package.Length + 1)
        if ($taskRelative -ne 'SHA256SUMS.txt' -and -not $taskExpected.ContainsKey($taskRelative)) { throw ('Unlisted package file: ' + $taskRelative) }
    }
    $taskCargo = Get-Content -LiteralPath (Join-Path $Package 'Cargo.toml') -Raw
    $taskMatch = [regex]::Match($taskCargo, '(?m)^version\s*=\s*"([0-9]+\.[0-9]+\.[0-9]+)"')
    if (-not $taskMatch.Success) { throw 'Invalid package version.' }
    foreach ($taskExe in @('potassium-rojo-tui.exe', 'manifest_to_rojo.exe')) {
        $taskVersion = (& (Join-Path $Package $taskExe) --version | Out-String).Trim()
        if ($LASTEXITCODE -ne 0 -or -not $taskVersion.Contains($taskMatch.Groups[1].Value + ' hierarchy-v2')) { throw ('Binary version mismatch: ' + $taskExe) }
    }
    return $taskMatch.Groups[1].Value
}
function Set-AhlAssociation {
    param([string]$Application, [string]$RegistrationRoot = 'HKCU:\Software', [switch]$SkipNotify)
    if (-not (Test-Path -LiteralPath $Application -PathType Leaf)) { throw 'AHL application executable is missing.' }
    $Application = (Resolve-Path -LiteralPath $Application).Path
    if ($RegistrationRoot -ne 'HKCU:\Software' -and $RegistrationRoot -notmatch '^HKCU:\\Software\\Potassium-Association-QA-[0-9a-f]{32}$') { throw 'AHL registration accepts only the current-user software hive or an isolated QA key.' }
    # Registry New-Item -Force replaces existing keys and their values. The
    # registry API creates missing parents while preserving existing entries.
    $taskEnsureKey = {
        param([string[]]$Paths)
        foreach ($taskPath in $Paths) {
            $taskKey = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey($taskPath.Substring(6))
            $taskKey.Dispose()
        }
    }
    $taskClasses = Join-Path $RegistrationRoot 'Classes'; $taskProgId = 'Ahlstarr.PotassiumExport.1'
    $taskName = 'Potassium Rojo TUI'
    $taskDescription = 'Open Potassium AHL exports and convert scripts/remotes into an editable workspace.'
    $taskCommand = '"' + $Application + '" --input "%1"'
    $taskIcon = '"' + $Application + '",0'
    $taskProg = Join-Path $taskClasses $taskProgId
    & $taskEnsureKey -Paths @("$taskProg\shell\open\command")
    Set-Item -LiteralPath $taskProg -Value 'AHL Potassium Export'
    Set-Item -LiteralPath "$taskProg\shell\open\command" -Value $taskCommand
    New-ItemProperty -LiteralPath $taskProg -Name 'FriendlyTypeName' -PropertyType String -Value 'Potassium AHL export' -Force | Out-Null
    & $taskEnsureKey -Paths @("$taskProg\DefaultIcon", "$taskProg\Application")
    Set-Item -LiteralPath "$taskProg\DefaultIcon" -Value $taskIcon
    New-ItemProperty -LiteralPath "$taskProg\Application" -Name 'ApplicationName' -PropertyType String -Value $taskName -Force | Out-Null
    New-ItemProperty -LiteralPath "$taskProg\Application" -Name 'ApplicationDescription' -PropertyType String -Value $taskDescription -Force | Out-Null
    New-ItemProperty -LiteralPath "$taskProg\Application" -Name 'ApplicationIcon' -PropertyType String -Value $taskIcon -Force | Out-Null
    $taskApp = Join-Path $taskClasses ('Applications\' + [IO.Path]::GetFileName($Application))
    & $taskEnsureKey -Paths @("$taskApp\shell\open\command", "$taskApp\SupportedTypes", "$taskApp\DefaultIcon")
    New-ItemProperty -LiteralPath $taskApp -Name 'FriendlyAppName' -PropertyType String -Value $taskName -Force | Out-Null
    New-ItemProperty -LiteralPath "$taskApp\SupportedTypes" -Name '.ahl' -PropertyType String -Value '' -Force | Out-Null
    Set-Item -LiteralPath "$taskApp\shell\open\command" -Value $taskCommand
    Set-Item -LiteralPath "$taskApp\DefaultIcon" -Value $taskIcon
    $taskAppPath = Join-Path $RegistrationRoot ('Microsoft\Windows\CurrentVersion\App Paths\' + [IO.Path]::GetFileName($Application))
    & $taskEnsureKey -Paths @($taskAppPath)
    Set-Item -LiteralPath $taskAppPath -Value $Application
    $taskCapabilityPath = 'Ahlstarr\Potassium Rojo TUI\Capabilities'
    $taskCapability = Join-Path $RegistrationRoot $taskCapabilityPath
    & $taskEnsureKey -Paths @("$taskCapability\FileAssociations")
    New-ItemProperty -LiteralPath $taskCapability -Name 'ApplicationName' -PropertyType String -Value $taskName -Force | Out-Null
    New-ItemProperty -LiteralPath $taskCapability -Name 'ApplicationDescription' -PropertyType String -Value $taskDescription -Force | Out-Null
    New-ItemProperty -LiteralPath $taskCapability -Name 'ApplicationIcon' -PropertyType String -Value $taskIcon -Force | Out-Null
    New-ItemProperty -LiteralPath "$taskCapability\FileAssociations" -Name '.ahl' -PropertyType String -Value $taskProgId -Force | Out-Null
    $taskRegistered = Join-Path $RegistrationRoot 'RegisteredApplications'
    & $taskEnsureKey -Paths @($taskRegistered)
    New-ItemProperty -LiteralPath $taskRegistered -Name $taskName -PropertyType String -Value ($RegistrationRoot.Substring(6) + '\' + $taskCapabilityPath) -Force | Out-Null
    $taskExtension = Join-Path $taskClasses '.ahl'
    & $taskEnsureKey -Paths @("$taskExtension\OpenWithProgids")
    New-ItemProperty -LiteralPath "$taskExtension\OpenWithProgids" -Name $taskProgId -PropertyType String -Value '' -Force | Out-Null
    $taskExisting = (Get-Item -LiteralPath $taskExtension).GetValue('')
    if (-not $taskExisting -or $taskExisting -eq $taskProgId) { Set-Item -LiteralPath $taskExtension -Value $taskProgId }
    # Register an available handler; protected UserChoice is only set by Windows UI.
    if ($SkipNotify) { return }
    if (-not ('AhlReleaseNotify' -as [type])) {
        Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; public static class AhlReleaseNotify { [DllImport("shell32.dll")] public static extern void SHChangeNotify(uint e, uint f, IntPtr a, IntPtr b); }'
    }
    [AhlReleaseNotify]::SHChangeNotify(0x08000000, 0, [IntPtr]::Zero, [IntPtr]::Zero)
}
function Publish-ReleasePointer([string]$InstallRoot, [object]$Pointer) {
    $taskPointer = Release-Child $InstallRoot 'current-release.json'
    $taskTemp = Release-Child $InstallRoot ('.current-release-' + [guid]::NewGuid().ToString('N') + '.tmp')
    $taskJson = $Pointer | ConvertTo-Json -Depth 6
    [IO.File]::WriteAllText($taskTemp, $taskJson, (New-Object Text.UTF8Encoding($false)))
    if (Test-Path -LiteralPath $taskPointer) {
        # Windows PowerShell marshals a null string as an empty path on .NET
        # Framework; use a real owned backup name for the atomic replacement.
        $taskPreviousPointer = Release-Child $InstallRoot ('.previous-release-' + [guid]::NewGuid().ToString('N') + '.tmp')
        [IO.File]::Replace($taskTemp, $taskPointer, $taskPreviousPointer)
        try { Remove-Item -LiteralPath $taskPreviousPointer -Force } catch { Write-Warning ('Saved pointer retained at ' + $taskPreviousPointer) }
    }
    else { [IO.File]::Move($taskTemp, $taskPointer) }
}
