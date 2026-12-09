"""Verify the vendored runtime is the recorded upstream plus the reviewed length checks."""
import argparse, hashlib, json, re
from pathlib import Path
from vendor_content_patch import OLD as CONTENT_OLD, NEW as CONTENT_NEW
from vendor_parents_patch import OLD as PARENTS_OLD, NEW as PARENTS_NEW

OLD = '        assert_eq!(data.len(), header.len as usize);'
NEW = '''        if data.len() != header.len as usize {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                format!(
                    "Binary chunk {:?} decoded length mismatch: declared {}, got {}",
                    header.name, header.len, data.len()
                ),
            ));
        }'''

CORE_PATCHES = [('        let mut value = Vec::with_capacity(length as usize);\n        self.take(length as u64).read_to_end(&mut value)?;\n\n        Ok(value)', '        // Read in bounded blocks instead of reserving an unverified length.\n        let mut value = Vec::new();\n        let mut reader = self.take(u64::from(length));\n        let mut buffer = [0; 8192];\n        while reader.limit() != 0 {\n            let bytes_read = match reader.read(&mut buffer) {\n                Ok(0) => {\n                    return Err(io::Error::new(\n                        io::ErrorKind::UnexpectedEof,\n                        format!(\n                            "Binary string is truncated: declared {}, got {}",\n                            length, value.len()\n                        ),\n                    ));\n                }\n                Ok(bytes_read) => bytes_read,\n                Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,\n                Err(error) => return Err(error),\n            };\n            value.try_reserve(bytes_read).map_err(io::Error::other)?;\n            value.extend_from_slice(&buffer[..bytes_read]);\n        }\n\n        Ok(value)'), ('        let length = self.read_le_u32()?;\n        let mut value = String::with_capacity(length as usize);\n        self.take(length as u64).read_to_string(&mut value)?;\n\n        Ok(value)', '        let value = self.read_binary_string()?;\n        String::from_utf8(value).map_err(|error| io::Error::new(io::ErrorKind::InvalidData, error))')]

def runtime_manifest(text):
    text = re.sub(r'(?ms)^\[\[bench\]\]\n.*?(?=^\[|\Z)', '', text)
    return re.sub(r'(?ms)^\[dev-dependencies[^\n]*\]\n.*?(?=^\[|\Z)', '', text)

def digest(data): return hashlib.sha256(data).hexdigest()

def verify(root):
    vendor = root/'vendor/rbx_binary'
    record = json.loads((vendor/'PROVENANCE.json').read_text(encoding='utf-8'))
    assert record['upstream_crate_sha256'] == 'd0a6f15a595fab79d15d50799335543ac5b97618c31ad3d0c93e2713a8bf8d34'
    assert record['upstream_commit'] == 'f96e7383aea61730993aabb2c8e7192dd3e19b21'
    assert record['changed_runtime_files'] == ['src/chunk.rs', 'src/core.rs', 'src/deserializer/state.rs']
    actual = {p.relative_to(vendor).as_posix() for p in (vendor/'src').rglob('*') if p.is_file()}
    assert actual == set(record['upstream_runtime_sha256']), 'Unrecorded or missing vendored source'
    for name, expected in record['upstream_runtime_sha256'].items():
        path = vendor/name
        assert not path.is_symlink() and path.resolve().is_relative_to(vendor.resolve())
        data = path.read_bytes()
        if name == 'src/chunk.rs':
            assert data.count(NEW.encode()) == 1 and OLD.encode() not in data
            assert digest(data) == record['patched_chunk_sha256']
            data = data.replace(NEW.encode(), OLD.encode(), 1)
        if name == 'src/core.rs':
            assert digest(data) == record['patched_core_sha256']
            for old, new in CORE_PATCHES:
                assert data.count(new.encode()) == 1 and old.encode() not in data
                data = data.replace(new.encode(), old.encode(), 1)
        if name == 'src/deserializer/state.rs':
            assert digest(data) == record['patched_state_sha256']
            assert data.count(PARENTS_NEW.encode()) == 1
            data = data.replace(PARENTS_NEW.encode(), PARENTS_OLD.encode(), 1)
            assert data.count(CONTENT_NEW.encode()) == 1
            data = data.replace(CONTENT_NEW.encode(), CONTENT_OLD.encode(), 1)
        assert digest(data) == expected, f'Unexpected runtime change: {name}' 
    manifest = (vendor/'UPSTREAM-Cargo.toml').read_bytes()
    assert digest(manifest) == record['upstream_manifest_sha256']
    assert (vendor/'Cargo.toml').read_text(encoding='utf-8') == runtime_manifest(manifest.decode())
    license = (vendor/'LICENSE.txt').read_bytes()
    assert digest(license) == record['license_sha256']
    assert license == (root/'licenses/rbx_binary-3.0.0/rbx-dom-MIT.txt').read_bytes()
    assert digest((vendor/'PATCH.diff').read_bytes()) == record['patch_sha256']
    cargo = (root/'Cargo.toml').read_text(encoding='utf-8')
    assert 'rbx_binary = { version = "3.0.0", path = "vendor/rbx_binary" }' in cargo
    return dict(passed=True, upstream_version='3.0.0', upstream_crate_sha256=record['upstream_crate_sha256'],
                unchanged_runtime_files=len(actual)-3, changed_runtime_files=['src/chunk.rs', 'src/core.rs', 'src/deserializer/state.rs'],
                patched_chunk_sha256=record['patched_chunk_sha256'], patched_core_sha256=record['patched_core_sha256'], patched_state_sha256=record['patched_state_sha256'], license_verified=True,
                codec_dependencies_unchanged=True, runtime_manifest_verified=True,
                limits=['Runtime snapshot has no standalone upstream development/benchmark dependencies.',
                        'Reviewed changes reject decoded length mismatch and incomplete internal strings without preallocating their claims; Content tables check counts, EOF and discriminator consumption; parent graphs reject unknown/duplicate/cyclic/missing links before tree construction; other semantic allocation limits still need review.'])

def main():
    p=argparse.ArgumentParser(); p.add_argument('--source', type=Path, required=True); p.add_argument('--report', type=Path, required=True)
    a=p.parse_args(); report=verify(a.source.resolve())
    a.report.write_text(json.dumps(report, indent=2), encoding='utf-8')
    print('PASS: exact upstream runtime snapshot, decoded-length error and exact internal-string reads, Content tables and parent graphs, unchanged codec dependencies and license')

if __name__ == '__main__': main()
