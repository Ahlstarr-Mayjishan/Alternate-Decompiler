//! Zero-config universal MCP & AI Agent auto-provisioning for converted Roblox workspaces.
//!
//! Writes/merges standard project-local MCP configurations for all major AI coding agents:
//! - `.mcp.json`          (Claude Code, Antigravity, OpenCode, Windsurf, generic MCP clients)
//! - `.cursor/mcp.json`   (Cursor IDE)
//! - `.vscode/mcp.json`   (VS Code, GitHub Copilot, Cline)
//! - `.roo/mcp.json`      (Roo Code)
//! - `AGENTS.md`          (Universal agent instructions: Codex, Antigravity, Cursor, Copilot, OpenCode)
//! - `CLAUDE.md`          (Claude Code auto-instructions)
//!
//! Safety guarantees:
//! - Existing user-defined MCP servers in any JSON file are preserved; only `"roblox-game-ref"` is updated.
//! - Existing hand-authored `AGENTS.md` / `CLAUDE.md` files without our ownership marker are never overwritten.
//! - Symlinks / NTFS reparse points are never followed when writing.

use serde_json::{Map, Value, json};
use std::{
    fs,
    os::windows::fs::MetadataExt,
    path::{Path, PathBuf},
};

const SERVER_NAME: &str = "roblox-game-ref";
const AUTO_MARKER: &str = "<!-- potassium-rojo-tui:auto-agent-guide -->";

#[derive(Debug, Clone)]
pub struct ProvisionReport {
    pub exe_path: String,
    pub workspace_path: String,
    pub written_files: Vec<String>,
}

/// Convert a Windows path into a clean forward-slash absolute path with no `\\?\` verbatim prefix.
pub fn normalize_portable_path(path: &Path) -> String {
    let resolved = path.canonicalize().unwrap_or_else(|_| path.to_path_buf());
    let raw = resolved.to_string_lossy();
    let stripped = raw
        .strip_prefix(r"\\?\UNC\")
        .map(|rest| format!("//{rest}"))
        .or_else(|| raw.strip_prefix(r"\\?\").map(str::to_owned))
        .unwrap_or_else(|| raw.into_owned());
    stripped.replace('\\', "/")
}

fn ensure_not_reparse(path: &Path) -> Result<(), String> {
    if let Ok(meta) = fs::symlink_metadata(path)
        && (meta.file_type().is_symlink() || meta.file_attributes() & 0x400 != 0)
    {
        return Err(format!(
            "Refusing to write through symlink or junction: {}",
            path.display()
        ));
    }
    Ok(())
}

fn ensure_safe_dir(dir: &Path) -> Result<(), String> {
    if dir.exists() {
        ensure_not_reparse(dir)?;
        if !dir.is_dir() {
            return Err(format!("Expected directory, found file: {}", dir.display()));
        }
    } else {
        fs::create_dir_all(dir)
            .map_err(|e| format!("Cannot create directory {}: {e}", dir.display()))?;
    }
    Ok(())
}

fn upsert_mcp_json(path: &Path, root_key: &str, entry: Value) -> Result<bool, String> {
    if let Some(parent) = path.parent() {
        ensure_safe_dir(parent)?;
    }
    ensure_not_reparse(path)?;

    let mut root_obj: Map<String, Value> = if path.is_file() {
        let raw =
            fs::read_to_string(path).map_err(|e| format!("Cannot read {}: {e}", path.display()))?;
        match serde_json::from_str::<Value>(&raw) {
            Ok(Value::Object(map)) => map,
            _ => return Ok(false), // Don't clobber malformed/custom user JSON
        }
    } else {
        Map::new()
    };

    let servers_val = root_obj
        .entry(root_key.to_owned())
        .or_insert_with(|| Value::Object(Map::new()));
    let Some(servers_map) = servers_val.as_object_mut() else {
        return Ok(false);
    };
    servers_map.insert(SERVER_NAME.to_owned(), entry);

    let serialized = serde_json::to_string_pretty(&Value::Object(root_obj))
        .map_err(|e| format!("JSON serialize error: {e}"))?
        + "\n";
    fs::write(path, serialized.as_bytes())
        .map_err(|e| format!("Cannot write {}: {e}", path.display()))?;
    Ok(true)
}

fn write_owned_markdown(path: &Path, content: &str) -> Result<bool, String> {
    ensure_not_reparse(path)?;
    if path.is_file() {
        let existing = fs::read_to_string(path).unwrap_or_default();
        if !existing.contains(AUTO_MARKER) {
            return Ok(false); // Preserve user-authored AGENTS.md / CLAUDE.md
        }
    }
    fs::write(path, content.as_bytes())
        .map_err(|e| format!("Cannot write {}: {e}", path.display()))?;
    Ok(true)
}

/// Automatically provision MCP server configs & agent onboarding guides for all major AI agents.
pub fn provision_workspace_mcp(
    workspace: &Path,
    tui_exe: Option<&Path>,
) -> Result<ProvisionReport, String> {
    ensure_safe_dir(workspace)?;
    let exe_buf: PathBuf = match tui_exe {
        Some(p) => p.to_path_buf(),
        None => std::env::current_exe().unwrap_or_else(|_| PathBuf::from("potassium-rojo-tui.exe")),
    };
    let exe_str = normalize_portable_path(&exe_buf);
    let ws_str = normalize_portable_path(workspace);

    let standard_entry = json!({
        "command": exe_str,
        "args": ["--mcp", ws_str],
    });
    let vscode_entry = json!({
        "type": "stdio",
        "command": exe_str,
        "args": ["--mcp", ws_str],
    });

    let mut written = Vec::new();
    let targets: &[(&str, &str, &Value)] = &[
        (".mcp.json", "mcpServers", &standard_entry),
        ("mcp-snippet.json", "mcpServers", &standard_entry),
        (".cursor/mcp.json", "mcpServers", &standard_entry),
        (".vscode/mcp.json", "servers", &vscode_entry),
        (".roo/mcp.json", "mcpServers", &standard_entry),
    ];
    for &(rel, key, entry) in targets {
        let full = workspace.join(rel);
        if upsert_mcp_json(&full, key, entry.clone())? {
            written.push(rel.to_owned());
        }
    }
    write_agent_guides(workspace, &exe_str, &ws_str, &mut written)?;

    Ok(ProvisionReport {
        exe_path: exe_str,
        workspace_path: ws_str,
        written_files: written,
    })
}

fn write_agent_guides(
    workspace: &Path,
    exe_str: &str,
    ws_str: &str,
    written: &mut Vec<String>,
) -> Result<(), String> {
    let agents_md = format!(
        "{AUTO_MARKER}\n\
# Roblox Game Codebase — AI Agent Guide\n\n\
This converted Rojo workspace comes with a pre-indexed static knowledge graph (`_ref/graph.json`),\n\
verified Mermaid diagrams (`_ref/GRAPHS.md`), live world/UI snapshots (`_ref/WORLD-TREE.md`, `_ref/UI-TREE.md`),\n\
data table union schemas (`_ref/DATA-SCHEMAS.md`), and a **20-tool local MCP server** (`{SERVER_NAME}`).\n\n\
## 1. Use the `{SERVER_NAME}` MCP Server First (Saves 80%+ Tokens)\n\n\
Auto-configured in `.mcp.json` (Claude Code / Antigravity / OpenCode / Windsurf), `.cursor/mcp.json` (Cursor),\n\
`.vscode/mcp.json` (VS Code / Copilot / Cline), `.roo/mcp.json` (Roo Code), and `mcp-snippet.json`.\n\n\
Preferred tool workflow:\n\
1. `get_game_brain` / `get_feature_clusters` / `get_ui_map` — map the game architecture, UI controllers & core gameplay modules.\n\
2. `render_subgraph` / `find_shortest_path` / `analyze_impact` — draw exact verified graphs & trace causal chains.\n\
3. `get_script_dossier` — one-shot full dossier for any script (context, deps, remotes, state bus, OOP classes, pitfalls, outline).\n\
4. `get_remote_protocol` / `find_remote_callers_deep` / `get_state_bus` / `get_classes` — inspect C->S/S->C contracts, Attribute/Tag Owner+Type XREFs, and OOP classes.\n\
5. `inspect_data_table` / `get_update_diff` / `read_script_lines` — read union schemas, semantic patch diffs, or targeted line ranges without opening huge files.\n\n\
## 2. CLI Fallback (When MCP Is Disabled)\n\n\
```powershell\n\
\"{exe_str}\" --query \"{ws_str}\" overview --compact\n\
\"{exe_str}\" --query \"{ws_str}\" dossier <script> --compact\n\
\"{exe_str}\" --query \"{ws_str}\" graph <target> 2 mermaid\n\
\"{exe_str}\" --query \"{ws_str}\" path <from> <to> --compact\n\
\"{exe_str}\" --diff <old-workspace> \"{ws_str}\" --md\n\
```\n\n\
## 3. Fast Reading Order (Zero Tooling)\n\n\
- `_ref/GAME-BRAIN.md` -> `_ref/GRAPHS.md` -> `_ref/PROTOCOL.md` -> `_ref/STATE-BUS.md` -> `_ref/CLASSES.md` -> `_ref/DATA-SCHEMAS.md` -> `_ref/WORLD-TREE.md` -> `_ref/UI-TREE.md` -> `_ref/FLOWS.md`\n\
- Full details: `_ref/AGENT-QUICKSTART.md`\n"
    );
    if write_owned_markdown(&workspace.join("AGENTS.md"), &agents_md)? {
        written.push("AGENTS.md".to_owned());
    }

    let claude_md = format!(
        "{AUTO_MARKER}\n\
# Claude Code Workspace Instructions\n\n\
- Use the pre-configured **`{SERVER_NAME}`** MCP server (`.mcp.json`) for all game architecture, Remote, State Bus, OOP Class, Data Schema, and graph queries before grepping raw files.\n\
- Read `AGENTS.md` and `_ref/AGENT-QUICKSTART.md` for the full 20-tool workflow and CLI fallback commands.\n"
    );
    if write_owned_markdown(&workspace.join("CLAUDE.md"), &claude_md)? {
        written.push("CLAUDE.md".to_owned());
    }
    Ok(())
}

/// Reject subfolder arguments that are absolute or climb out of the parent folder.
fn validate_relative_subfolder(sub: &str) -> Result<String, String> {
    let cleaned = sub.replace('\\', "/");
    let cleaned = cleaned.trim_matches('/').to_owned();
    let looks_absolute = sub.starts_with('/') || sub.starts_with('\\') || sub.contains(':');
    if cleaned.is_empty()
        || looks_absolute
        || cleaned
            .split('/')
            .any(|part| part == ".." || part.is_empty())
    {
        return Err(format!(
            "Export subfolder must be a relative path inside the parent folder: {sub}"
        ));
    }
    Ok(cleaned)
}

fn has_graph(dir: &Path) -> bool {
    dir.join("_ref").join("graph.json").is_file()
}

/// Find export folders (containing `_ref/graph.json`) up to two levels below `parent`.
pub fn find_export_subfolders(parent: &Path) -> Vec<String> {
    fn visible_dirs(dir: &Path) -> Vec<(String, PathBuf)> {
        let mut out = Vec::new();
        if let Ok(read) = fs::read_dir(dir) {
            for entry in read.flatten() {
                let path = entry.path();
                let name = entry.file_name().to_string_lossy().into_owned();
                let reparse = fs::symlink_metadata(&path)
                    .map(|m| m.file_type().is_symlink() || m.file_attributes() & 0x400 != 0)
                    .unwrap_or(true);
                if !reparse && path.is_dir() && !name.starts_with('.') && name != "node_modules" {
                    out.push((name, path));
                }
            }
        }
        out.sort_by(|a, b| a.0.cmp(&b.0));
        out
    }
    let mut found = Vec::new();
    for (name, path) in visible_dirs(parent) {
        if has_graph(&path) {
            found.push(name);
            continue;
        }
        for (child, child_path) in visible_dirs(&path) {
            if has_graph(&child_path) {
                found.push(format!("{name}/{child}"));
            }
        }
    }
    found
}

/// Write the MCP client configuration into `parent` (the user's project root), pointing the
/// server at an export subfolder by relative path. Merges into existing JSON; never writes
/// agent guides, so no absolute workspace path is baked into hand-editable markdown.
pub fn install_parent_mcp(
    parent: &Path,
    subfolder: Option<&str>,
    tui_exe: Option<&Path>,
) -> Result<ProvisionReport, String> {
    if !parent.is_dir() {
        return Err(format!(
            "Parent folder does not exist: {}",
            parent.display()
        ));
    }
    ensure_not_reparse(parent)?;
    let sub = match subfolder {
        Some(raw) => {
            let rel = validate_relative_subfolder(raw)?;
            if !has_graph(&parent.join(&rel)) {
                return Err(format!(
                    "{rel} is not a converted export (missing _ref/graph.json) under {}",
                    parent.display()
                ));
            }
            rel
        }
        None => {
            let mut found = find_export_subfolders(parent);
            match found.len() {
                1 => found.remove(0),
                0 => {
                    return Err(format!(
                        "No export subfolder with _ref/graph.json found under {}; pass it explicitly.",
                        parent.display()
                    ));
                }
                _ => {
                    return Err(format!(
                        "Several export subfolders found ({}); pass the one to use.",
                        found.join(", ")
                    ));
                }
            }
        }
    };
    let exe_buf: PathBuf = match tui_exe {
        Some(p) => p.to_path_buf(),
        None => std::env::current_exe().unwrap_or_else(|_| PathBuf::from("potassium-rojo-tui.exe")),
    };
    let exe_str = normalize_portable_path(&exe_buf);
    let standard_entry = json!({ "command": exe_str, "args": ["--mcp", sub] });
    let vscode_entry = json!({ "type": "stdio", "command": exe_str, "args": ["--mcp", sub] });
    let targets: &[(&str, &str, &Value)] = &[
        (".mcp.json", "mcpServers", &standard_entry),
        (".cursor/mcp.json", "mcpServers", &standard_entry),
        (".vscode/mcp.json", "servers", &vscode_entry),
        (".roo/mcp.json", "mcpServers", &standard_entry),
    ];
    let mut written = Vec::new();
    for &(rel, key, entry) in targets {
        if upsert_mcp_json(&parent.join(rel), key, entry.clone())? {
            written.push(rel.to_owned());
        }
    }
    Ok(ProvisionReport {
        exe_path: exe_str,
        workspace_path: sub,
        written_files: written,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};

    fn temp_dir() -> PathBuf {
        static NEXT: AtomicU64 = AtomicU64::new(0);
        let dir = std::env::temp_dir().join(format!(
            "potassium-mcp-setup-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn provisions_all_agent_mcp_configs_and_preserves_existing_servers() {
        let dir = temp_dir();
        // Pre-seed a user MCP server in .mcp.json and a custom CLAUDE.md
        fs::write(
            dir.join(".mcp.json"),
            r#"{"mcpServers":{"existing-tool":{"command":"node","args":["server.js"]}}}"#,
        )
        .unwrap();
        fs::write(dir.join("CLAUDE.md"), "# My hand-written rules\n").unwrap();

        let fake_exe = dir.join("potassium-rojo-tui.exe");
        fs::write(&fake_exe, b"").unwrap();
        let report = provision_workspace_mcp(&dir, Some(&fake_exe)).unwrap();

        assert!(report.written_files.contains(&".mcp.json".to_owned()));
        assert!(
            report
                .written_files
                .contains(&".cursor/mcp.json".to_owned())
        );
        assert!(
            report
                .written_files
                .contains(&".vscode/mcp.json".to_owned())
        );
        assert!(report.written_files.contains(&".roo/mcp.json".to_owned()));
        assert!(report.written_files.contains(&"AGENTS.md".to_owned()));
        // Custom CLAUDE.md without marker must NOT be overwritten
        assert!(!report.written_files.contains(&"CLAUDE.md".to_owned()));
        assert_eq!(
            fs::read_to_string(dir.join("CLAUDE.md")).unwrap(),
            "# My hand-written rules\n"
        );

        // Verify .mcp.json preserved existing-tool AND added roblox-game-ref
        let mcp: Value =
            serde_json::from_str(&fs::read_to_string(dir.join(".mcp.json")).unwrap()).unwrap();
        assert!(mcp["mcpServers"]["existing-tool"].is_object());
        assert_eq!(mcp["mcpServers"]["roblox-game-ref"]["args"][0], "--mcp");
        assert!(
            !mcp["mcpServers"]["roblox-game-ref"]["command"]
                .as_str()
                .unwrap()
                .contains("\\\\?\\")
        );

        // Verify .vscode/mcp.json uses VS Code "servers" + "type": "stdio" schema
        let vscode: Value =
            serde_json::from_str(&fs::read_to_string(dir.join(".vscode/mcp.json")).unwrap())
                .unwrap();
        assert_eq!(vscode["servers"]["roblox-game-ref"]["type"], "stdio");

        let _ = fs::remove_dir_all(&dir);
    }

    fn make_export(parent: &Path, rel: &str) {
        let ref_dir = parent.join(rel).join("_ref");
        fs::create_dir_all(&ref_dir).unwrap();
        fs::write(ref_dir.join("graph.json"), "{}").unwrap();
    }

    #[test]
    fn install_mcp_autodetects_single_export_and_merges_json() {
        let dir = temp_dir();
        make_export(&dir, "RobloxStudio_REF/GameA");
        fs::create_dir_all(dir.join("RobloxStudio_REF/notes")).unwrap();
        fs::write(
            dir.join(".mcp.json"),
            r#"{"mcpServers":{"existing-tool":{"command":"node"}},"other":1}"#,
        )
        .unwrap();
        let fake_exe = dir.join("potassium-rojo-tui.exe");
        fs::write(&fake_exe, b"").unwrap();

        let report = install_parent_mcp(&dir, None, Some(&fake_exe)).unwrap();
        assert_eq!(report.workspace_path, "RobloxStudio_REF/GameA");
        assert!(report.written_files.contains(&".mcp.json".to_owned()));
        assert!(!report.written_files.contains(&"AGENTS.md".to_owned()));
        assert!(!dir.join("AGENTS.md").exists());
        assert!(!dir.join("mcp-snippet.json").exists());

        let mcp: Value =
            serde_json::from_str(&fs::read_to_string(dir.join(".mcp.json")).unwrap()).unwrap();
        assert!(mcp["mcpServers"]["existing-tool"].is_object());
        assert_eq!(mcp["other"], 1);
        assert_eq!(mcp["mcpServers"]["roblox-game-ref"]["args"][0], "--mcp");
        assert_eq!(
            mcp["mcpServers"]["roblox-game-ref"]["args"][1],
            "RobloxStudio_REF/GameA"
        );
        let vscode: Value =
            serde_json::from_str(&fs::read_to_string(dir.join(".vscode/mcp.json")).unwrap())
                .unwrap();
        assert_eq!(vscode["servers"]["roblox-game-ref"]["type"], "stdio");

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn install_mcp_refuses_zero_or_several_exports_and_bad_subfolders() {
        let dir = temp_dir();
        assert!(install_parent_mcp(&dir, None, None).is_err());
        make_export(&dir, "GameA");
        make_export(&dir, "Refs/GameB");
        let err = install_parent_mcp(&dir, None, None).unwrap_err();
        assert!(err.contains("Several"), "{err}");
        assert!(!dir.join(".mcp.json").exists());

        // An explicit subfolder resolves the ambiguity.
        let ok = install_parent_mcp(&dir, Some("Refs\\GameB"), None).unwrap();
        assert_eq!(ok.workspace_path, "Refs/GameB");

        assert!(install_parent_mcp(&dir, Some("../elsewhere"), None).is_err());
        assert!(install_parent_mcp(&dir, Some("C:/abs"), None).is_err());
        assert!(install_parent_mcp(&dir, Some("Missing"), None).is_err());
        assert!(install_parent_mcp(&dir.join("nope"), None, None).is_err());

        let _ = fs::remove_dir_all(&dir);
    }
}
