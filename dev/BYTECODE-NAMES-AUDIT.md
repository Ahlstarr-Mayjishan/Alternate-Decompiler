# Bytecode names audit

`dev/scripts/bytecode_names_audit.py` answers one question: does the bytecode a
Roblox client receives still carry the real names of local variables and
upvalues?

- **No names anywhere:** generated names such as `u1` and `v1` in decompiled
  output are a real limit; only guessing can improve them.
- **Names in some scripts:** those names can be recovered exactly and should be
  preferred over any guess.

Luau writes these names only at debug level 2 (`-g2`). Level 1, the default,
keeps line info and function names but no variable names. The tool reports
both, so a dump can be placed on that scale.

The tool reads dumped files offline. It does not need Roblox or Potassium to be
running, does not import the analyzer, and does not touch `parser.rs`.

## 1. Get bytecode files

The exporter already writes raw bytecode as `.bin` files, but by default only
for scripts whose decompile failed. A normal export with 0 failures has an empty
or missing `bytecode/` folder. To dump every script:

- In the exporter UI, pick the **Bytecode** mode (fast dump, no in-game
  decompile), or
- set `getgenv().__AHL_EXPORT_OPTIONS = { DecompileMode = "bytecode" }` before
  running it, or `{ DumpBytecodeAlways = true }` to keep the normal decompile
  and also save bytecode.

The files land in `bytecode/` inside the export folder in the Potassium
`workspace` (for example `potassium_export_<PlaceId>_<token>/bytecode/`). They
are stored as Roblox delivers them (`RSB1`, usually scrambled and
Zstd-compressed); the tool unpacks them.

## 2. Run the audit

```
python -I dev/scripts/bytecode_names_audit.py "<path to export folder or bytecode folder>"
```

Options:

- `--per-file`: one line per file.
- `--json report.json`: full report as JSON (no names unless `--samples`).
- `--samples N`: print up to N names. Off by default, because the names come
  from someone else's game.
- `--all-files`: read every file, not only `.bin`, `.luac` and `.bytecode`.

Zstd support comes from Python 3.14+ (`compression.zstd`), the `zstandard`
package (`python -m pip install zstandard`), or a system `libzstd`. Without
one, compressed files are listed as "needs zstd" and raw files are still read.

Exit code: 0 when at least one file was read, 2 when none could be read.

## 3. Read the result

The last line is the verdict. The counts above it say how far debug info goes:

| Line | Meaning |
| --- | --- |
| with function name / with line info | debug level 1 data is present |
| with params or upvalues | functions that would carry names at level 2 |
| with local/upvalue names | functions that actually carry them |
| Scripts with any names | scripts where real names can be recovered |

## Tests

```
python -I -B dev/tests/bytecode_names_audit.py
```

Fixtures in `dev/tests/fixtures/bytecode-names` come from `sample.luau`
compiled with luau-compile 0.750 at `-g0`, `-g1` and `-g2` (bytecode v14), plus
the `-g2` file wrapped as Zstd, plain RSB1 and scrambled RSB1.
`make_fixtures.py` there rebuilds them (needs luau-compile and libzstd). When
luau-compile is on `PATH`, the test also compiles the sample fresh and compares.
