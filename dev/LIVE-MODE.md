# Live mode

Decompile while the game runs instead of one big dump.

```
executor (Potassium)                      TUI side
Potassium Live.luau  --file batches-->  potassium_live.py  --> out/gen-000001, gen-000002, ... + live-status.json
                     --ws "flush"--->   (wake-up only)          (_ref, query.sqlite, CHANGES.md diff vs previous gen)
```

1. In the game, run `Roblox scripts/Potassium Live.luau` (options: `getgenv().__AHL_LIVE_OPTIONS = {Root="AHL Live/mygame", WebSocketUrl="ws://127.0.0.1:47831"}`).
   It writes a native-export folder under Potassium's `workspace/` (append-only `manifest.partial.jsonl`, `remotes.partial.jsonl`, `sources/<hash>.luau`).
   Stop with `getgenv().__AHL_LIVE.Stop()`.
2. On the PC:
   ```powershell
   python dev\scripts\potassium_live.py "<workspace>\AHL Live\mygame" --out D:\live-out --exe .\potassium-rojo-tui.exe --ws-port 47831
   ```
   Each time new data stops arriving for `--quiet` s (or every `--max-wait` s while it streams) it builds `gen-N`
   with `--convert-native` then `--reindex --previous gen-(N-1)`. Point MCP/queries at the workspace named in `live-status.json`.

Behaviour and limits:
- Discovery: `getscripts` + `getloadedmodules` poll (default 2 s), `DescendantAdded` for scripts/remotes, `getscripthash` change detection (re-decompiles a script whose hash changed; receiver keeps the highest `rev` per `liveId`).
- Roblox `CorePackages`/`CoreGui` (~40k engine scripts) are skipped unless `IncludeCore=true`.
- Heartbeat safety: decompile work runs in a worker with a 1.5 s slice budget, yields after each slice and after scripts > 32 KB; signal handlers only enqueue.
- Incremental scope: the executor only decompiles scripts it has not seen (hash dedup), but each generation re-runs convert/index over the accumulated set, so build time grows with game size (about a minute at ~750 scripts). Generations are immutable, the last 3 are kept; output is deterministic (no timestamps).
- The WebSocket server binds to 127.0.0.1 only and carries no data, only wake-ups. If the socket is unavailable the file channel alone still works.
- Tests: `python -I dev\tests\live_receiver.py`.
