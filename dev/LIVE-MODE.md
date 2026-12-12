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
2. In the TUI: select the live export folder and press `V` (starts/stops the receiver; the status bar shows `Live: generation N - ...`). The receiver is embedded in the exe and writes to `<folder>-live-out`. Or run it by hand:
   ```powershell
   python dev\scripts\potassium_live.py "<workspace>\AHL Live\mygame" --out D:\live-out --exe .\potassium-rojo-tui.exe --ws-port 47831
   ```
   Each time new data stops arriving for `--quiet` s (or every `--max-wait` s while it streams) it builds `gen-N`
   with `--convert-native` (which already analyses it) and writes `live-diff.md` via `--diff gen-(N-1) gen-N`. Point `--mcp` at the live output folder itself (the one holding `live-status.json`): the server follows new `gen-N` generations without a restart, sends `notifications/resources/list_changed`, exposes `get_live_status` (generation + bounded live diff) and resource `live:///live-diff.md`. CLI `--query` still takes a concrete `gen-N` folder.

Behaviour and limits:
- Discovery: `getscripts` + `getloadedmodules` poll (default 2 s), `DescendantAdded` for scripts/remotes, `getscripthash` change detection (re-decompiles a script whose hash changed; receiver keeps the highest `rev` per `liveId`).
- Roblox `CorePackages`/`CoreGui` (~40k engine scripts) are skipped unless `IncludeCore=true`.
- Heartbeat safety: decompile work runs in a worker with a 1.5 s slice budget, yields after each slice and after scripts > 32 KB; signal handlers only enqueue.
- Incremental scope (measured on a 1650-script / 35 MB game: analyzer 40 s, of which Luau lex+parse about 17 s): whole-game passes (require/remote resolution, PageRank, flows) depend on every script, so reusing per-script results would not be sound, and a pickled parse cache loads in about 60% of parse time, which is not worth its size. The cost removed is the second full analysis per generation. Original note: the executor only decompiles scripts it has not seen (hash dedup), but each generation re-runs convert/index over the accumulated set, so build time grows with game size (about a minute at ~750 scripts). Generations are immutable, the last 3 are kept; output is deterministic (no timestamps).
- Resets: the agent writes a per-run `session` id and `placeId` into `manifest.json` and `live-status.json`, with `phase` `"initial"` until its first full scan is on disk, then `"steady"`. After a teleport, server hop or agent restart the receiver logs `agent reset: ...` and builds nothing until the new session reports `steady` (agents without `phase`: until `--quiet` s of no change, ignoring `--max-wait`, hard cap 120 s; a stuck `initial` builds after 600 s). A shrinking manifest also counts as a reset. The first generation after a reset is not diffed against the previous session: `live-diff.md` says so instead of listing hundreds of removed scripts. The receiver's `live-status.json` adds `session` (8 chars), `placeId`, `resets` (since receiver start) and `reason` (`reset` or `update`). A receiver started mid-scan also waits for `steady`.
- Place change: an agent whose `Root` differs from its `BaseRoot` (`<BaseRoot>-<PlaceId>`) writes `<BaseRoot>/follow.json` `{root, session, placeId}`; an agent running in `BaseRoot` points it at itself, so returning to the original place switches back. The receiver reads it from the folder given on its command line and switches only to an existing sibling folder named `<base>` or `<base>-*` (traversal, other parents and other names are ignored), counts it as a reset and writes the new folder as `agentRoot`, which the MCP probes re-read on every call.
- The WebSocket server binds to 127.0.0.1 only and carries no data, only wake-ups. If the socket is unavailable the file channel alone still works.
- Tests: `python -I dev\tests\live_receiver.py`, `python -I dev\tests\live_probe.py`.

## Live probes

The MCP server can query the running game through the same agent, so one MCP gives static knowledge and live facts. No tokens, no network: a file mailbox in `<Root>/probe/` of the agent folder. The receiver records the agent folder as `agentRoot` in `live-status.json`; `--mcp <live output folder>` follows it.

Start: run `Potassium Live.luau` (probes are on by default; `getgenv().__AHL_LIVE_OPTIONS = {Root="AHL Live/mygame", Probes=true, ProbeBudgetSeconds=1.5}`), start the receiver (TUI `V`, or `potassium_live.py ... --out <live-out>`), then point the MCP client at `<live-out>` (`potassium-rojo-tui.exe --mcp <live-out>` or `potassium_ref_query.py mcp <live-out>`). `get_live_status` shows `agent: {connected, placeId, seq, capabilities}`; connected means `probe/agent.json` was rewritten in the last 6 s. Probes need the executor's `listfiles` and `delfile`; otherwise `agent.json` reports `enabled=false` and every probe returns a clear error.

Protocol: `req-<id>.json {id, kind, args}` (written tmp + rename by the MCP, deleted by the agent after reading) and `res-<id>.json {id, ok, result|error, elapsedMs, truncated}` (written once by the agent, deleted by the MCP). The agent polls every 0.25 s on its own thread, runs each request in a separate task with a 1.5 s compute budget (yields every 10 ms), and rewrites `agent.json` every 2 s. Timeouts leave no files behind; stale files older than 2 minutes are swept.

| MCP tool | Agent probe | What it answers |
|---|---|---|
| `live_inspect {path, depth, module}` | `inspect` (+ `module`) | class, attributes, tags, key props (Value, Enabled, Visible, Humanoid stats, part position, script hash), children; `module=true` snapshots a loaded ModuleScript. Adds `static`: script role, remote sender/listener counts, hash "unchanged since export" / "changed since export" |
| `live_watch {remote or targets, seconds, outgoing}` | `watch` (+ `remotes` to resolve names) | calls seen in 1..15 s: count, argument shapes, 3 samples; compared with the static protocol (`staticProtocol`, `agreement`). `outgoing=true` also counts client `FireServer`/`InvokeServer` |
| `live_verify {query}` | `remotes` | `missingAtRuntime`, `newAtRuntime` (lazily created remotes), `unresolvedSitesNowResolvable` (static unresolved call sites whose string name now matches a runtime remote, with script:line). Remotes under ServerStorage/ServerScriptService are not checked (invisible to the client) |
| `live_refresh_script {path or name}` | `refresh` | decompiles one script now and diffs it against the exported source (`changed`, `hashExported`, `hashLive`, unified diff <= 120 lines) |

Persisted evidence: every `watch` (and `live_watch {remote: "*"}`, a 1..30 s sweep of all remote events) appends type-only `argShape` lines (no values) to `<Root>/evidence.partial.jsonl`. The receiver compacts them into `_stage/live-evidence.json` (kept across resets of the same place), and the next generation fuses them as `liveSpy.observedArgTypes` (C->S) and `liveSpy.observedListenerArgTypes` (S->C) with evidence `observed-live-shape`, which is excluded from resolution stats.

Outgoing option (`outgoing=true`, opt-in, default off): for the watched remotes (targets, or every non-engine remote for the `"*"` sweep, at most 400) the agent hooks `__namecall` once per watch via `hookmetamethod` + `newcclosure` and records only counts, arities and per-slot TYPE tags (`Instance:<ClassName>` for instances, never values) for `FireServer` (RemoteEvent, UnreliableRemoteEvent; there is no separate unreliable method) and `InvokeServer` (RemoteFunction). The hook passes the exact original arguments and return values through, never yields, skips `checkcaller()` calls, and is a flag check outside the watch window; it is restored at the end (`outgoingHook`: `restored`, or `flag-noop` if the executor cannot restore). Without `hookmetamethod`/`getnamecallmethod`/`newcclosure` the watch still runs and reports `outgoing: unsupported` (`outgoingSupported: false`). Records are appended as `C->S` `argShape` lines. Risk: games with anti-cheat that detects metamethod hooks may flag or kick; leave it off unless you need client send types.

Safety guarantees (agent): read-only and whitelisted (unknown `kind` is an error). Never `FireServer`/`InvokeServer`, property writes, or `require` of a module that is not in `getloadedmodules()`. Every probe has a hard `os.clock()` budget and yields with `task.wait()`; signal handlers only record data. `watch` disconnects everything at the end; the optional outgoing `__namecall` hook only counts calls on the watched remotes, always passes them through, is switched to pass-through first and then restored inside `pcall` (if the executor cannot restore it, later outgoing watches are refused until the game is rejoined). Strings are UTF-8/NaN sanitized and truncated (200 chars, tables depth <= 3 and <= 200 keys), functions are `<function>`, instances are paths. Player names never leave the agent: paths use `Players/<Account>` and `<LocalPlayer>` is accepted as input; the MCP masks `Players/<name>` again. Results are deterministic (sorted) and capped at about 12 KB.

Versus the executor's native MCP (`execute_script` + console scraping): the native one runs arbitrary code with unbounded output and no game knowledge. These tools are structured, bounded, read-only, privacy-masked and cross-referenced with the static graph, so an agent can stay on this one MCP; keep the native one only for things no probe covers.

### Teleport persistence (`PersistTeleport`, `AgentFile`)

A teleport (lobby to match, next round or server) ends the agent. With `PersistTeleport` (default `true`) the agent queues itself through the executor's `queue_on_teleport` (or `queueonteleport`). After the teleport the queued code waits for `game:IsLoaded()`, restores the agent's original JSON-serializable options, sets `Root` from `BaseRoot` (the first agent's root) and appends `-<PlaceId>` only when the place differs from `BasePlaceId`, so A to B to A keeps `Root`, `Root-B`, `Root`, and runs `AgentFile` again, which queues itself once more. The start line shows `teleport: armed` or the reason it is off. Set `AgentFile` to the workspace path of `Potassium Live.luau` (default `"Potassium Live.luau"`); if the file is missing the agent prints a hint and does not queue. `__AHL_LIVE.Stop()` makes a best-effort cancel with an empty queue call; cancel support varies by executor, so a queued resume may still run after an explicit Stop on some executors. The heartbeat reports `capabilities.persistTeleport`.
