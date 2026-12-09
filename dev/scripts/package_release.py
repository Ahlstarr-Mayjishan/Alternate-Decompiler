"""Deterministic allowlisted release archive; input builds need not be bit-identical."""
import argparse
import hashlib
import json
import shutil
import tomllib
import zipfile
from pathlib import Path

ROOT_FILES = ["Cargo.toml", "Cargo.lock", "Potassium Decompiler.luau", "README.md", "SCHEMA.md",
              "NATIVE-EXPORTER.md", "potassium-rojo-tui.example.json",
              "REFERENCE-ANALYSIS.md", "START-HERE.txt", "THIRD-PARTY-NOTICES.txt",
              "TEST-RESULTS.txt", "UX-AUDIT.md", "Enable AHL files.ps1", "Enable AHL files.cmd"]
DIRECTORIES = ["src", "tests", "scripts", "licenses", "vendor"]
EXCLUDED_PARTS = {"__pycache__", ".git", ".build", "target", "backups", "releases", "qa"}


def safe_file(path, root):
    relative = path.relative_to(root)
    assert not path.is_symlink() and path.resolve().is_relative_to(root.resolve()), f"External/reparse path: {path}"
    for parent in path.parents:
        if parent == root: break
        assert not parent.is_symlink(), f"Reparse parent: {parent}"
    assert all(part not in EXCLUDED_PARTS for part in relative.parts), relative
    return relative.as_posix()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--report-dir", type=Path, required=True)
    parser.add_argument("--package-dir", type=Path, required=True)
    parser.add_argument("--zip", type=Path, required=True)
    args = parser.parse_args()
    source = args.source.resolve(); files = {}
    version = tomllib.loads((source / "Cargo.toml").read_text(encoding="utf-8"))["package"]["version"]
    for name in ROOT_FILES:
        path = source / name
        files[safe_file(path, source)] = path.read_bytes()
    for folder in DIRECTORIES:
        for path in sorted((source / folder).rglob("*")):
            relative = path.relative_to(source)
            if any(part in EXCLUDED_PARTS for part in relative.parts) or path.suffix == ".pyc": continue
            if path.is_file(): files[safe_file(path, source)] = path.read_bytes()
    # Launchers always resolve the current versioned installation when installed.
    files["Start Potassium Rojo TUI.cmd"] = ("@echo off\r\nsetlocal\r\npowershell.exe -NoProfile -ExecutionPolicy Bypass -File \"%~dp0scripts\\Start-Current.ps1\" %*\r\nendlocal\r\n").encode()
    for name in ["potassium-rojo-tui.exe", "manifest_to_rojo.exe"]:
        path = args.bin_dir / name
        assert path.is_file() and not path.is_symlink(), path
        files[name] = path.read_bytes()
    # Gate reports/logs are flat. Never descend into Studio helpers or user data.
    for path in sorted(args.report_dir.glob("*")):
        if path.is_file() and path.name != "package.log" and path.suffix in (".json", ".txt", ".log"):
            files["validation/" + safe_file(path, args.report_dir)] = path.read_bytes()
    assert "validation/RELEASE-GATE.json" in files, "Missing completed gate report"
    gate = json.loads(files["validation/RELEASE-GATE.json"])
    assert gate.get("passed") and gate.get("version") == version, "Gate/version mismatch"
    # Every locked third-party dependency must have attribution texts in the package.
    lock = tomllib.loads((source / "Cargo.lock").read_text(encoding="utf-8"))
    missing = [f"{p['name']}-{p['version']}" for p in lock["package"] if (p.get("source") or p['name'] == 'rbx_binary') and
               not any(name.startswith(f"licenses/{p['name']}-{p['version']}/") for name in files)]
    assert not missing, f"Dependency license text missing: {missing}"
    # Keep ordinary Windows extraction paths below 240 chars at a 100-char base.
    longest = max(len(name) for name in files)
    assert longest + 100 <= 240, f"Archive member is too long ({longest}); shorten package names"
    sums = "".join(f"{hashlib.sha256(content).hexdigest()}  {name}\n" for name, content in sorted(files.items()))
    files["SHA256SUMS.txt"] = sums.encode("utf-8")
    package = args.package_dir.resolve(); archive = args.zip.resolve()
    assert not package.exists(), f"Refusing to replace an existing package directory: {package}"
    assert not archive.exists(), f"Refusing to replace an existing archive: {archive}"
    package.mkdir(parents=True)
    for name, content in sorted(files.items()):
        target = package / name; target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(content)
    archive.parent.mkdir(parents=True, exist_ok=True)
    def write_archive(path):
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as output:
            for name, content in sorted(files.items()):
                entry = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0)); entry.compress_type = zipfile.ZIP_DEFLATED
                entry.create_system = 0; entry.external_attr = 0x20
                output.writestr(entry, content, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    write_archive(archive)
    with tempfile_archive(archive) as duplicate:
        write_archive(duplicate)
        assert archive.read_bytes() == duplicate.read_bytes(), "Packaging output is not deterministic"
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    archive.with_suffix(archive.suffix + ".sha256.txt").write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
    print(json.dumps({"version": version, "package": str(package), "archive": str(archive), "files": len(files), "sha256": digest,
                      "longest_member_chars": longest, "deterministic_archive_verified": True}))


class tempfile_archive:
    """Delete only our single freshly-created comparison file, never a directory."""
    def __init__(self, archive): self.path = archive.with_suffix(archive.suffix + ".compare")
    def __enter__(self):
        assert not self.path.exists(); return self.path
    def __exit__(self, *args): self.path.unlink(missing_ok=True)


if __name__ == "__main__": main()
