# Potassium Rojo TUI — Live Development Tree (0.5.0)

- **Portable root:** parent folder (`..\`) — launchers, current `.exe`, and `Potassium Decompiler.luau`.
- **Source of truth:** this `dev/` tree (`Cargo.toml`, `src/`, `scripts/`, `tests/`, `vendor/`).
- **Evidence archive:** `..\old version\workspace-20261027-210935` (read-only archive).

Version line: **`0.5.0`** (unified AHL hybrid/bytecode exporter + Tovek `decompile-folder` + verified SHA-256 auto-updater + multi-decompiler fallback chain + modular English TUI + `_ref/` remote/require linker).

```powershell
cd "D:\Roblox Site\Scripting\Potassium Rojo TUI\dev"
cargo fmt --package rbxl-script-extractor --check
cargo clippy --all-targets --locked --offline -- -D warnings
cargo test --all-targets --locked --offline
cargo build --release --bins --locked --offline
Copy-Item .\target\release\potassium-rojo-tui.exe ..\ -Force
Copy-Item .\target\release\manifest_to_rojo.exe ..\ -Force
```

Offline Tovek + fallback chain + auto-update: see `NATIVE-EXPORTER.md` and `START-HERE.txt`.
