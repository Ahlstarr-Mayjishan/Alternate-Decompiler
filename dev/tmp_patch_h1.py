from pathlib import Path

p = Path(r"D:\Roblox Site\Scripting\Potassium Rojo TUI\dev\src\native_export.rs")
text = p.read_text(encoding="utf-8")
needle = '        let label = "tovek";\n'
if needle not in text:
    raise SystemExit("needle missing")
text = text.replace(
    needle,
    '        let label = format!("tovek-{tovek_attempt}-{}", sanitize_component(&cache_key));\n',
    1,
)
text = text.replace(
    "// Keep shared label for pre-test so H1 can be confirmed by logs.\n",
    "// Unique per-attempt label: process::run uses create_new on `{label}.stdout.log`.\n",
    1,
)
text = text.replace(
    "                &log_dir,\n                label,\n            )",
    "                &log_dir,\n                &label,\n            )",
    1,
)
old_h2 = '                    "stdoutBytes": result.stdout.len(),\n                }),'
new_h2 = '                    "stdoutBytes": result.stdout.len(),\n                    "label": label,\n                }),'
if old_h2 not in text:
    raise SystemExit("h2 block missing")
text = text.replace(old_h2, new_h2, 1)
text = text.replace(
    "            let _ = (&command, &source_path, label);",
    "            let _ = (&command, &source_path, &label);",
    1,
)
p.write_text(text, encoding="utf-8", newline="\n")
print("patched ok")
print("label lines:", [line for line in text.splitlines() if "let label =" in line])
