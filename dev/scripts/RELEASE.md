Build and release from a clean, trusted source checkout on Windows.

```powershell
./scripts/Release.ps1 -Cargo C:/path/to/cargo.exe -Python C:/path/to/python.exe `
  -Luau C:/path/to/luau.exe -Rojo C:/path/to/rojo.exe -Stylua C:/path/to/stylua.exe `
  -RealInput 'D:/Exports/test-place.rbxlx' -WindowsTerminal -Studio C:/path/to/RobloxStudioBeta.exe
```

Cargo runs offline with the locked dependency graph by default. The gate records
SHA-256 of build/runtime/test inputs and rejects changes during the run, binding
the packaged sources to the checked source snapshot. Populate its cache
first or add `-Online` explicitly. Use an actual Rojo binary, rather than a tool
manager shim, when the shim changes its working directory. Python 3.11 or newer
is required. `-CargoHome`, `-TargetDirectory`, `-OutputDirectory`, `-Terminal` and `-Studio`
make machine-specific paths explicit. Output directories must be new: the script
never deletes an earlier build or test result.

The gate checks Rust/Luau formatting, vendored runtime provenance/patch/license,
all-target clippy warnings, Rust tests,
release binary versions, twenty-five exporter capability/fallback scenarios,
direct-import fidelity/rejection/atomic-output checks, legacy integration, native
input/export checks, broad-tree scaling, shared-source memory, large conversion,
and at least 30,000 mouse/wheel events over at least 60 seconds with real viewport
resize/focus checks by default. `-SoakBatches` and `-SoakSeconds`
extend the input session. `-RealInput` adds an independent XML inventory, exact
name/class/parent and source SHA-256 comparison, actual Rojo roundtrip and input
integrity check. It does not bundle user place files or scripts in the archive.

`-WindowsTerminal` starts a separate QA window. Its backing-console/ConPTY cells
are read, rather than trusting logs. This check does not establish pixel-level
GPU correctness. `-Studio` opens a separate rebuilt place in Studio edit context
and verifies ancestry, classes and script content without playing scripts. Studio
helper source/log files and rebuilt user data stay outside the release package.
Executor APIs remain mocked in automated tests; a real Potassium
export needs explicit live-environment validation. Supply `-ExecutorReport` with
a separate authorized artifact-fidelity report: its version, exporter SHA256,
hierarchy/source hashes, real Rojo roundtrip and unchanged-input proofs must
match. Live execution hashes are reported separately; artifacts lacking an
execution hash do not certify the exact final exporter runtime. Skipped real
input/Terminal gates are recorded. A passing developer gate alone is not a claim
of complete production certification.

The 0.4.5 executor report includes binary-bound Studio checks for full AHL/native
imports. The gate rejects failed or incomplete runtime-archive evidence. These
checks verify Folder archive provenance and exact script/remote content in edit
context; they do not recreate engine services or play imported scripts.

The rbx_binary 3.0.0 runtime is pinned locally in vendor/rbx_binary. Its
checksum-verified upstream sources have reviewed changes in src/chunk.rs,
src/core.rs and src/deserializer/state.rs: decoded-length mismatch becomes
InvalidData, internal strings use exact incremental reads without preallocating
false length claims, and Content tables check counts/bytes and missing entries
before allocation or use. PRNT counts/referents and the complete parent graph
are checked before publishing the DOM, rejecting unknown/duplicate/cyclic or
missing links while preserving valid sibling order. INST/META/interleaved counts
and aggregate DOM allocation remain open. The codecs
remain unchanged and do not
decode twice. tests/vendor_source_audit.py verifies the original runtime hashes,
exact patch, runtime-only manifest and license; Source-Snapshot hashes every
vendored file. Use `cargo fmt --package rbxl-script-extractor` for project code,
preserving upstream formatting. Any vendor change needs an updated reviewed
delta/provenance and regression evidence; reassess the patch on dependency updates.

Each release includes Cargo.lock, sources (including vendor), tests, scripts, dependency license
texts, gate logs, versioned executables and SHA256SUMS.txt. The allowlist excludes
backups, previous executables/archives, local configuration, caches, QA-client
files and user workspace exports. Archive paths have a conservative Windows
extraction budget. ZIP member order, timestamps and metadata are deterministic;
the packager writes a second archive and compares bytes. This is deterministic
packaging of identical inputs, not a claim that compiler output is reproducible
across machines or toolchains. Keep the ZIP checksum beside the archive.

Install an extracted package without deleting existing projects:

```powershell
./scripts/Install-Release.ps1 -Package 'D:/Downloads/potassium-rojo-0.4.5' `
  -InstallRoot 'D:/Scripting/Potassium Rojo TUI' -RegisterAhl
```

`-VerifyOnly` checks every checksum and both executable versions without changes.
Package paths and install paths reject reparse points. Releases are first copied
to a unique owned staging directory, verified, then moved to `releases/<version>`.
An incomplete copy remains in staging for diagnosis and does not block a retry.
The root launcher follows current-release.json; root app
executables are refreshed for existing shortcuts/file associations. Exact old app
aliases are moved into upgrade-backups, with hashes and a rollback record. User
projects and unrelated binaries are not removed. Running old processes are never
killed: if Windows locks a file, the upgrade restores changed app files and asks
the user to close that window before retrying. File association is opt-in, per
user and preserves an existing unrelated default; it does not alter UserChoice.

Rollback to the previous installed version, or restore the initial backup:

```powershell
./scripts/Rollback-Release.ps1 -InstallRoot 'D:/Scripting/Potassium Rojo TUI'
./scripts/Rollback-Release.ps1 -InstallRoot 'D:/Scripting/Potassium Rojo TUI' -Version 0.4.0
```

With a previous version, rollback runs the same verified installation path. For
the first managed upgrade, rollback verifies the saved backup and restores its
explicit app files. Supply `-Backup <upgrade-backups/subdirectory>` to choose a
particular initial backup. New releases and upgrade backups remain on disk for
inspection. The scripts perform no recursive deletion of user directories.

The 0.4.5 final gate includes PRNT regressions, actual Nightbound Studio data,
Windows Terminal and all four binary-bound exporter/manifest Studio scopes.
Earlier candidate reports with Studio skipped remain baselines; they are not
the final release gate. No imported Source is executed by validation.
