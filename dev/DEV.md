# Potassium Rojo — live development tree

- **Run / portable install:** parent folder (`..\`) — launchers and current `.exe`.
- **Build / source of truth:** this `dev/` tree (`Cargo.toml`, `src/`, `scripts/`, `tests/`).
- **Evidence archive:** `..\old version\workspace-20261027-210935` (do not edit as primary).

Version line: `0.4.6-native-tovek.1` (feature build on `0.4.5-background-ref.1`).

```powershell
cd "D:\Roblox Site\Scripting\Potassium Rojo TUI\dev"
cargo test
cargo build --release
Copy-Item .\target\release\potassium-rojo-tui.exe ..\ -Force
Copy-Item .\target\release\manifest_to_rojo.exe ..\ -Force
```

Native export + Tovek: see `NATIVE-EXPORTER.md` and root `START-HERE.txt`.
