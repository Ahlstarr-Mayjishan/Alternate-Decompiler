# Supplied binary inspection

Input: rbxlx-to-rojo (1).exe, 4943872 bytes.
SHA256: fc834284eab34720e95b78d2c3d1f489b4b90bd8592a76afe93489c8ef6e97f9
The hash equals GitHub's published v1.0.2 asset digest:
https://github.com/Dexz00/Rbxlx-to-Rojo-Remake/releases/tag/v1.0.2

Static strings identified Rust rbx_xml/rbx_binary/rbx_dom_weak, rfd, filename
sanitizing and XML cleanup. Public source and a synthetic CLI run confirmed:
decode place -> retain script-bearing ancestors -> write Luau/meta/project.
There is no rojo.exe invocation in this conversion pipeline.
https://github.com/Dexz00/Rbxlx-to-Rojo-Remake/blob/main/src/cli.rs
https://github.com/Dexz00/Rbxlx-to-Rojo-Remake/blob/main/src/lib.rs

Our fixture found sanitized/renamed duplicate paths and omitted non-script remotes.
Its Script with only script children lost RunContext metadata. The independent
replacement retains original names through per-instance projects, adds remotes,
and preserves Disabled/RunContext even with nested scripts. Real Rojo roundtrips
verify those behaviors. No bytes were patched or upstream MPL code copied.

API terminology references:
https://docs.sunc.io/Filesystem/
https://docs.sunc.io/Scripts/
saveinstance options reference (not a dependency or downloaded runtime):
https://luau.github.io/UniversalSynSaveInstance/api/SynSaveInstance


Actual Nightbound file also exposed a reference failure: unknown scene tags,
then an empty integer on the tag-stripping retry. It returns code zero while
logging a decode error and creates no converted workspace. Our streaming
reader validates relevant fields without decoding unsupported scene properties.
This actual-file test is recorded in NIGHTBOUND-TEST.json.
