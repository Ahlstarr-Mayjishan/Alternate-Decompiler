"""One-off, read-only: functions the 1117ee9 scorer called exact and the current one does not.

Prints, per decompiler, each such function with the first flow differences and both
source snippets, so each can be judged as a real difference or a false alarm.
Usage: python a1_inspect.py OLD_RT.py BENCH_DIR BIN LUAU_COMPILE CORPUS...
"""
import difflib
import importlib.util
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import luau_roundtrip as rt  # noqa: E402


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


old = load("old_rt", sys.argv[1])
bench_dir, bin_dir, compiler = Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]).resolve()
bench = load("decompiler_bench", bench_dir / "decompiler_bench.py")
tools, _ = bench.load_tools(bench_dir / "decompilers.json", bin_dir, {"tovek", "fission"})
work = Path(tempfile.mkdtemp(prefix="a1_"))


def snippet(text, line, n=7):
    rows = text.splitlines()
    if not line:
        return "    (no line)"
    lo = max(0, line - 1)
    return "\n".join(f"    {lo + i + 1:4} | {r}" for i, r in enumerate(rows[lo:lo + n]))


kinds = Counter()
shown = 0
for d in map(Path, sys.argv[5:]):
    for src in sorted(d.glob("*.luau")):
        for o in (1, 2):
            proc = subprocess.run([str(compiler), "--binary", f"-O{o}", "-g1", str(src)], capture_output=True)
            if proc.returncode or not proc.stdout or proc.stdout[0] == 0:
                continue
            stem = f"{d.name}__O{o}__{src.stem}"
            bc = work / f"{stem}.bin"
            bc.write_bytes(proc.stdout)
            orig_n, orig_o = rt.parse(proc.stdout), old.parse(proc.stdout)
            for tool in tools:
                out = work / f"{stem}.{tool.name}.luau"
                if not bench.run_tool(tool, bc, out, 10).produced or not out.exists():
                    continue
                text = out.read_bytes()
                cand_n, res_n = rt.recompiled(orig_n, compiler, text)
                _, res_o = old.recompiled(orig_o, compiler, text)
                if not res_n or not res_o:
                    continue
                new_by = {f["index"]: f for f in res_n["functions"]}
                for f in res_o["functions"]:
                    g = new_by.get(f["index"])
                    if f["score"] < 1.0 or g is None or g["score"] >= 1.0:
                        continue
                    op = orig_n.protos[f["index"]]
                    cp = cand_n.protos[g["candidateIndex"]] if g.get("candidateIndex") is not None else None
                    diffs = []
                    if cp is not None:
                        sm = difflib.SequenceMatcher(a=op.flow, b=cp.flow, autojunk=False)
                        diffs = [(op.flow[i1:i2], cp.flow[j1:j2]) for t, i1, i2, j1, j2 in sm.get_opcodes() if t != "equal"]
                    key = " | ".join(f"{a} -> {b}" for a, b in diffs[:2])
                    kinds[tool.name] += 1
                    shown += 1
                    print(f"### {shown}. {stem} #{f['index']} ({tool.name}) new score {g['score']} reason {g.get('reason')}")
                    for a, b in diffs[:4]:
                        print(f"  orig {a}\n  cand {b}")
                    print("  original source:")
                    print(snippet(src.read_text("utf-8", "replace"), op.line))
                    print(f"  {tool.name} source:")
                    print(snippet(text.decode("utf-8", "replace"), g.get("candidateLine")))
print("lost exact by decompiler:", dict(kinds), "total", shown)
