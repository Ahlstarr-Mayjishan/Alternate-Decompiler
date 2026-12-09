# Potassium Rojo TUI — Live Development Tree (0.5.0)

- **Portable root:** parent folder (`..\`) — launchers, current `.exe`, and `Roblox scripts\` (`Potassium Decompiler.luau`, `Potassium Native Exporter.luau`, `Potassium Remote Spy.luau`).
- **Source of truth:** this `dev/` tree (`Cargo.toml`, `src/`, `scripts/`, `tests/`, `vendor/`).

## Modular Architecture

```text
dev/
├── src/
│   ├── bytecode/                 # Luau container + bytecode intelligence
│   │   ├── container.rs          # XXH32, RSB1 (plain/scrambled) & Zstd unpacking
│   │   ├── parser.rs             # Luau v3-v14 binary chunk & proto parser
│   │   ├── opcodes.rs            # Opcode table, decode-key detection, symbolic call recovery
│   │   ├── disasm.rs             # Pass 4 Luau disassembly & `if false` link stubs
│   │   └── mod.rs                # Public facade & unit tests
│   ├── tovek/                    # Offline decompiler orchestration
│   │   ├── config.rs             # TovekConfig, discovery, cache keys, fallback entries
│   │   ├── updater.rs            # GitHub release check + SHA-256 verified auto-update
│   │   ├── passes.rs             # Pass 1 / 2 / 2b batch & single-file retries
│   │   ├── fallback.rs           # Pass 3 external decompilers & Pass 4 bytecode recovery
│   │   └── mod.rs                # Unified decompile entrypoint & cache hydration
│   └── bin/
│       ├── potassium_rojo_tui.rs # CLI (--mcp, --query, --reindex, --update-tovek) + TUI main
│       └── tui/                  # Modular TUI (layout.rs, state.rs, reference.rs, view.rs, ...)
└── scripts/
    ├── potassium_ref.py          # Thin entrypoint (embedded into single-binary TUI)
    ├── potassium_ref_pkg/        # Modular static analyzer package
    │   ├── model.py              # Dataclasses, normalization, clone dedup, package filter
    │   ├── luau_parser.py        # Stripper, balanced args, require/call/mechanic extractors
    │   ├── resolver.py           # Cross-module constant/table-field export & path resolution
    │   ├── analyzer.py           # File/workspace analysis, spy-log merge, gameContext ingest
    │   ├── graph.py              # Call graph, PageRank hubs, execution flows, diffs
    │   ├── render.py             # GAME-BRAIN, FLOWS, PROTOCOL, MECHANICS, AGENT-QUICKSTART
    │   └── storage.py            # Atomic JSON/Markdown writers, watch mode, CLI orchestration
    ├── potassium_ref_query.py    # Thin entrypoint for --query and --mcp
    └── potassium_ref_query_pkg/  # 11-tool AI query engine + stdio MCP server
        ├── index.py              # WorkspaceIndex + clusters / deep callers / data table inspector
        ├── mcp.py                # JSON-RPC 2.0 stdio MCP server (11 tools)
        └── cli.py                # CLI dispatch (`--query <ws> <subcommand>`)
```

## Build & Verification

```powershell
cd "D:\Roblox Site\Scripting\Potassium Rojo TUI\dev"
cargo fmt --package rbxl-script-extractor --check
cargo clippy --all-targets --locked --offline -- -D warnings
cargo test --all-targets --locked --offline
cargo build --release --bins --locked --offline
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\Release.ps1 -SourceRoot . -WindowsTerminal -SoakBatches 40 -SoakSeconds 15
```

Offline Tovek + fallback chain + auto-update: see `NATIVE-EXPORTER.md` and `START-HERE.txt`.
