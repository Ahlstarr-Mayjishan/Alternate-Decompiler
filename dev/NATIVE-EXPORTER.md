# Potassium Native Exporter

Owner: Ahlstarr Mayijshan. Canonical script: `scripts/Potassium Native Exporter.luau` (also at portable root).

## What it does

Inside the Potassium executor:

1. Scans remotes under safe service roots (no whole-place `GetDescendants`).
2. Decompiles scripts with the **native C** `decompile` (guards against Better Decompiler overwriting `getgenv().decompile`).
3. Writes `sources/`, `errors/`, `manifest.partial.jsonl`, `remotes.json`, `summary.json`, `manifest.json`.
4. On failure (or always if configured), dumps `bytecode/<hash>.bin` for offline **Tovek**.

## Convert to Rojo / `_ref`

```powershell
# From portable root after building from dev/
.\potassium-rojo-tui.exe --convert "D:\Exports\potassium_native_decompile_123" "D:\Exports\game-rojo"
# or select manifest.partial.jsonl / the export folder in the TUI
```

The converter reads the jsonl (not only `scripts[]` in `manifest.json`), optionally runs Tovek on failed rows that have bytecode, then writes hierarchy-v2 + `_ref` when Python is available.

## Tovek config

In `potassium-rojo-tui.json` (workspace or beside the app):

```json
{
  "tovekPath": "C:\\Users\\Zlota\\OneDrive\\Documents\\ChatGPT\\Reverse Scripting\\.tools\\tovek-v2.7\\tovek.cmd",
  "tovekArgs": ["-e"]
}
```

Or set env `POTASSIUM_TOVEK` to the launcher path. Binary is **not** bundled in the portable ZIP.
