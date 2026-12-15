# Potassium / AHL Export Tools 0.5.0

The release gate includes Rust, Luau, Python, Windows Terminal, mouse soak, live executor + Tovek, and Roblox Studio edit-context checks.
Consult `current-release.json` for the locally active release.

### What's New in 0.5.0

- **Unified Hybrid/Bytecode Exporter (`Potassium Decompiler.luau`)**: merges AHL schema 2 (exact Instance IDs, `Disabled`/`RunContext`, Studio archives, missing-source diagnostics) with optional `bytecode/<hash>.bin` dumping and 3 decompile modes (`Auto` with smart auto-degrade after 12 consecutive native failures, `Bytecode-Only` for instant ~2s dumps, and `Native`). Export folders now emit English `HOW-TO-CONVERT.md`.
- **Fast Offline Tovek Pipeline & External Cache (`src/tovek.rs`)**: runs `luau-lifter.exe decompile-folder` in parallel across all CPU cores with an external executable-keyed cache (`%LOCALAPPDATA%\PotassiumRojoTUI\tovek-cache`), Pass 2 `--allow-certified-dispatcher` retry for strict refusals, and Pass 3 `fallbackDecompilers` chain (e.g. LunaUX, PumbaaDev). Input folders are never modified.
- **Verified Tovek Auto-Update (opt-in)**: off by default. Update on demand with `--update-tovek` / `U` in TUI, or enable the 24h check with `"tovekAutoUpdate": true` or `POTASSIUM_TOVEK_AUTO_UPDATE=1`. It verifies `SHA256SUMS.txt` from the same release (integrity, not origin) and promotes atomically with rollback. `--no-tovek-update` forces it off; toggle Tovek with `T` or `--no-tovek`.
- **Modular English TUI & Background Remote/Require Linking (`_ref/`)**: `potassium_rojo_tui.rs` is split into focused modules under `src/bin/tui/`, standardized to 100% English, and automatically builds `_ref/INDEX.md` and `_ref/REMOTES.md` with two-way `require()` and RemoteEvent/RemoteFunction links plus offline decompiler recovery telemetry.

### Background Reference Linking (`_ref/`)

After schema-2 conversion, the TUI automatically runs the embedded `potassium_ref.py` analyzer in a supervised background task to produce readable copies, `require()` and remote graphs, reverse links, unresolved diagnostics, and snapshot/watchlist diffs. Press `I` for paths and link rates, `L` for logs, `Esc` to cancel safely. If analysis fails or is cancelled, the converted workspace is preserved. Python 3.11+ is discovered automatically and run hidden. See [REFERENCE-TOOL.md](scripts/REFERENCE-TOOL.md).

### Drive Navigation & Automatic Output

Each browser column has a `[D]` drive button; `1` opens source drives, `2` opens destination drives, `D` opens drives for the focused column. The browser lists ordinary files and traverses `.lnk` folder shortcuts (`↗`). Unsupported files remain visible (dimmed) for browsing and never execute or replace the chosen input. When no output folder is saved, pressing `C` and confirming creates `<input>-rojo` beside the input (adding a numeric suffix on collision). Press `S` in the Destination pane to choose another parent folder.

The exporter offers a Roblox UI to choose `.ahl` or a native Roblox place (`.rbxl`/`.rbxlx`). TUI reads AHL
and Roblox XML/binary files directly; conversion does not require rojo.exe.
Rojo is needed only if you later want its sync/build functions.

## Use

1. Run `Potassium Decompiler.luau` in the executor. Choose a format.
2. AHL needs `writefile`. Default output is one uniquely named `.ahl` in
   the executor workspace. No makefolder/readfile/appendfile requirement.
3. Run `Enable AHL files.cmd` once to register this installation for AHL.
   It writes only current-user file association settings, requires no admin,
   preserves other registered applications/handlers and opens Windows Default apps.
   Choose **Potassium Rojo TUI** for `.ahl`, or choose **Always** in Open with.
   Registration makes the app available; Windows retains the user's default-app
   choice separately. [Microsoft default apps documentation](https://learn.microsoft.com/en-us/windows/apps/develop/windows-integration/default-apps-platform).
4. Double-click an AHL file, or drop a supported input onto the TUI executable.
5. In TUI select an empty output folder with S, then C and confirm.
   The resulting workspace contains editable Luau and a project manifest.

The source browser supports `.ahl`, `.rbxlx`, `.rbxmx`, `.rbxl`, `.rbxm` and
`manifest.json`. Source preview/validation runs in the background.
Wheel changes viewport; pointer movement changes hover; Enter/double-click opens.
Tab changes panes, arrows select, PageUp/PageDown/Home/End navigate, R refreshes.
Click an input file to choose it; hovering does not open or replace that input.
I opens scrollable details with complete input/output paths and current errors.
During conversion, Esc cancels safely; L opens the full export log.
The overview counts Script, LocalScript, ModuleScript and all three remote types.
Counts describe the selected input, not an unseen complete live game.
The selected file is named above the browsers. At smaller window widths, the
overview moves to the lower row so all six class counts remain visible.
Directory listing, input inspection and automatic settings saves run on fixed
background workers. Rapid navigation replaces pending reads with the newest
request; old results cannot replace the current selection. R forces a refresh.

## Executor capabilities

This is a capability check, not a UNC/sUNC score or certification.

- Required for AHL: `writefile`; ordinary Roblox hierarchy/JSON APIs.
- Discovery fallback: `game:GetDescendants()` when getscripts is absent/fails.
- Optional discovery: getscripts and getnilinstances include additional objects.
  Their unparented containers are also traversed, retaining scripts/remotes inside.
- AHL excludes actual CorePackages and Roblox-owned CoreGui branches RobloxGui,
  RobloxPromptGui and RobloxLoadingGui. Custom CoreGui branches and game folders
  merely named CorePackages remain included. Filtering uses instance ancestry.
- Optional Source access: gethiddenproperty; executor decompile when Source
  cannot be read or is empty. Replicated Source may be readable but stripped.
  Empty property reads never count as successful source recovery.
  decompile is not an API mandated by UNC/sUNC. Optional getscriptbytecode skips
  expensive native decode for demonstrably empty bytecode; unavailable/throwing
  bytecode APIs still fall back to the native decompiler.
- Optional getscripthash avoids repeated native decompilation of identical hashes.
  Source strings are stored once in AHL regardless of hash availability.
- AHL can retain hierarchy/errors without Source. Inaccessible scripts are
  explicitly marked failed and convert into labelled empty placeholders.
  Per-script status and complete error reasons remain in studio-import-manifest.json.
  Bytecode alone is not advertised as recovered Luau source.
- RBXLX requires writefile, readfile, and an existing supported saveinstance API. These checks are API detection, not proof of its implementation.
  The button is disabled/dimmed when a required function is missing.
- saveinstance is executor-specific, not a UNC/sUNC function. Its standard options
  contract for installed XML adapters is `{FilePath=<stem>, Mode="full", Decompile=true, Binary=false}`.
  Native Potassium uses `saveinstance(root, {FileName=<stem>.rbxlx, Decompile=true, ...})`;
  the exporter detects that native function and checks the completed XML output.
  Additional optional options preserve players/nil instances where supported.
  An adapter can be supplied through `__AHL_EXPORT_OPTIONS.SaveInstance`.
- The Roblox place picker accepts native XML or binary. Potassium first saves
  to a unique temporary native filename; the exporter checks its content and
  publishes `<stem>.rbxlx` for XML or `<stem>.rbxl` for binary. Optional delfile
  removes only that temporary file after successful publication. Missing delfile
  or an interrupted save may leave the uniquely named `_saving_` file for review.
  XML-only `OutputFormat="rbxlx"` remains supported for automation. Native save
  may instead return the complete XML/binary string. The exporter
  checks XML/binary envelope/read-back (up to 30 seconds after the native call returns).
  On failure it saves AHL and displays the reason. The native call itself can
  block/yield according to the executor; this script cannot impose a hard
  timeout/cancellation on an opaque native implementation.
- No HTTP loaders or third-party decompiler are bundled. Existing executor APIs
  are used. There is no stop-after-eight-failures option or branch in our loop.

If GUI parenting is unavailable, a console fallback writes AHL. Missing writefile
is shown in GUI/console. Optional APIs failing do not disable visible inventory.

## Overrides

```lua
getgenv().__AHL_EXPORT_OPTIONS = {
    OutputFormat = "ahl", -- omit to show picker; native auto "roblox", XML-only "rbxlx", or migration "legacy"
    Headless = true,
    -- OutputRoot = "my_export", -- optional stem; caller manages existing names
    -- Root = game:GetService("ReplicatedStorage"), -- optional subtree; default game
}
```

Defaults use a unique GUID suffix. A configured fixed OutputRoot overwrites that
export name when writefile does so. Keep it unique for saveinstance verification.
Legacy migration mode requires makefolder and writes a v2 manifest + source files.

## Direct commands

```text
potassium-rojo-tui.exe --input "D:\Exports\game.ahl"
potassium-rojo-tui.exe --workspace "D:\Exports"
potassium-rojo-tui.exe --inspect "D:\Exports\place.rbxlx"
potassium-rojo-tui.exe --convert "D:\Exports\place.rbxlx" "D:\Exports\new-workspace"
```

The app also accepts a single positional input path for drag-and-drop/Open with.
If Potassium workspace is absent, ordinary launch browses the current directory.
The CLI converter continues to accept legacy manifests and the new file formats.

## Scope and safeguards

AHL exports scripts, remotes and their ancestors. Native RBXLX content depends
on saveinstance; TUI extracts a script/remote workspace, preserving exact names,
original class identities and ancestry, plus Script RunContext and Script/LocalScript Disabled.
Other scene objects/properties are not converted. Original input is never modified.
Manifest v2 now validates and preserves those script execution properties with
the same rules as AHL. Invalid values are rejected in preview and conversion;
a disabled exported script does not silently become enabled in the workspace.
Studio discards runtime-only RobloxReplicatedStorage, Player and PlayerGui
containers. The converter now represents these three classes as editable Folder
archives, retaining their names, relative hierarchy, scripts and remotes.
Each archive has PotassiumOriginalClass and PotassiumStudioArchive attributes.
studio-import-manifest.json retains original className and adds studioClassName
and studioCompatibility for those adaptations. Ordinary folders with the same
names remain ordinary folders. This preserves editable data; it does not recreate
engine privileges, live players or runtime service behavior.
Roblox format is detected from content, so native XML with a .rbxl extension also
opens correctly. XML document structure and relevant fields are validated.
Empty-class opaque scene subtrees are discarded only when they contain no retained
script/remote; missing classes on retained ancestors are rejected. Unsupported scene
property types and scene numeric values are intentionally not decoded; they
are outside this script/remote conversion scope. There is no tag-stripping retry.
Existing output data is never overwritten. New hierarchy workspaces are staged
and published only on success. Detected failures clean their staging directory.
Abrupt process termination may leave a `.potassium-stage-*` directory for review.
Legacy v1 output also stages before publication; its historical name/path mapping
limitations remain. Conversion cancellation removes owned staging data. Windows
converter processes and their descendants are supervised in a kill-on-close job.
Limits: input 512 MiB per AHL/Roblox/manifest file and per external source file,
checked before decoding and enforced during reads; 200000 exported nodes, ancestry 128 levels,
ordinary-Windows path budget. Too-deep output paths fail with a shorter-path hint.
Binary headers are checked before forwarding them to the decoder. Short compressed
blocks and truncated chunk bodies report errors instead of stopping the preview
worker. Binary limits: 1000000 scene instances, 200000 classes, 512 MiB total
declared decoded chunk bytes. Complete compressed blocks with a mismatched
decoded length also return an error. Internal strings require their exact byte
length and use incremental reads, so incomplete strings cannot silently become
successful exports or reserve memory from a false length. These reviewed changes
in vendor/rbx_binary keep the upstream codec path and dependencies unchanged.
Content URI/object/external tables also validate the required bytes before
allocation; missing entries return errors instead of panicking or accepting
truncated external data. Valid None/URI/Object content remains intact.
The exact upstream archive/hash, three-file runtime delta and MIT license are
included; the gate audits this snapshot and hashes all vendored inputs.
Valid LZ4, ZSTD and uncompressed files are exercised for exact source content.
Manifest v2 external sources also have a 512 MiB total byte budget, checked across
canonical paths before loading any source and enforced again as files are read.
Relative aliases of one canonical path share bytes; original sourceFile spellings
remain in the output manifest. Different files (including hard links or paths
that canonicalization keeps distinct) are charged separately. These byte budgets
do not bound every DOM allocation or the application's entire working set.
The legacy converter parses JSON from a buffered reader
instead of retaining a second copy of the complete manifest file.
The file association only opens an input; it never automatically converts/runs code.

Binary PRNT entries are checked against decoded instances and remaining chunk
bytes before allocating arrays. Unknown child/parent references, duplicate
placements, cycles and missing parent links reject before DOM publication.
A single linear traversal checks the complete graph. Valid root/sibling order,
duplicate names, Unicode and exact script Source bytes remain preserved.
These checks do not bound every INST/META/interleaved or aggregate DOM allocation.

## Validation

Release 0.4.5: 86 Rust, 25 exporter, 39 direct-import and 13 legacy checks pass,
with real Terminal/mouse/load and Nightbound fidelity. Ten small malformed PRNT
inputs caused 80 panic exits, 80 accepted reads and 40 outputs across 160 actions
in 0.4.4; the same actions now reject without panic or output. Twelve PRNT negative
cases and valid graphs are permanent regressions. Captures are rechecked with
this binary; no new live snapshot or current anti-AFK status is asserted.
Native/AHL Studio checks each preserve 990 target instances; manifest properties
preserve both scripts and the controlled fixture preserves 17 target instances.
Each scope is bound to this binary, exporter and validator. Earlier Studio
startup/exit failures are retained; later strict checks pass without changing
the validator. Nightbound Studio validation is in the final release gate.

See validation/RELEASE-GATE.json and the other reports in a release package.
The workspace also retains earlier baseline reports for comparison.
Real Rojo 7.7.0 verifies output; Luau mock API/UI objects exercise capability cases.
Those mocks cannot establish actual executor API compliance or GUI appearance.
The 0.4.5 executor report binds the unchanged tested exporter and current TUI hashes to actual
Potassium fixture, nil-root, native decompile, full-session AHL and native RBXLX.
The captured session excluded 30266 system scripts, exported 956 game scripts/34 remotes
in 18.187 seconds, and retained 1268 nodes. Source was recovered for 884 scripts;
72 unavailable sources retain explicit failure status. Native XML saved in 3.766
seconds. Each input is independently compared through conversion and Rojo.
Native XML content/omitted branches depend on the executor save API; use AHL for
our controlled game-script/CoreGui filtering. Server-only data is not accessible.
Real Studio edit-context checks of both full-session AHL and native-place output
now preserve all 990 script/remote instances: 956 scripts and 34 remotes. They also
verify archive provenance attributes and every output Source field. AHL has 884
recovered sources and 72 explicit missing-source placeholders; native XML has
841 input Source fields and 115 placeholders. Preserving native text does not
certify successful decompilation. The exporter captures were produced with the
same exporter SHA256 used in this release and rechecked with the 0.4.5 converter.
Fresh Studio checks bind those earlier native/AHL captures to this binary;
controlled manifest v2 data also preserves Disabled and RunContext in Studio.
These checks do not claim a new live-game snapshot was exported.
Native console probes cover hidden classic consoles and an isolated real Windows
Terminal/ConPTY window, including frontend resize. They inspect console cells,
not GPU pixels. The optional Studio gate runs a read-only verification script in
edit context; it does not Play or execute imported scripts.

## Repeatable release and recovery

Use scripts/Release.ps1 to format-check, lint, test, build and package a release.
It includes load and mouse soak gates. Supply -RealInput, -WindowsTerminal and
-Studio for the corresponding real-environment checks. Supply -ExecutorReport
to include independently verified live-export artifacts; the gate separately
records whether live execution was bound to the exact exporter SHA256.
See scripts/RELEASE.md
for tool paths, upgrade and rollback instructions.
Install with scripts/Install-Release.ps1. Versioned releases are retained;
Start Potassium Rojo TUI.cmd resolves current-release.json. Older executable
aliases are backed up during upgrade. Every packaged file and the ZIP have
SHA256 checksums; ZIP creation is verified deterministic for the same inputs.
This does not promise bit-identical compiler output across toolchains.

## Sources inspected

The supplied rbxlx-to-rojo.exe exactly matches the SHA256 of Dexz00's v1.0.2 release:
https://github.com/Dexz00/Rbxlx-to-Rojo-Remake/releases/tag/v1.0.2
Its source was inspected for behavior. Our import code is an independent
implementation using MIT quick-xml for streaming XML and official rbx-dom
readers for binary input; the supplied binary is
not bundled or invoked by TUI. See REFERENCE-ANALYSIS.md.


## Nightbound real-file validation

Input 148451238 bytes, 167428 scene instances. Retained workspace: 380 nodes;
Script 2, LocalScript 57, ModuleScript 110, RemoteEvent 117, RemoteFunction 22.
All 169 script sources (983804 UTF-8 bytes) match SHA256 against an independent
Python XML inventory. Names/classes/parents match, including a real Rojo build
roundtrip and Disabled/RunContext. Input SHA256 remains unchanged.

On this machine: streaming inspection 1.481 seconds median of three runs;
conversion 2.254 seconds, sampled peak working set 10.25 MiB. The previous full
DOM reader failed after 9.069 seconds at an empty scene integer (327.56 MiB).
The supplied reference binary also failed after 9.429 seconds (607.38 MiB),
despite returning exit code zero. These failure timings are not successful
conversion benchmarks. Results depend on input, hardware and filesystem cache.

Native console on this actual input: correct counts; responsive hover while
reading and converting; animated loading. See NIGHTBOUND-TEST.json and
NATIVE-NIGHTBOUND.json. File geometry/scene properties are not in the workspace.
Streaming reader API: https://docs.rs/quick-xml/0.42.0/quick_xml/reader/struct.Reader.html

Dependency attribution and complete packaged license texts are in
THIRD-PARTY-NOTICES.txt and licenses/. The reference executable/code and the
user's original place/source content are not included in the release archive.
