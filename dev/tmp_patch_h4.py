from pathlib import Path

p = Path(r"D:\Roblox Site\Scripting\Potassium Rojo TUI\dev\src\native_export.rs")
text = p.read_text(encoding="utf-8")
start = text.find(
    "                if is_leaf\n                    && let Some(wanted) = leaf_class"
)
if start < 0:
    raise SystemExit("block start missing")
end = text.find("                parent = Some(existing);\n                continue;", start)
if end < 0:
    raise SystemExit("block end missing")

us = "\u001f"
new = (
    "                if is_leaf && let Some(wanted) = leaf_class {\n"
    "                    let existing_class = nodes\n"
    "                        .iter()\n"
    "                        .find(|n| n.id == existing)\n"
    "                        .map(|n| n.class_name.clone())\n"
    "                        .unwrap_or_default();\n"
    "                    let existing_script = is_script_class(&existing_class);\n"
    "                    let wanted_script = is_script_class(wanted);\n"
    "                    if !existing_script && wanted_script {\n"
    "                        // Prefer script when a remote/folder already claimed the path.\n"
    "                        if let Some(node) = nodes.iter_mut().find(|n| n.id == existing) {\n"
    "                            node.class_name = wanted.to_owned();\n"
    "                            if let Some(name) = leaf_name {\n"
    "                                node.name = name.to_owned();\n"
    "                            }\n"
    "                        }\n"
    "                    } else if existing_script && !wanted_script {\n"
    "                        // Keep script; place colliding remote as a same-parent sibling.\n"
    "                        let sibling_name = format!(\n"
    '                            "{}_{}",\n'
    "                            leaf_name.unwrap_or(part),\n"
    "                            sanitize_component(wanted)\n"
    "                        );\n"
    f"                        let sibling_key = match key.rsplit_once('{us}') {{\n"
    f'                            Some((prefix, _)) => format!("{{prefix}}{us}{{sibling_name}}"),\n'
    "                            None => sibling_name.clone(),\n"
    "                        };\n"
    "                        if let Some(existing_sibling) = id_by_path.get(&sibling_key) {\n"
    "                            parent = Some(existing_sibling.clone());\n"
    "                            continue;\n"
    "                        }\n"
    '                        let id = format!("n{}", nodes.len());\n'
    "                        nodes.push(Node {\n"
    "                            id: id.clone(),\n"
    "                            parent_id: parent.clone(),\n"
    "                            name: sibling_name.clone(),\n"
    "                            class_name: wanted.to_owned(),\n"
    "                            source_file: None,\n"
    "                            status: None,\n"
    "                            error: None,\n"
    "                        });\n"
    "                        id_by_path.insert(sibling_key, id.clone());\n"
    "                        parent = Some(id);\n"
    "                        continue;\n"
    "                    }\n"
    "                }\n"
)
text = text[:start] + new + text[end:]
p.write_text(text, encoding="utf-8", newline="\n")
print("h4 block patched")
