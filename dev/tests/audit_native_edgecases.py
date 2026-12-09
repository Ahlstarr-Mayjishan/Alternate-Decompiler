#!/usr/bin/env python3
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EXE = ROOT / "potassium-rojo-tui.exe"
M2R = ROOT / "manifest_to_rojo.exe"
BC = ROOT / "dev/tests/fixtures/native-export-smoke/bytecode/smoke2.bin"


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def run(args, env=None):
    proc = subprocess.run(
        args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()


def main() -> int:
    tmp = Path(os.environ.get("TEMP", ".")) / f"audit2-{os.urandom(4).hex()}"
    tmp.mkdir(parents=True, exist_ok=True)
    results = []

    # A: two failed scripts needing Tovek
    a = tmp / "two-fail"
    (a / "bytecode").mkdir(parents=True)
    (a / "sources").mkdir(parents=True)
    shutil.copy(BC, a / "bytecode/a.bin")
    shutil.copy(BC, a / "bytecode/b.bin")
    write(
        a / "manifest.partial.jsonl",
        "\n".join(
            [
                json.dumps(
                    {
                        "index": 1,
                        "name": "A",
                        "className": "ModuleScript",
                        "robloxPath": "ReplicatedStorage.A",
                        "pathSegments": ["ReplicatedStorage", "A"],
                        "bytecodeHash": "a",
                        "status": "failed",
                        "bytecodeFile": "bytecode/a.bin",
                        "bytecodeRobloxEncoded": False,
                        "decompiler": "none",
                        "error": "x",
                    }
                ),
                json.dumps(
                    {
                        "index": 2,
                        "name": "B",
                        "className": "ModuleScript",
                        "robloxPath": "ReplicatedStorage.B",
                        "pathSegments": ["ReplicatedStorage", "B"],
                        "bytecodeHash": "b",
                        "status": "failed",
                        "bytecodeFile": "bytecode/b.bin",
                        "bytecodeRobloxEncoded": False,
                        "decompiler": "none",
                        "error": "y",
                    }
                ),
                "",
            ]
        ),
    )
    write(
        a / "manifest.json",
        json.dumps(
            {
                "schemaVersion": 2,
                "format": "potassium-native-export",
                "formatVersion": 1,
                "placeId": 9,
            }
        ),
    )
    write(a / "remotes.json", "[]")
    write(a / "summary.json", '{"failed":2}')
    out_a = tmp / "outA" / "ws"
    code, out, err = run([str(EXE), "--convert-native", str(a), str(out_a), "A"])
    sources = sorted(p.name for p in (a / "sources").glob("*.luau"))
    statuses = [
        json.loads(line).get("status")
        for line in (a / "manifest.partial.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    results.append(
        {
            "id": "A_two_tovek",
            "code": code,
            "detail": err or out,
            "sources": sources,
            "statuses": statuses,
        }
    )

    # B: false positive detect
    b = tmp / "false-pos"
    (b / "sources").mkdir(parents=True)
    write(b / "summary.json", '{"x":1}')
    code, out, err = run([str(EXE), "--inspect", str(b)])
    results.append({"id": "B_false_positive", "code": code, "detail": err or out})

    # C: manifest_to_rojo on native manifest.json
    out_c = tmp / "outC" / "ws"
    code, out, err = run([str(M2R), str(a / "manifest.json"), str(out_c), "C"])
    results.append({"id": "C_m2r_native_manifest", "code": code, "detail": err or out})

    # D: missing tovek
    d = tmp / "no-tovek"
    shutil.copytree(a, d)
    write(
        d / "manifest.partial.jsonl",
        json.dumps(
            {
                "index": 1,
                "name": "A",
                "className": "ModuleScript",
                "robloxPath": "ReplicatedStorage.A",
                "pathSegments": ["ReplicatedStorage", "A"],
                "bytecodeHash": "a",
                "status": "failed",
                "bytecodeFile": "bytecode/a.bin",
                "bytecodeRobloxEncoded": False,
                "decompiler": "none",
                "error": "x",
            }
        )
        + "\n",
    )
    for path in (d / "sources").glob("*.luau"):
        path.unlink()
    write(d / "potassium-rojo-tui.json", json.dumps({"tovekPath": "C:/missing/tovek.cmd"}))
    env = os.environ.copy()
    env.pop("POTASSIUM_TOVEK", None)
    out_d = tmp / "outD" / "ws"
    code, out, err = run(
        [str(EXE), "--convert-native", str(d), str(out_d), "D"],
        env=env,
    )
    results.append(
        {
            "id": "D_missing_tovek",
            "code": code,
            "detail": err or out,
            "stdout": out,
        }
    )

    # E: remote/script collision
    e = tmp / "collide"
    (e / "sources").mkdir(parents=True)
    write(e / "sources/h.luau", "return 1\n")
    write(
        e / "manifest.partial.jsonl",
        json.dumps(
            {
                "index": 1,
                "name": "Same",
                "className": "ModuleScript",
                "robloxPath": "ReplicatedStorage.Same",
                "pathSegments": ["ReplicatedStorage", "Same"],
                "bytecodeHash": "h",
                "sourceFile": "sources/h.luau",
                "status": "decompiled",
                "decompiler": "potassium-native",
            }
        )
        + "\n",
    )
    write(
        e / "remotes.json",
        json.dumps(
            [
                {
                    "name": "Same",
                    "className": "RemoteEvent",
                    "robloxPath": "ReplicatedStorage.Same",
                    "pathSegments": ["ReplicatedStorage", "Same"],
                }
            ]
        ),
    )
    write(
        e / "manifest.json",
        json.dumps(
            {
                "schemaVersion": 2,
                "format": "potassium-native-export",
                "formatVersion": 1,
                "placeId": 1,
            }
        ),
    )
    write(e / "summary.json", "{}")
    out_e = tmp / "outE" / "ws"
    code, out, err = run([str(EXE), "--convert-native", str(e), str(out_e), "E"])
    nodes = []
    manifest_path = out_e / "studio-import-manifest.json"
    if manifest_path.is_file():
        nodes = [
            {
                "name": node["name"],
                "className": node["className"],
                "status": node.get("status"),
            }
            for node in json.loads(manifest_path.read_text(encoding="utf-8")).get("nodes", [])
        ]
    results.append(
        {"id": "E_collision", "code": code, "detail": err or out, "nodes": nodes}
    )

    # F: UTF-8 BOM
    f = tmp / "bom"
    (f / "sources").mkdir(parents=True)
    write(f / "sources/x.luau", "return 0\n")
    line = json.dumps(
        {
            "index": 1,
            "name": "X",
            "className": "ModuleScript",
            "robloxPath": "ReplicatedStorage.X",
            "pathSegments": ["ReplicatedStorage", "X"],
            "bytecodeHash": "x",
            "sourceFile": "sources/x.luau",
            "status": "decompiled",
            "decompiler": "potassium-native",
        }
    )
    (f / "manifest.partial.jsonl").write_bytes(b"\xef\xbb\xbf" + (line + "\n").encode("utf-8"))
    write(
        f / "manifest.json",
        json.dumps(
            {
                "schemaVersion": 2,
                "format": "potassium-native-export",
                "formatVersion": 1,
                "placeId": 1,
            }
        ),
    )
    write(f / "remotes.json", "[]")
    write(f / "summary.json", "{}")
    out_f = tmp / "outF" / "ws"
    code, out, err = run([str(EXE), "--convert-native", str(f), str(out_f), "F"])
    results.append({"id": "F_utf8_bom", "code": code, "detail": err or out})

    print(json.dumps({"tmp": str(tmp), "results": results}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
