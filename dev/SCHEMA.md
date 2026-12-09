# AHL format 1 / hierarchy schema 2

AHL is one UTF-8 JSON file. This version is uncompressed. It reduces file count
and deduplicates Source content; it does not claim a compression ratio.

Required envelope:
`format: "potassium-ahl"`, `formatVersion: 1`, `schemaVersion: 2`,
`hierarchyFormat: "potassium-nodes-v2"`, `nodes: []`, `sources: []`.

Node: id, optional parentId, name, className; optional sourceId, status, error.
Source: id, source (text, including valid empty text).
Readers accept intentionally empty embedded text. The live exporter treats an
empty Source property as unverified, because replicated Source may be stripped;
it tries native decompile or records a failure rather than claiming recovery.
Each Instance has its own ID, even when name/source match. Parent IDs, not names
or filesystem paths, define hierarchy. AHL does not allow external sourceFile.
Cycles, duplicate/empty IDs, missing parent/source IDs and unsupported versions
are rejected before publishing a workspace.

Optional node properties: Disabled boolean for Script/LocalScript; RunContext
Legacy/Server/Client/Plugin for Script. Unsupported properties fail validation.
Exporter stats include discovered, decompiled, readable, duplicate, failed.
Stats also record excludedSystemScripts and excludedSystemRemotes. AHL carries
robloxSystemLibraries="excluded"; system roots are identified by instance ancestry.
Conversion preserves per-node status/error in studio-import-manifest.json, so a
missing-source placeholder can be traced back to its full recorded reason.
Optional scope/executor/place/time/fallback fields are informational, not instructions.

Exporter source outcome detail (additive, December 2026): `stats.failed` retains
its legacy meaning: all script nodes without exported source. It equals
`sourceUnavailable + decompileFailed + invalidSource`. The corresponding optional
node and script-record `sourceStatus` values are `unavailable` (empty bytecode,
or inaccessible/empty Source with no decompiler), `decompile_failed` (decompiler
threw or returned a failed/empty result), and `invalid_source` (invalid UTF-8).
These nodes retain `status: "failed"`, their hierarchy, and a textual `error`;
they do not acquire a source reference. Older readers can ignore the additive
fields. Current conversion retains status/error, but does not copy sourceStatus
or the aggregate stats into the converted workspace manifest. Source unavailable
does not prove why code is absent or that server code can be recovered.

Studio output compatibility (0.4.2): RobloxReplicatedStorage, Player and PlayerGui
are emitted as Folder archives because Studio discards these runtime containers.
Input nodes and output manifest className retain the original class; adapted
manifest nodes additionally record studioClassName="Folder". The output manifest
studioCompatibility array lists id, originalClassName, studioClassName and
mode="editable-archive" for each adaptation (empty when none are needed).
Generated Folder attributes PotassiumOriginalClass (string) and
PotassiumStudioArchive (true) retain provenance in Studio. Names, relative parent
relationships, script/remote classes and Source content are preserved. This is a
data archive, not a recreation of runtime permissions or behavior. This output
metadata does not change the AHL input envelope or authorize imported code to run.

Manifest v2 remains supported with Node.sourceFile relative to the export root;
source escaping/traversal is rejected. Since 0.4.3, optional properties on v2
manifest nodes use the same Disabled/RunContext rules as AHL: supported values
are preserved and invalid types, class combinations or unknown properties fail
both inspection and conversion. Absent properties remain compatible with old
v2 exports. Legacy v1 cannot preserve all Instance
identities/classes and continues its historical remapping behavior.

Each input file and each external source file is limited to 512 MiB. Inspection
and conversion reject larger files before decoding. Readers enforce the limit
if a file grows after its size check, reporting an error rather than treating
the limit as artificial EOF. Manifest v2 additionally limits the sum of external
source bytes to 512 MiB. Unique canonical paths are checked before any source is
loaded; actual reads consume the remaining total budget, including file growth.
Relative aliases of one canonical path share storage and are charged once.
Distinct canonical paths are charged separately, even when content matches or
they refer to hard links. Original sourceFile spellings and every node identity
remain intact. These limits count bytes, not total process memory or all internal
allocations of a compressed binary DOM.

Binary framing is validated before its headers reach rbx_binary: file version 0,
complete headers/payloads, zero reserved fields, and compression blocks with at
least four bytes (a limitation of rbx_binary 3.0.0). Binary header limits are
1000000 scene instances and 200000 classes; the sum of declared decoded chunk
lengths cannot exceed 512 MiB. This supplements the physical file limit. It does
not certify every internal semantic count or aggregate allocation of the DOM
decoder. Internal binary/UTF-8 strings must contain all declared bytes. Strings
grow incrementally from actual bytes; short strings return UnexpectedEof instead
of silently truncating or preallocating unverified length claims. Valid binary
buffers remain raw, while UTF-8 strings retain strict encoding validation.
The bundled rbx_binary 3.0.0 runtime also returns InvalidData when
decoded length differs from the chunk header. This also protects complete LZ4 or
ZSTD blocks with a false outer decoded length. Codecs and successful decoding
are unchanged. Provenance and the complete runtime delta are in
vendor/rbx_binary/PROVENANCE.json and PATCH.diff; the global registry is unmodified.
