from pathlib import Path

p = Path(r"D:\Roblox Site\Scripting\Potassium Rojo TUI\dev\src\lib.rs")
t = p.read_text(encoding="utf-8")
old = """    if import::supported(path) {
        return Ok(import::read_with_cancel(path, cancel)?.summary.text());
    }
    Ok(inspect_manifest_with_cancel(path, cancel)?.0)
}"""
new = """    if import::supported(path) {
        return Ok(import::read_with_cancel(path, cancel)?.summary.text());
    }
    if path.is_dir() {
        return Err(
            "Not a Potassium native export folder (need manifest.partial.jsonl or native manifest.json)"
                .into(),
        );
    }
    Ok(inspect_manifest_with_cancel(path, cancel)?.0)
}"""
if old not in t:
    raise SystemExit("inspect block missing")
p.write_text(t.replace(old, new, 1), encoding="utf-8", newline="\n")
print("inspect patched")
