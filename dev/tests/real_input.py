"""Independent XML inventory -> native converter -> Rojo roundtrip, no code execution."""
import argparse
import collections
import hashlib
import json
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from load_stress import run_measured

TARGETS = {"Script", "LocalScript", "ModuleScript", "RemoteEvent", "RemoteFunction", "UnreliableRemoteEvent"}
SCRIPTS = {"Script", "LocalScript", "ModuleScript"}
MISSING_SOURCE_SHA256 = hashlib.sha256(b"-- Source unavailable in export.\n").hexdigest()


def inventory(path):
    nodes = []; stack = []; source_bytes = 0
    for event, element in ET.iterparse(path, events=("start", "end")):
        if event == "start" and element.tag == "Item":
            node = {"id": len(nodes), "parentId": stack[-1]["id"] if stack else None,
                    "className": element.attrib["class"], "name": element.attrib["class"]}
            nodes.append(node); stack.append(node)
        elif event == "end" and element.tag == "Properties" and stack:
            node = stack[-1]
            for prop in element:
                name = prop.attrib.get("name")
                if name == "Name": node["name"] = prop.text or ""
                elif name == "Source":
                    content = (prop.text or "").encode("utf-8")
                    node["source_sha256"] = hashlib.sha256(content).hexdigest(); source_bytes += len(content)
                elif name in ("Disabled", "RunContext"): node[name] = prop.text
            element.clear()
        elif event == "end" and element.tag == "Item": stack.pop(); element.clear()
    keep = set()
    for node in nodes:
        if node["className"] in TARGETS:
            current = node["id"]
            while current is not None and current not in keep:
                keep.add(current); current = nodes[current]["parentId"]
    return {"total_scene_instances": len(nodes), "nodes": [n for n in nodes if n["id"] in keep], "source_bytes": source_bytes}


def identities(nodes):
    index = {node["id"]: node for node in nodes}; cache = {}
    def identity(node):
        key = node["id"]
        if key not in cache:
            parent = node.get("parentId")
            cache[key] = (identity(index[parent]) if parent is not None else ()) + ((node["name"], node["className"]),)
        return cache[key]
    return identity


def studio_nodes(nodes):
    """Independent expected policy: only the observed engine service is archived."""
    return [dict(n, className='Folder') if n['className'] in ('RobloxReplicatedStorage','Player','PlayerGui') else n for n in nodes]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--rojo", required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    original = args.input.resolve(); started = time.monotonic()
    with original.open("rb") as stream: before = hashlib.file_digest(stream, "sha256").hexdigest()
    expected = inventory(original); expected_id = identities(expected["nodes"])
    expected_paths = collections.Counter(expected_id(n) for n in expected["nodes"])
    expected_sources = collections.Counter((expected_id(n), n["source_sha256"]) for n in expected["nodes"] if "source_sha256" in n)
    missing_sources = collections.Counter((expected_id(n), MISSING_SOURCE_SHA256) for n in expected["nodes"]
                                         if n["className"] in SCRIPTS and "source_sha256" not in n)
    expected_workspace_sources = expected_sources + missing_sources
    report = {"input": str(original), "input_bytes": original.stat().st_size, "input_sha256": before,
              "total_scene_instances": expected["total_scene_instances"], "retained_nodes": len(expected["nodes"]),
              "classes": dict(collections.Counter(n["className"] for n in expected["nodes"])), "source_bytes": expected["source_bytes"]}
    with tempfile.TemporaryDirectory(prefix="ahl-real-") as folder:
        root = Path(folder); destination = root / "out"
        report["conversion"] = run_measured([args.bin_dir / "potassium-rojo-tui.exe", "--convert", original, destination, "Real input QA"], timeout=240)
        actual = json.loads((destination / "studio-import-manifest.json").read_text(encoding="utf-8"))["nodes"]
        actual_id = identities(actual)
        assert collections.Counter(actual_id(n) for n in actual) == expected_paths, "Input/output hierarchy mismatch"
        manifest = json.loads((destination / "studio-import-manifest.json").read_text(encoding="utf-8"))
        expected_archives = [dict(id=n['id'], originalClassName=n['className'], studioClassName='Folder', mode='editable-archive')
                             for n in actual if n['className'] in ('RobloxReplicatedStorage','Player','PlayerGui')]
        assert manifest.get('studioCompatibility', []) == expected_archives
        assert all(n.get('studioClassName', n['className']) == ('Folder' if n['className'] in ('RobloxReplicatedStorage','Player','PlayerGui') else n['className']) for n in actual)
        actual_sources = collections.Counter()
        for node in actual:
            if node.get("rojoFile"):
                with (destination / node["rojoFile"]).open("rb") as stream:
                    actual_sources[(actual_id(node), hashlib.file_digest(stream, "sha256").hexdigest())] += 1
        assert actual_sources == expected_workspace_sources, "Input/output source hash or unavailable-source placeholder mismatch"
        rebuilt = root / "rebuilt.rbxlx"
        report["rojo_build"] = run_measured([args.rojo, "build", destination, "-o", rebuilt], timeout=240)
        roundtrip = inventory(rebuilt)["nodes"]; rebuilt_id = identities(roundtrip)
        studio_expected = studio_nodes(expected['nodes']); studio_id = identities(studio_expected)
        assert collections.Counter(rebuilt_id(n) for n in roundtrip) == collections.Counter(studio_id(n) for n in studio_expected), "Rojo roundtrip hierarchy mismatch"
        studio_sources = collections.Counter((studio_id(n), n.get('source_sha256', MISSING_SOURCE_SHA256)) for n in studio_expected if n['className'] in SCRIPTS)
        assert collections.Counter((rebuilt_id(n), n["source_sha256"]) for n in roundtrip if "source_sha256" in n) == studio_sources, "Rojo source hash mismatch"
        for prop in ("Disabled", "RunContext"):
            wanted = collections.Counter((studio_id(n), n[prop]) for n in studio_expected if prop in n)
            got = collections.Counter((rebuilt_id(n), n[prop]) for n in roundtrip if prop in n)
            assert not wanted - got, f"{prop} changed in Rojo roundtrip"
    with original.open("rb") as stream: after = hashlib.file_digest(stream, "sha256").hexdigest()
    assert after == before, "Original input changed"
    report.update(passed=True, source_hash_mismatches=0, hierarchy_mismatches=0,
                  archived_engine_containers=len(expected_archives),
                  script_sources_verified=sum(expected_sources.values()), missing_sources_verified=sum(missing_sources.values()), original_input_unchanged=True,
                  total_seconds=round(time.monotonic() - started, 3))
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"PASS: real input, {len(expected['nodes'])} exact nodes, {sum(expected_sources.values())} exact sources, real Rojo roundtrip")


if __name__ == "__main__": main()
