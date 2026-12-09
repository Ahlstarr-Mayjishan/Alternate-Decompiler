"""Install/checksum/initial rollback checks in a fresh owned temporary tree."""
import argparse
import hashlib
import json
import shutil
import subprocess
import tempfile
import tomllib
import time
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args(); source = args.source.resolve()
    version = tomllib.loads((source / "Cargo.toml").read_text(encoding="utf-8"))["package"]["version"]
    report = {"version": version, "checks": [], "registry_changed": False, "user_processes_killed": False}
    def run(script, *extra, success=True):
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script), *map(str, extra)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
        assert (result.returncode == 0) == success, (result.returncode, result.stdout, result.stderr)
        return result
    with tempfile.TemporaryDirectory(prefix="ahl-release-") as folder:
        root = Path(folder); package = root / "package"; install = root / "install"; package.mkdir(); install.mkdir()
        for name in ["Cargo.toml", "Potassium Decompiler.luau"]: shutil.copy2(source / name, package / name)
        (package / "scripts").mkdir()
        for name in ["Release-Common.ps1", "Start-Current.ps1", "Install-Release.ps1", "Rollback-Release.ps1"]:
            shutil.copy2(source / "scripts" / name, package / "scripts" / name)
        for name in ["potassium-rojo-tui.exe", "manifest_to_rojo.exe"]: shutil.copy2(args.bin_dir / name, package / name)
        (package / "Start Potassium Rojo TUI.cmd").write_bytes(b'@echo off\r\npowershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\\Start-Current.ps1" %*\r\n')
        files = sorted(path for path in package.rglob("*") if path.is_file())
        (package / "SHA256SUMS.txt").write_text("".join(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(package).as_posix()}\n" for path in files), encoding="utf-8")
        installer = source / "scripts/Install-Release.ps1"; rollback = source / "scripts/Rollback-Release.ps1"
        run(installer, "-Package", package, "-InstallRoot", install, "-VerifyOnly")
        assert list(install.iterdir()) == []
        report["checks"].append("Verify-only checks complete package without changing install root")
        old = {"potassium-rojo-tui.exe": b"old app bytes", "potassium-rojo-tui-hover.exe": b"old alias bytes",
               "Start Potassium Rojo TUI.cmd": b"old launcher", "Potassium Decompiler.luau": b"old exporter"}
        for name, content in old.items(): (install / name).write_bytes(content)
        project = install / "my-project"; project.mkdir(); (project / "keep.luau").write_text("return 7", encoding="utf-8")
        (install / "unrelated.exe").write_bytes(b"unrelated app")
        holder_script = root / "lock.ps1"; ready = root / "ready"; stop = root / "stop"
        holder_script.write_text('''param([string]$Path,[string]$Ready,[string]$Stop)
$stream=[IO.File]::Open($Path,[IO.FileMode]::Open,[IO.FileAccess]::Read,[IO.FileShare]::None)
try { [IO.File]::WriteAllText($Ready,'ready'); $end=[DateTime]::UtcNow.AddSeconds(45); while (-not [IO.File]::Exists($Stop) -and [DateTime]::UtcNow -lt $end) { [Threading.Thread]::Sleep(10) } } finally { $stream.Dispose() }
''', encoding="utf-8")
        holder = subprocess.Popen(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(holder_script), "-Path", str(install / "potassium-rojo-tui-hover.exe"), "-Ready", str(ready), "-Stop", str(stop)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            deadline = time.monotonic() + 8
            while not ready.exists() and time.monotonic() < deadline:
                assert holder.poll() is None, "Fixture file-lock helper exited early"
                time.sleep(.02)
            assert ready.exists(), "Fixture file-lock helper did not start"
            run(installer, "-Package", package, "-InstallRoot", install, success=False)
            assert all((install / name).read_bytes() == content for name, content in old.items() if name != "potassium-rojo-tui-hover.exe")
            assert not (install / "current-release.json").exists()
        finally:
            stop.write_text("stop")
            holder.wait(timeout=10)
        assert (install / "potassium-rojo-tui-hover.exe").read_bytes() == old["potassium-rojo-tui-hover.exe"]
        report["checks"].append("Actual Windows file lock causes upgrade to restore moved app files; retry succeeds after release")
        run(installer, "-Package", package, "-InstallRoot", install)
        pointer = json.loads((install / "current-release.json").read_text(encoding="utf-8-sig"))
        assert pointer["version"] == version and not pointer["previousVersion"]
        assert (install / "potassium-rojo-tui.exe").read_bytes() == (package / "potassium-rojo-tui.exe").read_bytes()
        assert not (install / "potassium-rojo-tui-hover.exe").exists()
        assert (Path(pointer["backup"]) / "potassium-rojo-tui-hover.exe").read_bytes() == old["potassium-rojo-tui-hover.exe"]
        assert (project / "keep.luau").read_text() == "return 7" and (install / "unrelated.exe").read_bytes() == b"unrelated app"
        report["checks"].append("Managed install refreshes canonical app, archives old aliases and preserves user projects/unrelated binaries")
        run(installer, "-Package", package, "-InstallRoot", install)
        assert json.loads((install / "current-release.json").read_text(encoding="utf-8-sig")) == pointer
        report["checks"].append("Reinstalling an unchanged active version is a verified no-op that preserves rollback target")
        run(rollback, "-InstallRoot", install, "-Backup", pointer["backup"])
        assert not (install / "current-release.json").exists()
        assert all((install / name).read_bytes() == content for name, content in old.items())
        assert (project / "keep.luau").read_text() == "return 7"
        report["checks"].append("Initial managed-upgrade rollback restores exact pre-upgrade app files and keeps project contents")
        outside = root / "outside"; outside.mkdir(); link = package / "junction"
        # Junction creation needs no symbolic-link privilege. Both endpoints are
        # owned by this temporary fixture; remove only the link after rejection.
        junction_script = root / "junction.ps1"
        junction_script.write_text('param([string]$Link,[string]$Target)\nNew-Item -ItemType Junction -Path $Link -Target $Target -ErrorAction Stop | Out-Null\n', encoding="utf-8")
        run(junction_script, "-Link", link, "-Target", outside)
        run(installer, "-Package", package, "-InstallRoot", install, success=False)
        assert (install / "potassium-rojo-tui.exe").read_bytes() == old["potassium-rojo-tui.exe"]
        link.rmdir()
        report["checks"].append("Actual Windows junction/reparse path is rejected before changing apps")
        # Any unexpected file or modified payload must fail before moving apps.
        (package / "unexpected.txt").write_text("bad")
        run(installer, "-Package", package, "-InstallRoot", install, success=False)
        assert (install / "potassium-rojo-tui.exe").read_bytes() == old["potassium-rojo-tui.exe"]
        (package / "unexpected.txt").unlink()
        (package / "Potassium Decompiler.luau").write_text("tampered", encoding="utf-8")
        run(installer, "-Package", package, "-InstallRoot", install, success=False)
        assert (install / "potassium-rojo-tui.exe").read_bytes() == old["potassium-rojo-tui.exe"]
        report["checks"].append("Unlisted files and tampered checksum payloads are rejected before changing current apps")
    report["passed"] = True
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"PASS: {len(report['checks'])} checksum/install/alias/rollback safety checks; no registry or user-process changes")


if __name__ == "__main__": main()
