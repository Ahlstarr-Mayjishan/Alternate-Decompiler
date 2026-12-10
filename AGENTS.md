# Potassium Rojo TUI — Engineering Guardrails

## Repository & Workspace Hygiene

- Keep all user-facing `.luau` scripts inside `Roblox scripts/` (never leave loose `.luau` files at repository root).
- Keep `dev/Potassium Decompiler.luau`, `Roblox scripts/Potassium Decompiler.luau`, and `C:\Users\Zlota\AppData\Local\Potassium\workspace\Potassium Decompiler.luau` in sync after Luau changes.
- Never modify read-only external benchmark datasets (such as `blackout revival/RobloxStudio_REF/...`).
- Before finishing any task or commit, clean temporary exports (`__live_*` in Potassium workspace), `%TEMP%` test outputs, `dev/.build/`, `dev/target/`, and `__pycache__/`.

## Live Potassium Exporter (`dev/Potassium Decompiler.luau`)

- Headless dispatch uses `getgenv().__AHL_EXPORT_OPTIONS` (never `POTASSIUM_EXPORTER_OPTIONS`).
- **Heartbeat safety (prevent Error 267 kicks)**: Yield (`task.wait()`) periodically inside `getgc()`, `GetDescendants()`, `getconnections()`, and after large scripts (>32 KB), with hard `os.clock()` time budgets (1.5s–2.0s). Never block the main export dispatch with synchronous network calls such as `MarketplaceService:GetProductInfo` (run inside `task.spawn`).
- **JSON & UTF-8 hardening**: Sanitize all dynamic strings and numbers (`safeJsonString`, `safeJsonNumber`, `validUtf8`) before `HttpService:JSONEncode` to prevent `Can't convert to JSON` on invalid UTF-8 or `NaN`/`±inf`.
- **Luau scoping & formatting**: Forward-declare mutually recursive local functions (e.g., `local walkFn` before `local function walkTable`) and pass `stylua --check` before syncing or releasing.

## Analyzer, Polisher & Query Engine (`dev/`)

- **Multi-MB script scaling**: Real games (e.g. TSB) contain 9+ MB Luau scripts. Keep Rust `decompile_polish` and Python `resolver.py` passes `O(N)` or `O(N log N)` (use `LineIndex`, pre-indexed call maps, `bisect_right`), and always guard Rust UTF-8 string slicing with `floor_char_boundary`.
- **Summary budgets & determinism**: Every `_ref/*.md` summary page must remain strictly `<= PAGE_BYTES` (10,000 UTF-8 bytes) via `bounded_preview`. Sort all emitted sets/lists deterministically and never embed timestamps in `graph.json` or `_ref/query.sqlite`.
- **Network architecture heuristics**: In `arch_detect.py`, never match framework names (`Blink`, `Zap`, `ByteNet`, `Red`, `Comm`, `Knit`, `BridgeNet`) by filename/path alone — always require corroborating buffer/networking code evidence and maintain negative tests against gameplay name collisions.
- **Live-flow & upvalue fusion**: Always accept both string paths and dict records when fusing runtime `verifiedLiveFlows`, exclude `observed-upvalue` and `observed-live-flow` from static bindable counts, and normalize `Players/<Account>/...` clones back to canonical `Starter*` scripts.

## Build, CLI & Release Pipeline

- Run `Release.ps1` with `-SourceRoot "d:\Roblox Site\Scripting\Potassium Rojo TUI\dev"` and **never edit source or test files while `Release.ps1` is running** (it verifies input hash stability).
- CLI `--convert` takes **positional** arguments: `potassium-rojo-tui.exe --convert <input> <empty-output-dir> [--polish] [--annotate-types]` (do not pass `--output`).
- After a passing `Release.ps1`, sync `potassium-rojo-tui.exe`, `SHA256SUMS.txt`, and `current-release.json` to the repo root and delete `dev/.build/` and `dev/target/`.
