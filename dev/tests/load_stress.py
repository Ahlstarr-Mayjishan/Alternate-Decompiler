"""Bounded broad-tree and shared-source load checks. Never reads user place files.

The report records measured values rather than treating wall-clock time alone as
a performance promise. Run on Windows with the release executable.
"""
import argparse
import ctypes
from ctypes import wintypes
import hashlib
import json
import statistics
import subprocess
import tempfile
import time
from pathlib import Path
from binary_strings import packet as binary_string_packet
from binary_parents import packet as binary_parent_packet, CASES as binary_parent_cases


class ProcessMemory(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
        (name, ctypes.c_size_t) for name in (
            "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
            "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage",
            "PagefileUsage", "PeakPagefileUsage")]


def run_measured(command, timeout=90, success=True):
    started = time.perf_counter()
    # Files prevent a verbose child from filling a pipe while memory is sampled.
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        process = subprocess.Popen([str(v) for v in command], stdout=stdout, stderr=stderr)
        peak = 0
        query = ctypes.WinDLL("psapi", use_last_error=True).GetProcessMemoryInfo
        query.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessMemory), wintypes.DWORD]
        try:
            while process.poll() is None:
                info = ProcessMemory(); info.cb = ctypes.sizeof(info)
                if query(int(process._handle), ctypes.byref(info), info.cb):
                    peak = max(peak, info.PeakWorkingSetSize)
                if time.perf_counter() - started > timeout:
                    raise TimeoutError(f"Load scenario exceeded {timeout}s")
                time.sleep(.002)
        finally:
            if process.poll() is None:
                process.kill(); process.wait()
        stdout.seek(0); stderr.seek(0)
        out = stdout.read().decode("utf-8", "replace")
        err = stderr.read().decode("utf-8", "replace")
    assert (process.returncode == 0) == success, (process.returncode, out, err)
    return {"seconds": round(time.perf_counter() - started, 4),
            "sampled_peak_working_set_mib": round(peak / 2**20, 3),
            "exit_code": process.returncode, "stdout": out, "stderr": err}


def bundle(count, source="return 42", scripts=0):
    nodes = [{"id": "root", "name": "ReplicatedStorage", "className": "ReplicatedStorage", "parentId": None}]
    for i in range(count):
        cls = "ModuleScript" if i < scripts else ("RemoteEvent" if i % 9 == 0 else "Folder")
        node = {"id": f"n{i}", "name": "Tên trùng α CON" if i % 2 else "Same name", "className": cls, "parentId": "root"}
        if cls == "ModuleScript": node["sourceId"] = "shared"
        nodes.append(node)
    return {"format": "potassium-ahl", "formatVersion": 1, "schemaVersion": 2,
            "hierarchyFormat": "potassium-nodes-v2", "nodes": nodes,
            "sources": [{"id": "shared", "source": source}] if scripts else []}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--large-nodes", type=int, default=20000)
    parser.add_argument("--convert-nodes", type=int, default=4000)
    args = parser.parse_args()
    exe = args.bin_dir.resolve() / "potassium-rojo-tui.exe"
    report = {"environment": "Windows release executable; generated inputs only", "scenarios": {}, "checks": []}
    with tempfile.TemporaryDirectory(prefix="ahl-load-") as directory:
        root = Path(directory)
        medians = []
        for count in (max(1000, args.large_nodes // 5), args.large_nodes):
            input_file = root / f"broad{count}.ahl"
            value = bundle(count)
            input_file.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
            measurements = [run_measured([exe, "--inspect", input_file]) for _ in range(3)]
            median = statistics.median(m["seconds"] for m in measurements); medians.append(median)
            report["scenarios"][f"inspect_{count}"] = {"node_count": len(value["nodes"]), "median_seconds": median, "runs": measurements}
        # This broad-tree guard detects superlinear decoding/validation regressions.
        # A generous 12x allowance avoids turning filesystem jitter into false failure.
        ratio = medians[1] / max(medians[0], .01)
        report["broad_inspection_time_ratio"] = round(ratio, 3)
        assert ratio < 12, f"5x input took {ratio:.1f}x time; investigate superlinear regression"
        report["checks"].append("5x broad input remains below 12x median inspection time")

        parent_medians=[]
        for count in (2000,10000):
            input_file=root/f'binary-parents-{count}.rbxl'
            input_file.write_bytes(binary_parent_packet(count,[(list(range(1,count+1)),[-1]+[1]*(count-1))]))
            results=[run_measured([exe,'--inspect',input_file]) for _ in range(3)]
            assert all(f'{count} nodes, {count} scripts' in r['stdout'] and r['sampled_peak_working_set_mib']<256 for r in results),results
            median=statistics.median(r['seconds'] for r in results);parent_medians.append(median)
            report['scenarios'][f'binary_parent_graph_{count}']={'nodes_verified':count,'median_seconds':median,'runs':results}
        report['binary_parent_graph_time_ratio']=round(parent_medians[1]/max(parent_medians[0],.01),3)
        assert report['binary_parent_graph_time_ratio']<12
        report['checks'].append('5x valid binary parent graph keeps every node/source count below 12x median time; sampled peak below 256 MiB')
        bad_parent=root/'max-parent-count.rbxl';bad_parent.write_bytes(binary_parent_cases['max-parent-count'])
        for executable in (exe,args.bin_dir.resolve()/'manifest_to_rojo.exe'):
            destination=root/(executable.stem+'-parent-count-out')
            command=[executable,'--convert',bad_parent,destination] if executable==exe else [executable,bad_parent,destination]
            for action,command in [('preview',[executable,'--inspect',bad_parent]),('conversion',command)]:
                result=run_measured(command,timeout=5,success=False)
                assert result['exit_code']!=101 and result['sampled_peak_working_set_mib']<40 and not destination.exists(),result
                report['scenarios'][f'parent_count_{executable.stem}_{action}']=result|{'declared_entries':0xffffffff,'input_bytes':bad_parent.stat().st_size}
        report['checks'].append('Tiny PRNT count claim rejects below 40 MiB in both binaries/actions, without panic or output; tested only after guard')

        large_source = "-- shared source\n" + "x" * (2 * 2**20)
        input_file = root / "shared.ahl"
        value = bundle(2000, large_source, 256)
        input_file.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        measurement = run_measured([exe, "--inspect", input_file])
        report["scenarios"]["shared_source"] = measurement | {"references": 256, "unique_source_bytes": len(large_source.encode())}
        assert measurement["sampled_peak_working_set_mib"] < 180, "Shared AHL source appears to be copied for each script"
        report["checks"].append("256 scripts share one 2 MiB source with peak working set below 180 MiB")

        value = bundle(args.convert_nodes, "return 'Unicode α'", 192)
        input_file = root / "convert.ahl"; output = root / "workspace"
        input_file.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        measurement = run_measured([exe, "--convert", input_file, output])
        metadata = json.loads((output / "studio-import-manifest.json").read_text(encoding="utf-8"))
        expected = {n["id"]: (n["parentId"], n["name"], n["className"]) for n in value["nodes"]}
        actual = {n["id"]: (n["parentId"], n["name"], n["className"]) for n in metadata["nodes"]}
        assert actual == expected, "Large workspace lost or changed identity/ancestry"
        wanted = hashlib.sha256(value["sources"][0]["source"].encode()).digest()
        actual_source_nodes = [n for n in metadata["nodes"] if n["className"] == "ModuleScript"]
        assert len(actual_source_nodes) == 192
        assert all(hashlib.sha256((output / n["rojoFile"]).read_bytes()).digest() == wanted for n in actual_source_nodes)
        assert not list(root.glob(".potassium-stage-*")), "Successful export left staging files"
        report["scenarios"]["large_conversion"] = measurement | {"node_count": len(value["nodes"]), "sources_verified": len(actual_source_nodes)}
        report["checks"].append("Large conversion preserves every node and all shared source bytes, publishes once, no staging residue")

        cli = args.bin_dir.resolve() / "manifest_to_rojo.exe"
        # Different relative spellings of one physical path must not retain
        # one source buffer per node. This input/output is bounded to 64 MiB.
        alias_source = b"x" * 2**20
        (root / "aliases.luau").write_bytes(alias_source)
        aliases = root / "aliases.json"
        aliases.write_text(json.dumps(dict(schemaVersion=2, hierarchyFormat="potassium-nodes-v2", placeId=1,
            nodes=[dict(id=str(i), name=f"Module {i}", className="ModuleScript", sourceFile="./"*i+"aliases.luau") for i in range(64)])), encoding="utf-8")
        for label, command, destination in [
            ("manifest_alias_preview", [cli, "--inspect", aliases], None),
            ("manifest_alias_conversion", [cli, aliases, root / "aliases-out"], root / "aliases-out"),
        ]:
            result = run_measured(command)
            assert result["sampled_peak_working_set_mib"] < 40, "Relative source aliases duplicated retained buffers"
            if destination:
                actual = json.loads((destination / "studio-import-manifest.json").read_text(encoding="utf-8"))["nodes"]
                assert len(actual) == 64
                wanted = hashlib.sha256(alias_source).digest()
                assert all(hashlib.sha256((destination / n["rojoFile"]).read_bytes()).digest() == wanted for n in actual)
                assert {n["sourceFile"] for n in actual} == {"./"*i+"aliases.luau" for i in range(64)}
                result["sources_verified"] = 64
            report["scenarios"][label] = result | {"references": 64, "unique_source_bytes": len(alias_source)}
        report["checks"].append("64 manifest relative aliases share a 1 MiB source below 40 MiB peak; all identities and source bytes preserved")

        # Size rejection must precede decoding/allocation on both preview and
        # converter paths. A regular oversized file is intentionally malformed;
        # returning a parser/UTF-8 error would prove it was read too early.
        oversized = root / "oversized.json"
        with oversized.open("wb") as stream:
            stream.write(b'{"schemaVersion":2,"hierarchyFormat":"potassium-nodes-v2","placeId":1,"nodes":[]}')
            stream.truncate(512 * 2**20 + 1)
        cli = args.bin_dir.resolve() / "manifest_to_rojo.exe"
        cases = [
            ("manifest_preview", [exe, "--inspect", oversized], None),
            ("manifest_conversion", [cli, oversized, root / "oversized-out"], root / "oversized-out"),
        ]
        for label, command, destination in cases:
            result = run_measured(command, timeout=5, success=False)
            assert "512 MiB limit" in result["stderr"], result
            assert result["sampled_peak_working_set_mib"] < 256, "Oversized manifest was buffered before rejection"
            assert destination is None or not destination.exists()
            report["scenarios"][label] = result
        oversized.rename(root / "oversized.ahl")
        result = run_measured([exe, "--inspect", root / "oversized.ahl"], timeout=5, success=False)
        assert "512 MiB limit" in result["stderr"], result
        report["scenarios"]["ahl_size_reference"] = result
        (root / "oversized.ahl").rename(root / "source.luau")
        small = root / "small.json"
        small.write_text(json.dumps(dict(schemaVersion=2, hierarchyFormat="potassium-nodes-v2", placeId=1,
                                        nodes=[dict(id="s", name="QA", className="Script", sourceFile="source.luau")])), encoding="utf-8")
        for label, command, destination in [
            ("source_preview", [exe, "--inspect", small], None),
            ("source_conversion", [cli, small, root / "source-out"], root / "source-out"),
        ]:
            result = run_measured(command, timeout=5, success=False)
            assert "512 MiB limit" in result["stderr"], result
            assert result["sampled_peak_working_set_mib"] < 256, "Oversized source was buffered before rejection"
            assert destination is None or not destination.exists()
            report["scenarios"][label] = result
        # Reuse the oversize fixture's disk allocation. Each source is below
        # the per-file cap but their sum exceeds the total by two bytes. Invalid
        # UTF-8 prefixes prove metadata preflight precedes reading either source.
        for name in ("source.luau", "second.luau"):
            with (root / name).open("wb") as stream:
                stream.write(b"\xff")
                stream.truncate(256 * 2**20 + 1)
        total = root / "total.json"
        total.write_text(json.dumps(dict(schemaVersion=2, hierarchyFormat="potassium-nodes-v2", placeId=1,
            nodes=[dict(id=str(i), name=name, className="ModuleScript", sourceFile=name)
                   for i, name in enumerate(("source.luau", "second.luau"))])), encoding="utf-8")
        for label, command, destination in [
            ("manifest_total_preview", [cli, "--inspect", total], None),
            ("manifest_total_conversion", [cli, total, root / "total-out"], root / "total-out"),
        ]:
            result = run_measured(command, timeout=5, success=False)
            assert "512 MiB total source limit" in result["stderr"], result
            assert "second.luau" in result["stderr"], result
            assert result["sampled_peak_working_set_mib"] < 40, "Source prefix was buffered before total budget rejection"
            assert destination is None or not destination.exists()
            report["scenarios"][label] = result | {"source_files": 2, "total_source_bytes": 512 * 2**20 + 2}
        report["checks"].append("Manifest sources exceeding 512 MiB in total reject during metadata preflight, below 40 MiB peak, without output")
        # Real string content stays byte-exact after incremental reading.
        source = ("return 'Mẹ α'\r\n-- " + "x" * (2 * 2**20)).encode("utf-8")
        input_file = root / "binary-large-source.rbxl"
        input_file.write_bytes(binary_string_packet("source", False, name_bytes="Tên α".encode(), source_bytes=source))
        for executable in (exe, cli):
            preview = run_measured([executable, "--inspect", input_file], timeout=8)
            destination = root / (executable.stem + "-binary-source-out")
            command = [executable, "--convert", input_file, destination] if executable == exe else [executable, input_file, destination]
            result = run_measured(command, timeout=8)
            manifest = json.loads((destination / "studio-import-manifest.json").read_text(encoding="utf-8"))
            node = manifest["nodes"][0]
            assert node["name"] == "Tên α" and (destination / node["rojoFile"]).read_bytes() == source
            assert result["sampled_peak_working_set_mib"] < 100, result
            report["scenarios"]["binary_source_" + executable.stem] = {"preview": preview, "conversion": result, "source_bytes_verified": len(source)}
        report["checks"].append("2 MiB binary sources preserve Unicode name, CRLF and exact source bytes in both converters, below 100 MiB sampled peak")
        # Tiny inputs may claim a 4 GiB string; incremental reads must use actual bytes.
        for case in ("source", "metadata"):
            input_file = root / (case + "-string.rbxl")
            input_file.write_bytes(binary_string_packet(case, claim=0xffffffff))
            for executable in (exe, cli):
                destination = root / (case + executable.stem + "-string-out")
                conversion = [executable, "--convert", input_file, destination] if executable == exe else [executable, input_file, destination]
                for action, command in (("preview", [executable, "--inspect", input_file]), ("conversion", conversion)):
                    result = run_measured(command, timeout=5, success=False)
                    assert result["exit_code"] != 101 and "truncated" in result["stderr"], result
                    assert result["sampled_peak_working_set_mib"] < 40 and not destination.exists(), result
                    report["scenarios"][case + "_string_" + executable.stem + "_" + action] = result | {"declared_bytes": 0xffffffff, "input_bytes": input_file.stat().st_size}
        report["checks"].append("Tiny binary inputs claiming 4 GiB internal strings reject below 40 MiB sampled peak, without output")
        assert not list(root.glob(".potassium-stage-*"))
        report["checks"].append("Oversized manifest/source preview and conversion reject before buffering; no output or staging residue")
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("PASS: broad hierarchy scaling, shared-source memory, large conversion fidelity and early resource limits")


if __name__ == "__main__": main()
