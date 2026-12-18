# Potassium Rojo TUI — Offline Decompiler & Native Export Guide (0.5.0)

Owner: Ahlstarr Mayijshan.
Primary unified exporter: `Potassium Decompiler.luau`.
Legacy compatibility exporter: `scripts/Potassium Native Exporter.luau`.
It writes one folder per place (`potassium_native_decompile_<PlaceId>`). Rerunning it on the same place keeps the earlier runs: sources with a known hash are reused (`cached`), and scripts or remotes not seen this run stay in the manifest with `carriedOver: true` (`KeepPreviousRuns = false` starts fresh).

## Unified Export Flow (Recommended)

Run `Potassium Decompiler.luau` in Potassium:

1. Choose `.ahl` (or Roblox `.rbxl`/`.rbxlx`) and decompile mode:
   - `Auto` (default): tries native `decompile()`, dumps `bytecode/<hash>.bin` on failure, and automatically degrades to fast bytecode-only dumping after 12 consecutive native failures with valid bytecode.
   - `Bytecode-Only`: skips in-game `decompile()` and dumps hierarchy + remotes + bytecode in seconds for offline Tovek.
   - `Native`: attempts native `decompile()` on every script while still dumping bytecode on failure.
   Each run writes a new `.ahl` (a snapshot of that run). Sources still carry over between runs (`ReuseSources`, default on): a script whose bytecode hash was decompiled before for this place, by this exporter (`potassium_export_<PlaceId>_sources/`, privacy-scrubbed), the Native Exporter or Live, is not decompiled again (`stats.reusedSources`). `ReuseSources=false` decompiles everything.
2. Drop the resulting `export.ahl` (or export folder) onto `potassium-rojo-tui.exe`, or run:
   ```powershell
   .\potassium-rojo-tui.exe --convert "D:\Exports\potassium_export_12345_abcd" "D:\Exports\game-rojo"
   ```

## Offline Tovek Pipeline, Container Unpacking & 4-Pass Fallback

- **Input immutability**: input folders and files are never modified.
- **Automatic `RSB1` & `Zstd` unpacking**: transparently unpacks XXH32-scrambled `RSB1`, plain `RSB1`, and bare `Zstd` bytecode blobs before decompilation.
- **Auto decode-key detection & retry**: scores Roblox client key (`203`) vs standard Luau (`1`) directly from parsed instructions and automatically retries with the opposite key if Pass 1 hits opcode/decode errors.
- **Pass 1 (strict)**: runs `luau-lifter.exe decompile-folder --threads 0 --cache-dir <external-cache>` in parallel across all CPU cores with executable-keyed caching.
- **Pass 2 / 2b (dispatcher retry)**: retries strict-mode structuring refusals with `--allow-certified-dispatcher`, then `--no-synth-helpers --allow-certified-dispatcher`.
- **Pass 3 (`fallbackDecompilers`)**: optionally runs additional user-configured CLI decompilers (such as LunaUX or PumbaaDev) on remaining failed bytecodes.
- **Pass 4 (`tovekDisasmFallback`, on by default)**: pure-Rust Luau v3–v14 bytecode intelligence & disassembler emitting valid `--!nocheck` Luau comments (services, remote hints, global imports, asset URLs, table schemas, string constants, prototypes, and decoded opcodes) whenever all external decompilers refuse a bytecode.
- **Verified auto-update (opt-in)**: off by default. Update on demand via `U` in TUI / `--update-tovek`, or set `"tovekAutoUpdate": true` (or `POTASSIUM_TOVEK_AUTO_UPDATE=1`) to check `Kiet1308/Tovek` GitHub releases every 24h. It verifies `SHA256SUMS.txt` from the same release, which proves integrity but not origin, and installs into a versioned folder with rollback.

## Configuration (`potassium-rojo-tui.json`)

Copy `potassium-rojo-tui.example.json` to `potassium-rojo-tui.json` beside the app or workspace (never commit machine-local paths):

```json
{
  "tovekPath": "",
  "tovekArgs": ["-e"],
  "tovekAutoUpdate": false,
  "tovekStyle": "default",
  "tovekAssumeStandardLibraries": false,
  "tovekAssumeNoNan": false,
  "tovekSynthesizeArithmeticLoops": false,
  "tovekDontReuseVar": false,
  "tovekEmitUpvalueAnalysis": false,
  "tovekDisasmFallback": true,
  "tovekCacheDir": "",
  "fallbackDecompilers": []
}
```

Resolution order for Tovek: `POTASSIUM_TOVEK` env -> `potassium-rojo-tui.json` -> managed auto-updated `%LOCALAPPDATA%\PotassiumRojoTUI\tools\tovek\current\luau-lifter.exe` -> `PATH`.
