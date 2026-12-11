# Potassium Rojo TUI — Live Development Tree (0.5.0)

- **Portable root:** parent folder (`..\`) — launchers, current `.exe`, and `Roblox scripts\` (`Potassium Decompiler.luau`, `Potassium Native Exporter.luau`, `Potassium Remote Spy.luau`).
- **Source of truth:** this `dev/` tree (`Cargo.toml`, `src/`, `scripts/`, `tests/`, `vendor/`).

## Modular Architecture

```text
dev/
├── src/
│   ├── bytecode/                 # Luau container + bytecode intelligence + CFG/MLIL/HLIL
│   │   ├── container.rs          # XXH32, RSB1 (plain/scrambled) & Zstd unpacking
│   │   ├── parser.rs             # Luau v3-v14 binary chunk & proto parser
│   │   ├── opcodes.rs            # Opcode table, decode-key, cross-proto upvalue symbolic recovery
│   │   ├── cfg.rs                # Binary Ninja/Ghidra-style Basic-Block CFG & MLIL lifter
│   │   ├── hlil.rs               # Dominator tree, natural loops & structured pseudo-Luau HLIL
│   │   ├── analysis.rs           # Structured BytecodeReport & obfuscation diagnostics
│   │   ├── disasm.rs             # Pass 4 Luau disassembly, HLIL/CFG & `if false` link stubs
│   │   └── mod.rs                # Public facade & unit tests
│   ├── decompile_polish/         # Scope-safe offline decompiler post-processor (--polish)
│   │   ├── lexer.rs              # Lossless Luau token scanner
│   │   ├── renamer.rs            # Collision-proof, shadow-proof semantic local renamer
│   │   ├── types.rs              # Hex-Rays-style backward usage param type/shape inference + @inferred-params
│   │   ├── deobf.rs              # Obfuscator fingerprinting + decimal/hex byte-escape & bit32.bxor decoder
│   │   ├── cleanup.rs            # Non-destructive string.char annotations & quality metrics
│   │   └── mod.rs                # Single-file & workspace polisher + unit tests
│   ├── tovek/                    # Offline decompiler orchestration
│   │   ├── config.rs             # TovekConfig, discovery, cache keys, fallback entries
│   │   ├── updater.rs            # GitHub release check + SHA-256 verified auto-update
│   │   ├── passes.rs             # Pass 1 / 2 / 2b batch & single-file retries
│   │   ├── fallback.rs           # Pass 3 external decompilers & Pass 4 bytecode recovery
│   │   └── mod.rs                # Unified decompile entrypoint & cache hydration
│   └── bin/
│       ├── potassium_rojo_tui.rs # CLI (--mcp, --setup-mcp, --query, --reindex, --polish, --inspect-bytecode) + TUI
│       └── tui/                  # Modular TUI (layout.rs, state.rs, reference.rs, mcp_setup.rs, view.rs, ...)
└── scripts/
    ├── potassium_ref.py          # Thin entrypoint (embedded into single-binary TUI)
    ├── potassium_ref_pkg/        # Modular static analyzer package
    │   ├── model.py              # Dataclasses, normalization, clone dedup, package filter
    │   ├── luau_parser.py        # Stripper, balanced args, require/call/mechanic extractors
    │   ├── resolver.py           # Cross-module constant/table-field export & path resolution
    │   ├── analyzer.py           # File analysis, barrel re-exports, spy-log merge, gameContext
    │   ├── semantics.py          # State Bus XREFs, OOP Class Catalog, Asset XREFs, Decompile Health
    │   ├── graph.py              # Call graph, PageRank hubs, execution flows, diffs
    │   ├── diagrams.py           # Syntax-verified Mermaid diagrams & integrity check (GRAPHS.md)
    │   ├── render.py             # GAME-BRAIN, GRAPHS, FLOWS, PROTOCOL, STATE-BUS, CLASSES, MECHANICS
    │   └── storage.py            # Atomic JSON/Markdown writers, watch mode, CLI orchestration
    ├── potassium_ref_query.py    # Thin entrypoint for --query and --mcp
    └── potassium_ref_query_pkg/  # 20-tool AI query engine + compact stdio MCP server
        ├── graph_ops.py          # TypedGraph: render_subgraph, find_shortest_path, analyze_impact
        ├── index.py              # WorkspaceIndex (clusters, callers, table, statebus, classes, dossier, health)
        ├── mcp.py                # Compact JSON-RPC 2.0 stdio MCP server (20 tools + 4 prompts + every _ref/*.md as a resource, hot-reload; template `ref:///{section}/{page}` serves paginated `_ref/<section>/*.md` sub-pages, never `readable/`)
        └── cli.py                # CLI dispatch (`--query <ws> <subcommand> [--compact]`)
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
