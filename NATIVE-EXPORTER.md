# Potassium Rojo TUI — Offline Decompiler & Native Export Guide (0.5.0)

Owner: Ahlstarr Mayijshan.
Primary unified exporter: `Roblox scripts/Potassium Decompiler.luau`.
Legacy compatibility exporter: `Roblox scripts/Potassium Native Exporter.luau`.
Optional passive Remote Spy logger: `Roblox scripts/Potassium Remote Spy.luau`.

## Unified Export Flow (Recommended)

Run `Roblox scripts/Potassium Decompiler.luau` in Potassium:

1. Choose `.ahl` (or Roblox `.rbxl`/`.rbxlx`) and decompile mode:
   - `Auto` (default): tries native `decompile()`, dumps `bytecode/<hash>.bin` on failure, and automatically degrades to fast bytecode-only dumping after 12 consecutive native failures with valid bytecode.
   - `Bytecode-Only`: skips in-game `decompile()` and dumps hierarchy + remotes + bytecode in seconds for offline Tovek.
   - `Native`: attempts native `decompile()` on every script while still dumping bytecode on failure.
2. Drop the resulting `export.ahl` (or export folder) onto `potassium-rojo-tui.exe`, or run:
   ```powershell
   .\potassium-rojo-tui.exe --convert "D:\Exports\potassium_export_12345_abcd" "D:\Exports\game-rojo"
   ```

## Offline Tovek Pipeline & Multi-Decompiler Fallback

- **Input immutability**: input folders and files are never modified.
- **Pass 1 (strict)**: runs `luau-lifter.exe decompile-folder --threads 0 --cache-dir <external-cache>` in parallel across all CPU cores with executable-keyed caching.
- **Pass 2 (dispatcher retry)**: retries strict-mode refusals with `--allow-certified-dispatcher`.
- **Pass 3 (`fallbackDecompilers`)**: optionally runs additional user-configured CLI decompilers (such as LunaUX or PumbaaDev) on remaining failed bytecodes.
- **Verified auto-update**: checks `Kiet1308/Tovek` GitHub releases every 24h (or on demand via `U` in TUI / `--update-tovek`), verifies `SHA256SUMS.txt`, and installs into a versioned folder with rollback.

## Configuration (`potassium-rojo-tui.json`)

Copy `potassium-rojo-tui.example.json` to `potassium-rojo-tui.json` beside the app or workspace (never commit machine-local paths):

```json
{
  "tovekPath": "",
  "tovekArgs": ["-e"],
  "tovekAutoUpdate": true,
  "tovekStyle": "default",
  "tovekAssumeStandardLibraries": false,
  "tovekCacheDir": "",
  "fallbackDecompilers": []
}
```

Resolution order for Tovek: `POTASSIUM_TOVEK` env -> `potassium-rojo-tui.json` -> managed auto-updated `%LOCALAPPDATA%\PotassiumRojoTUI\tools\tovek\current\luau-lifter.exe` -> `PATH`.
