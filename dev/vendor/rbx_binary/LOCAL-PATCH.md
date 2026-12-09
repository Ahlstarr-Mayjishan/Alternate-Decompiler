# Local rbx_binary runtime patch

This runtime snapshot comes from the checksum-verified crates.io rbx_binary 3.0.0
archive. PROVENANCE.json records its upstream commit and original source hashes.
PATCH.diff is the complete runtime delta in src/chunk.rs, src/core.rs and
src/deserializer/state.rs:
- Chunk::decode returns InvalidData when decoded length differs from the header.
- Internal binary/UTF-8 strings require every declared byte, returning
  UnexpectedEof for truncation. A fixed 8 KiB read buffer grows the result only
  for bytes actually read, with fallible reservation; a false length does not
  preallocate that claim. Interrupted reads retry; other I/O errors propagate.
  UTF-8 validation remains strict only on read_string; binary buffers remain raw.
- Content property tables check minimum bytes before URI/object allocations;
  missing count words and missing discriminator-selected entries return errors.
  Ignored external referents must have every declared byte and no longer allocate
  a zero buffer from their count. URI buffers grow only as actual entries decode.
  None, URI (including Unicode), Object and complete external tables retain their
  existing behavior. Unknown object referents still become Content::none().
- PRNT counts/complete paired arrays are checked before allocation; unknown child
  and parent referents return InvalidData. One linear traversal at END verifies
  every instance is reachable exactly once, rejecting duplicate assignments,
  cycles and missing links before finish can panic or silently discard data.
  Root/sibling order and complete multi-chunk tables keep their prior behavior.
  Empty models remain valid; no catch-panic/global panic-hook workaround is used.
Valid source/name bytes and the existing LZ4/ZSTD codecs remain unchanged.
The global Cargo cache and registry source were not modified.

Cargo.toml omits the upstream development dependencies and benchmark target.
UPSTREAM-Cargo.toml preserves the exact original manifest. This is a runtime
snapshot, not a standalone copy of the upstream development/test environment.
The original MIT license and authorship remain in LICENSE.txt and source.

The release gate verifies this snapshot with tests/vendor_source_audit.py and
hashes every vendored input in its source snapshot. Future runtime changes must
update the reviewed delta/provenance and add regression evidence; dependency
updates must re-evaluate this patch. This fix does not certify every semantic
count or aggregate DOM allocation, or every possible malformed binary file.
