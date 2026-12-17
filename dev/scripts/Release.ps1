[CmdletBinding()]
param(
    [string]$SourceRoot = (Split-Path $PSScriptRoot -Parent),
    [string]$Cargo = 'cargo',
    [string]$Python = 'python',
    [string]$Luau = 'luau',
    [string]$Rojo = 'rojo',
    [string]$Stylua = 'stylua',
    [string]$CargoHome,
    [string]$TargetDirectory,
    [string]$OutputDirectory,
    [string]$RealInput,
    [string]$ExecutorReport,
    [switch]$WindowsTerminal,
    [string]$Terminal,
    [string]$Studio,
    [int]$SoakBatches = 125,
    [int]$SoakSeconds = 60,
    [switch]$Online
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'Release-Common.ps1')
function Tool([string]$Name) {
    if (Test-Path -LiteralPath $Name -PathType Leaf) { return (Resolve-Path -LiteralPath $Name).Path }
    $taskCommand = Get-Command $Name -CommandType Application -ErrorAction Stop | Select-Object -First 1
    return $taskCommand.Source
}
$SourceRoot = (Resolve-Path -LiteralPath $SourceRoot).Path
$taskCargo = Tool $Cargo; $taskPython = Tool $Python; $taskLuau = Tool $Luau; $taskRojo = Tool $Rojo; $taskStylua = Tool $Stylua
$env:PATH = (Split-Path $taskCargo -Parent) + ';' + $env:PATH
if ($CargoHome) { $env:CARGO_HOME = (Resolve-Path -LiteralPath $CargoHome).Path }
if (-not $TargetDirectory) { $TargetDirectory = Join-Path $SourceRoot '.build\cargo' }
$env:CARGO_TARGET_DIR = [IO.Path]::GetFullPath($TargetDirectory)
$taskVersionMatch = [regex]::Match((Get-Content -LiteralPath (Join-Path $SourceRoot 'Cargo.toml') -Raw), '(?m)^version\s*=\s*"([0-9]+\.[0-9]+\.[0-9]+)"')
if (-not $taskVersionMatch.Success) { throw 'Could not read package version.' }
$taskVersion = $taskVersionMatch.Groups[1].Value
function Source-Snapshot {
    $taskSnapshot = [ordered]@{}
    $taskInputs = @('Cargo.toml', 'Cargo.lock', 'Potassium Decompiler.luau', 'Enable AHL files.ps1', 'Enable AHL files.cmd')
    foreach ($taskFolder in @('src', 'tests', 'scripts', 'vendor')) {
        foreach ($taskInput in Get-ChildItem -LiteralPath (Join-Path $SourceRoot $taskFolder) -File -Recurse | Where-Object { $taskFolder -eq 'vendor' -or $_.Extension -in @('.rs', '.py', '.ps1', '.cmd', '.luau', '.rbxlx', '.rbxmx') }) {
            $taskInputs += $taskInput.FullName.Substring($SourceRoot.Length + 1)
        }
    }
    foreach ($taskInput in $taskInputs | Sort-Object -Unique) { $taskSnapshot[$taskInput.Replace('\', '/')] = Release-Hash (Join-Path $SourceRoot $taskInput) }
    return $taskSnapshot
}
$taskSourceSnapshot = Source-Snapshot
if (-not $OutputDirectory) { $OutputDirectory = Join-Path $SourceRoot ('.build\release-' + $taskVersion + '-' + [guid]::NewGuid().ToString('N').Substring(0, 8)) }
$taskRun = [IO.Path]::GetFullPath($OutputDirectory)
if (Test-Path -LiteralPath $taskRun) { throw 'Choose a fresh output directory. Previous results are never removed.' }
$taskBin = Join-Path $taskRun 'bin'; $taskReports = Join-Path $taskRun 'reports'
New-Item -ItemType Directory -Path $taskBin, $taskReports -Force | Out-Null
$taskGate = [ordered]@{ version = $taskVersion; passed = $false; startedUtc = [DateTime]::UtcNow.ToString('o'); phases = @(); toolchain = @{}; sourceSha256 = $taskSourceSnapshot; limits = @('Executor runtime needs separate real-user validation.', 'Studio automation checks edit-context data; it does not exercise interactive editor workflows.', 'Windows Terminal check reads ConPTY backing cells, not GPU pixels.', 'Deterministic packaging does not assert bit-identical compiler output.') }
function Run([string]$Label, [string]$Executable, [string[]]$Arguments) {
    $taskStart = [Diagnostics.Stopwatch]::StartNew()
    Write-Host ('Checking ' + $Label + '...')
    # Cargo uses stderr for successful progress as well. Windows PowerShell 5
    # can otherwise turn that text into a terminating NativeCommandError.
    $taskPriorPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        & $Executable @Arguments 2>&1 | Tee-Object -FilePath (Join-Path $taskReports ($Label + '.log')) | Write-Host
        $taskExit = $LASTEXITCODE
    } finally { $ErrorActionPreference = $taskPriorPreference }
    $taskGate.phases += [ordered]@{ name = $Label; exitCode = $taskExit; seconds = [Math]::Round($taskStart.Elapsed.TotalSeconds, 3) }
    if ($taskExit -ne 0) { throw ($Label + ' failed with exit code ' + $taskExit + '. Inspect its saved log.') }
}
Push-Location $SourceRoot
try {
    $taskGate.toolchain.cargo = (& $taskCargo --version | Out-String).Trim()
    $taskGate.toolchain.rustc = (& (Join-Path (Split-Path $taskCargo -Parent) 'rustc.exe') --version | Out-String).Trim()
    $taskGate.toolchain.python = (& $taskPython --version | Out-String).Trim()
    $taskGate.toolchain.rojo = (& $taskRojo --version | Out-String).Trim()
    $taskCargoFlags = @('--locked'); if (-not $Online) { $taskCargoFlags += '--offline' }
    Run 'format-rust' $taskCargo @('fmt', '--package', 'rbxl-script-extractor', '--check')
    Run 'format-luau' $taskStylua @('--syntax', 'Luau', '--check', 'Potassium Decompiler.luau')
    Run 'vendor-source' $taskPython @('tests\vendor_source_audit.py', '--source', $SourceRoot, '--report', (Join-Path $taskReports 'VENDOR-SOURCE.json'))
    Run 'embed-list' $taskPython @('tests\embed_list.py')
    # Analyzer, Live receiver and MCP suites gate the release (-B: no __pycache__ in the hashed source folders; reports go under the build folder).
    Run 'pacing' $taskPython @('-I', '-B', 'tests\pacing.py')
    Run 'arg-types' $taskPython @('-I', '-B', 'tests\arg_types.py')
    Run 'live-evidence' $taskPython @('-I', '-B', 'tests\live_evidence.py')
    Run 'live-receiver' $taskPython @('-I', '-B', 'tests\live_receiver.py')
    Run 'live-probe' $taskPython @('-I', '-B', 'tests\live_probe.py')
    Run 'reference-analysis' $taskPython @('-I', '-B', 'tests\reference_analysis.py', '--report', (Join-Path $taskReports 'REFERENCE-ANALYSIS.json'), '--benchmark', '0')
    Run 'knowledge-analysis' $taskPython @('-I', '-B', 'tests\knowledge_analysis.py', '--report', (Join-Path $taskReports 'KNOWLEDGE-ANALYSIS.json'))
    Run 'clippy' $taskCargo (@('clippy', '--all-targets') + $taskCargoFlags + @('--', '-D', 'warnings'))
    Run 'rust-tests' $taskCargo (@('test', '--all-targets') + $taskCargoFlags)
    Run 'build-release' $taskCargo (@('build', '--release', '--bins') + $taskCargoFlags)
    foreach ($taskExe in @('potassium-rojo-tui.exe', 'manifest_to_rojo.exe')) {
        Copy-Item -LiteralPath (Join-Path $env:CARGO_TARGET_DIR ('release\' + $taskExe)) -Destination (Join-Path $taskBin $taskExe)
        $taskReported = (& (Join-Path $taskBin $taskExe) --version | Out-String).Trim()
        if ($LASTEXITCODE -ne 0 -or -not $taskReported.Contains($taskVersion + ' hierarchy-v2')) { throw ('Executable version mismatch: ' + $taskExe) }
    }
    Run 'portable-exporter' $taskPython @('tests\portable_exporter.py', '--luau', $taskLuau, '--bin-dir', $taskBin, '--report', (Join-Path $taskReports 'PORTABLE-EXPORTER.json'))
    Run 'direct-import' $taskPython @('tests\direct_import.py', '--luau', $taskLuau, '--rojo', $taskRojo, '--bin-dir', $taskBin, '--report', (Join-Path $taskReports 'DIRECT-IMPORT.json'))
    Run 'legacy-integration' $taskPython @('tests\integration.py', '--luau', $taskLuau, '--rojo', $taskRojo, '--bin-dir', $taskBin)
    Run 'native-ux' $taskPython @('tests\ux_windows.py', '--bin-dir', $taskBin, '--report-dir', $taskReports)
    Run 'load-stress' $taskPython @('tests\load_stress.py', '--bin-dir', $taskBin, '--report', (Join-Path $taskReports 'LOAD-STRESS.json'))
    Run 'mouse-soak' $taskPython @('tests\mouse_soak.py', '--exe', (Join-Path $taskBin 'potassium-rojo-tui.exe'), '--report', (Join-Path $taskReports 'MOUSE-SOAK.json'), '--batches', $SoakBatches.ToString(), '--minimum-seconds', $SoakSeconds.ToString())
    if ($RealInput) { Run 'real-input' $taskPython @('tests\real_input.py', '--bin-dir', $taskBin, '--input', $RealInput, '--rojo', $taskRojo, '--report', (Join-Path $taskReports 'REAL-INPUT.json')) }
    else { $taskGate.phases += @{name = 'real-input'; skipped = $true; reason = 'Supply -RealInput for real-place release validation.'} }
    if ($WindowsTerminal) {
        $taskWTArgs = @('tests\windows_terminal.py', '--exe', (Join-Path $taskBin 'potassium-rojo-tui.exe'), '--report', (Join-Path $taskReports 'WINDOWS-TERMINAL.json'))
        if ($Terminal) { $taskWTArgs += @('--terminal', $Terminal) }
        if ($RealInput) { $taskWTArgs += @('--real-input', $RealInput) }
        Run 'windows-terminal' $taskPython $taskWTArgs
    } else { $taskGate.phases += @{name = 'windows-terminal'; skipped = $true; reason = 'Use -WindowsTerminal for an isolated real Terminal window.'} }
    if ($Studio) {
        $taskStudio = Tool $Studio
        $taskStudioPrivate = Join-Path $taskRun 'studio-private'; New-Item -ItemType Directory -Path $taskStudioPrivate -Force | Out-Null
        $taskStudioInput = if ($RealInput) { $RealInput } else { Join-Path $SourceRoot 'tests\hierarchy.rbxlx' }
        $taskStudioWorkspace = Join-Path $taskStudioPrivate 'workspace'; $taskStudioPlace = Join-Path $taskStudioPrivate 'rebuilt.rbxlx'
        Run 'studio-convert' (Join-Path $taskBin 'potassium-rojo-tui.exe') @('--convert', $taskStudioInput, $taskStudioWorkspace, 'Studio release QA')
        Run 'studio-rojo-build' $taskRojo @('build', $taskStudioWorkspace, '-o', $taskStudioPlace)
        $taskStudioReport = Join-Path $taskStudioPrivate 'STUDIO.json'
        Run 'studio' $taskPython @('tests\studio_windows.py', '--studio', $taskStudio, '--place', $taskStudioPlace, '--report', $taskStudioReport)
        Copy-Item -LiteralPath $taskStudioReport -Destination (Join-Path $taskReports 'STUDIO.json')
    } else { $taskGate.phases += @{name = 'studio'; skipped = $true; reason = 'Supply -Studio <RobloxStudioBeta.exe> for real edit-context import validation.'} }
    Run 'release-safety' $taskPython @('tests\release_safety.py', '--source', $SourceRoot, '--bin-dir', $taskBin, '--report', (Join-Path $taskReports 'RELEASE-SAFETY.json'))
    Run 'association-registration' (Tool 'powershell.exe') @('-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $SourceRoot 'tests\association_registration.ps1'), '-Application', (Join-Path $taskBin 'potassium-rojo-tui.exe'), '-Report', (Join-Path $taskReports 'AHL-ASSOCIATION.json'))
    if ($ExecutorReport) {
        $taskExecutorReport = Get-Content -LiteralPath $ExecutorReport -Raw | ConvertFrom-Json
        if (-not $taskExecutorReport.passed -or $taskExecutorReport.version -ne $taskVersion -or $taskExecutorReport.exporter_sha256 -ne (Release-Hash (Join-Path $SourceRoot 'Potassium Decompiler.luau'))) { throw 'Live executor report failed or does not match this exporter/version.' }
        if ($taskExecutorReport.tui_sha256 -ne (Release-Hash (Join-Path $taskBin 'potassium-rojo-tui.exe'))) { throw 'Live artifacts were verified using a different TUI binary. Recheck fidelity using this build.' }
        foreach ($taskProof in @($taskExecutorReport.fixture, $taskExecutorReport.native_module)) {
            if (-not $taskProof.passed -or -not $taskProof.hierarchy_verified -or -not $taskProof.source_sha256_verified -or -not $taskProof.rojo_roundtrip_verified -or -not $taskProof.input_unchanged) { throw 'Live executor artifact fidelity evidence is incomplete.' }
        }
        Copy-Item -LiteralPath $ExecutorReport -Destination (Join-Path $taskReports 'EXECUTOR.json')
        $taskRuntimeBound = $taskExecutorReport.fixture.execution_source_bound -and $taskExecutorReport.native_module.execution_source_bound
        $taskAdditionalProofs = @{}
        foreach ($taskProofName in @('live_session', 'nil_subtree', 'native_place')) {
            if ($taskExecutorReport.PSObject.Properties.Name -contains $taskProofName) {
                $taskProof = $taskExecutorReport.$taskProofName
                if (-not $taskProof.passed -or -not $taskProof.hierarchy_verified -or -not $taskProof.source_sha256_verified -or -not $taskProof.rojo_roundtrip_verified -or -not $taskProof.input_unchanged -or -not $taskProof.execution_source_bound) { throw ('Live executor evidence is incomplete: ' + $taskProofName) }
                $taskAdditionalProofs[$taskProofName] = $true
            }
        }
        foreach ($taskProofName in @('native_place_studio', 'live_ahl_studio')) {
            if ($taskExecutorReport.PSObject.Properties.Name -contains $taskProofName) {
                $taskProof = $taskExecutorReport.$taskProofName
                if (-not $taskProof.passed -or -not $taskProof.editContext -or $taskProof.archives -lt 1 -or $taskProof.instances -lt 1) { throw ('Studio runtime-archive evidence is incomplete: ' + $taskProofName) }
                $taskAdditionalProofs[$taskProofName] = $true
            }
        }
        if ($taskExecutorReport.PSObject.Properties.Name -contains 'studio_candidate_binding') {
            $taskStudioBinding = $taskExecutorReport.studio_candidate_binding
            if (-not $taskStudioBinding.passed -or $taskStudioBinding.validator_sha256 -ne (Release-Hash (Join-Path $SourceRoot 'tests\studio_windows.py'))) { throw 'Studio validator binding is incomplete or stale.' }
            foreach ($taskBoundCheck in $taskStudioBinding.checks) {
                if (-not $taskBoundCheck.passed -or -not $taskBoundCheck.edit_context -or $taskBoundCheck.tui_sha256 -ne $taskExecutorReport.tui_sha256 -or $taskBoundCheck.exporter_sha256 -ne $taskExecutorReport.exporter_sha256) { throw 'Studio evidence belongs to another binary/exporter or failed.' }
            }
            foreach ($taskProofName in @('manifest_properties_studio', 'controlled_fixture_studio')) {
                $taskProof = $taskExecutorReport.$taskProofName
                if (-not $taskProof.passed -or -not $taskProof.editContext -or -not $taskProof.candidate_binary_bound -or $taskProof.instances -lt 1) { throw ('Missing controlled Studio proof: ' + $taskProofName) }
                if ($taskProofName -eq 'manifest_properties_studio' -and -not $taskProof.properties_verified) { throw 'Original manifest execution properties were not independently checked.' }
                $taskAdditionalProofs[$taskProofName] = $true
            }
        }
        $taskGate.phases += @{ name = 'real-executor-evidence'; artifactFidelityPassed = $true; runtimeSourceBinding = [bool]$taskRuntimeBound; reportSha256 = Release-Hash $ExecutorReport }
        $taskGate.executorScopes = $taskAdditionalProofs
        $taskGate.limits[0] = 'Real executor evidence is bound to this exporter and binary. Scope and remaining executor limits are recorded in EXECUTOR.json.'
        if (-not $taskRuntimeBound) { $taskGate.limits += 'Captured live artifacts do not include a hash of executed exporter source; a fresh live run is required to bind final exporter runtime to its exact source hash.' }
    } else { $taskGate.phases += @{ name = 'real-executor-evidence'; skipped = $true; reason = 'Supply -ExecutorReport from authorized live testing against this exact exporter.' } }
    if (($taskSourceSnapshot | ConvertTo-Json -Compress) -ne ((Source-Snapshot) | ConvertTo-Json -Compress)) { throw 'Build/runtime/test source changed while the gate was running. Rerun on stable inputs.' }
    $taskGate.passed = $true; $taskGate.finishedUtc = [DateTime]::UtcNow.ToString('o')
    $taskGate | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath (Join-Path $taskReports 'RELEASE-GATE.json') -Encoding UTF8
    Run 'package' $taskPython @('scripts\package_release.py', '--source', $SourceRoot, '--bin-dir', $taskBin, '--report-dir', $taskReports,
                             '--package-dir', (Join-Path $taskRun ('potassium-rojo-' + $taskVersion)), '--zip', (Join-Path $taskRun ('potassium-rojo-' + $taskVersion + '.zip')))
    Write-Host ('Release passed. Artifacts: ' + $taskRun)
} catch {
    $taskGate.passed = $false; $taskGate.error = $_.Exception.Message; $taskGate.finishedUtc = [DateTime]::UtcNow.ToString('o')
    $taskGate | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath (Join-Path $taskReports 'RELEASE-GATE.json') -Encoding UTF8
    throw
} finally { Pop-Location }
