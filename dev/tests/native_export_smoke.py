#!/usr/bin/env python3
"""Smoke: native export fixture -> convert (-native) -> hierarchy + optional Tovek fill."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "native-export-smoke"
EXE = ROOT / "potassium-rojo-tui.exe"


def main() -> int:
    if not EXE.is_file():
        print(f"missing {EXE}; build release from dev/ first", file=sys.stderr)
        return 2
    if not FIXTURE.is_dir():
        print(f"missing fixture {FIXTURE}", file=sys.stderr)
        return 2

    # Restore pristine failed row so repeated runs stay deterministic.
    partial = FIXTURE / "manifest.partial.jsonl"
    pristine = (
        '{"index":1,"name":"Util","className":"ModuleScript","robloxPath":"ReplicatedStorage.Util",'
        '"pathSegments":["ReplicatedStorage","Util"],"bytecodeHash":"smoke1",'
        '"sourceFile":"sources/smoke1.luau","status":"decompiled","decompiler":"potassium-native","sourceBytes":42}\n'
        '{"index":2,"name":"Broken","className":"ModuleScript","robloxPath":"ReplicatedStorage.Broken",'
        '"pathSegments":["ReplicatedStorage","Broken"],"bytecodeHash":"smoke2","status":"failed",'
        '"decompiler":"none","error":"fixture failure","bytecodeFile":"bytecode/smoke2.bin",'
        '"bytecodeRobloxEncoded":false}\n'
    )
    partial.write_text(pristine, encoding="utf-8")
    generated = FIXTURE / "sources" / "smoke2.luau"
    if generated.is_file():
        generated.unlink()

    with tempfile.TemporaryDirectory(prefix="potassium-native-smoke-") as tmp:
        out = Path(tmp) / "workspace"
        proc = subprocess.run(
            [str(EXE), "--convert-native", str(FIXTURE), str(out), "Smoke Native"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        print(proc.stdout)
        if proc.stderr:
            print(proc.stderr, file=sys.stderr)
        if proc.returncode not in (0, 2):
            return proc.returncode
        manifest_path = out / "studio-import-manifest.json"
        if not manifest_path.is_file():
            print("studio-import-manifest.json missing", file=sys.stderr)
            return 1
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("schemaVersion") != 2:
            print("expected schemaVersion 2", file=sys.stderr)
            return 1
        if int(manifest.get("tovekFilled") or 0) < 1:
            print("expected tovekFilled >= 1", file=sys.stderr)
            return 1
        if not (out / "_ref" / "INDEX.md").is_file() and proc.returncode == 0:
            print("expected _ref when convert exit 0", file=sys.stderr)
            return 1
        print("native_export_smoke: ok")

    # Leave fixture pristine for the next run / VCS.
    partial.write_text(pristine, encoding="utf-8")
    if generated.is_file():
        generated.unlink()
    return 0


if __name__ == "__main__":
    sys.exit(main())
