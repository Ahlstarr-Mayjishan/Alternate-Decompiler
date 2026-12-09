//! Native decompile export folders → hierarchy-v2 workspaces, with optional Tovek fill.
use crate::control::CancelToken;
use crate::{Node, Result, write_hierarchy_with_cancel};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    collections::HashMap,
    env,
    fs::{self, File},
    io::{BufRead, BufReader, Write},
    path::{Path, PathBuf},
    process::Command,
    sync::Arc,
    time::Duration,
};

const DEFAULT_TOVEK: &str =
    r"C:\Users\Zlota\OneDrive\Documents\ChatGPT\Reverse Scripting\.tools\tovek-v2.7\tovek.cmd";

// #region agent log
fn agent_dbg(hypothesis_id: &str, location: &str, message: &str, data: Value) {
    let payload = json!({
        "sessionId": "e8e66d",
        "runId": std::env::var("POTASSIUM_DEBUG_RUN").unwrap_or_else(|_| "pre".to_owned()),
        "hypothesisId": hypothesis_id,
        "location": location,
        "message": message,
        "data": data,
        "timestamp": std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_millis())
            .unwrap_or(0),
    });
    let line = payload.to_string();
    let candidates = [
        PathBuf::from("debug-e8e66d.log"),
        PathBuf::from(r"D:\Roblox Site\Scripting\Potassium Rojo TUI\debug-e8e66d.log"),
    ];
    for path in candidates {
        if let Ok(mut file) = fs::OpenOptions::new().create(true).append(true).open(path) {
            let _ = writeln!(file, "{line}");
            break;
        }
    }
}
// #endregion

#[derive(Debug, Clone, Default, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct TovekConfig {
    #[serde(default)]
    pub tovek_path: Option<PathBuf>,
    #[serde(default)]
    pub tovek_args: Option<Vec<String>>,
}

#[derive(Debug, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
struct ScriptRecord {
    #[serde(default)]
    name: String,
    class_name: String,
    #[serde(default)]
    roblox_path: String,
    #[serde(default)]
    path_segments: Vec<String>,
    #[serde(default)]
    bytecode_hash: Option<String>,
    #[serde(default)]
    source_file: Option<String>,
    #[serde(default)]
    bytecode_file: Option<String>,
    #[serde(default)]
    bytecode_roblox_encoded: Option<bool>,
    #[serde(default)]
    decompiler: Option<String>,
    status: String,
    #[serde(default)]
    error: Option<String>,
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
struct RemoteRecord {
    name: String,
    class_name: String,
    #[serde(default)]
    roblox_path: String,
    #[serde(default)]
    path_segments: Vec<String>,
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
struct ManifestMeta {
    #[serde(default)]
    place_id: Option<u64>,
    #[serde(default)]
    format: Option<String>,
    #[serde(default)]
    schema_version: Option<u64>,
}

/// True when `path` is a native export root (or a marker file inside one).
pub fn is_native_export(path: &Path) -> bool {
    resolve_root(path).is_some()
}

pub fn resolve_root(path: &Path) -> Option<PathBuf> {
    if path.is_dir() && looks_like_root(path) {
        return Some(path.to_path_buf());
    }
    if path.is_file() {
        let name = path.file_name()?.to_string_lossy();
        if matches!(
            name.as_ref(),
            "manifest.partial.jsonl" | "manifest.json" | "summary.json" | "remotes.json"
        ) {
            let parent = path.parent()?;
            if looks_like_root(parent) {
                return Some(parent.to_path_buf());
            }
        }
    }
    None
}

fn looks_like_root(path: &Path) -> bool {
    // Require the jsonl stream or an explicit native format marker.
    // summary.json + sources alone is too weak (false-positive inspect).
    path.join("manifest.partial.jsonl").is_file()
        || (path.join("manifest.json").is_file() && meta_says_native(&path.join("manifest.json")))
}

fn meta_says_native(manifest: &Path) -> bool {
    let Ok(file) = File::open(manifest) else {
        return false;
    };
    let Ok(meta) = serde_json::from_reader::<_, ManifestMeta>(BufReader::new(file)) else {
        return false;
    };
    meta.format
        .as_deref()
        .is_some_and(|f| f == "potassium-native-export")
        || (meta.schema_version == Some(2)
            && Path::new(manifest)
                .with_file_name("manifest.partial.jsonl")
                .exists())
}

pub fn inspect(path: &Path, cancel: &CancelToken) -> Result<String> {
    let root = resolve_root(path).ok_or("Not a Potassium native export folder")?;
    let scripts = read_scripts(&root, cancel)?;
    let remotes = read_remotes(&root, cancel)?;
    let with_source = scripts
        .iter()
        .filter(|s| {
            matches!(
                s.status.as_str(),
                "decompiled" | "cached" | "duplicate" | "tovek"
            )
        })
        .count();
    let failed = scripts.iter().filter(|s| s.status == "failed").count();
    let with_bytecode = scripts.iter().filter(|s| s.bytecode_file.is_some()).count();
    Ok(format!(
        "Native export: {} scripts ({} with source, {} failed, {} with bytecode), {} remotes at {}",
        scripts.len(),
        with_source,
        failed,
        with_bytecode,
        remotes.len(),
        root.display()
    ))
}

pub fn convert(
    path: &Path,
    output: &Path,
    name: &str,
    cancel: &CancelToken,
    application: Option<&Path>,
) -> Result<String> {
    let root = resolve_root(path)
        .ok_or("Not a Potassium native export folder")?
        .canonicalize()?;
    let tovek = load_tovek_config(application, Some(&root));
    let filled = fill_with_tovek(&root, &tovek, cancel, application)?;
    let scripts = read_scripts(&root, cancel)?;
    let remotes = read_remotes(&root, cancel)?;
    let place_id = read_place_id(&root);
    let (nodes, sources, recovery) = build_hierarchy(&root, &scripts, &remotes, cancel)?;
    write_hierarchy_with_cancel(
        &nodes,
        &sources,
        &HashMap::new(),
        output,
        name,
        json!({
            "placeId": place_id,
            "format": "potassium-native-export",
            "formatVersion": 1,
            "note": "Built from Potassium Native Exporter (jsonl). Missing sources are empty placeholders. Exported script Disabled/RunContext are not present in this path.",
            "tovekFilled": filled,
            "sourceRecovery": recovery,
        }),
        cancel,
    )?;
    Ok(format!(
        "Created hierarchy project from native export: {} nodes, {} sources (tovek filled {filled})",
        nodes.len(),
        sources.len()
    ))
}

fn read_place_id(root: &Path) -> u64 {
    let path = root.join("manifest.json");
    File::open(path)
        .ok()
        .and_then(|file| serde_json::from_reader::<_, ManifestMeta>(BufReader::new(file)).ok())
        .and_then(|meta| meta.place_id)
        .unwrap_or(0)
}

fn read_scripts(root: &Path, cancel: &CancelToken) -> Result<Vec<ScriptRecord>> {
    let path = root.join("manifest.partial.jsonl");
    if !path.is_file() {
        return Err("Native export is missing manifest.partial.jsonl".into());
    }
    let file = cancel.open_input(&path)?;
    let reader = BufReader::new(file);
    let mut out = Vec::new();
    let mut line_no = 0usize;
    for line in reader.lines() {
        cancel.check()?;
        line_no += 1;
        let line = line?;
        let had_bom = line_no == 1 && line.as_bytes().starts_with(&[0xEF, 0xBB, 0xBF]);
        let trimmed = line.trim().trim_start_matches('\u{feff}');
        if trimmed.is_empty() {
            continue;
        }
        // #region agent log
        if had_bom {
            agent_dbg(
                "H5",
                "native_export.rs:read_scripts",
                "BOM detected on first jsonl line",
                json!({"bytesHead": line.as_bytes().iter().take(4).cloned().collect::<Vec<_>>(), "stripped": true}),
            );
        }
        // #endregion
        match serde_json::from_str::<ScriptRecord>(trimmed) {
            Ok(record) => out.push(record),
            Err(error) => {
                // #region agent log
                agent_dbg(
                    "H5",
                    "native_export.rs:read_scripts",
                    "jsonl parse failed",
                    json!({"lineNo": line_no, "error": error.to_string(), "prefix": trimmed.chars().take(24).collect::<String>()}),
                );
                // #endregion
                return Err(error.into());
            }
        }
    }
    Ok(out)
}

fn read_remotes(root: &Path, cancel: &CancelToken) -> Result<Vec<RemoteRecord>> {
    let json_path = root.join("remotes.json");
    if json_path.is_file() {
        let value: Value = serde_json::from_reader(BufReader::new(cancel.open_input(&json_path)?))?;
        if let Some(array) = value.as_array() {
            let mut out = Vec::with_capacity(array.len());
            for item in array {
                cancel.check()?;
                out.push(RemoteRecord::deserialize(item)?);
            }
            return Ok(out);
        }
    }
    let partial = root.join("remotes.partial.jsonl");
    if !partial.is_file() {
        return Ok(Vec::new());
    }
    let reader = BufReader::new(cancel.open_input(&partial)?);
    let mut out = Vec::new();
    for line in reader.lines() {
        cancel.check()?;
        let line = line?;
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        out.push(serde_json::from_str(trimmed)?);
    }
    Ok(out)
}

pub fn load_tovek_config(application: Option<&Path>, export_root: Option<&Path>) -> TovekConfig {
    let mut config = TovekConfig::default();
    let mut candidates = Vec::new();
    if let Some(root) = export_root {
        candidates.push(root.join("potassium-rojo-tui.json"));
        if let Some(parent) = root.parent() {
            candidates.push(parent.join("potassium-rojo-tui.json"));
        }
    }
    if let Some(app) = application {
        candidates.push(app.join("potassium-rojo-tui.json"));
    }
    if let Ok(cwd) = env::current_dir() {
        candidates.push(cwd.join("potassium-rojo-tui.json"));
    }
    // Earlier candidates win (export-local overrides application/cwd).
    for path in candidates {
        if let Ok(bytes) = fs::read(&path)
            && let Ok(parsed) = serde_json::from_slice::<TovekConfig>(&bytes)
        {
            if config.tovek_path.is_none() && parsed.tovek_path.is_some() {
                config.tovek_path = parsed.tovek_path;
            }
            if config.tovek_args.is_none() && parsed.tovek_args.is_some() {
                config.tovek_args = parsed.tovek_args;
            }
        }
    }
    if config.tovek_path.is_none()
        && let Ok(path) = env::var("POTASSIUM_TOVEK")
    {
        config.tovek_path = Some(PathBuf::from(path));
    }
    if config.tovek_path.is_none() && Path::new(DEFAULT_TOVEK).is_file() {
        config.tovek_path = Some(PathBuf::from(DEFAULT_TOVEK));
    }
    if config.tovek_args.is_none() {
        config.tovek_args = Some(vec!["-e".to_owned()]);
    }
    config
}

fn fill_with_tovek(
    root: &Path,
    config: &TovekConfig,
    cancel: &CancelToken,
    application: Option<&Path>,
) -> Result<usize> {
    let Some(tovek) = config.tovek_path.as_ref() else {
        return Ok(0);
    };
    if !tovek.is_file() {
        return Ok(0);
    }
    let args = config
        .tovek_args
        .clone()
        .unwrap_or_else(|| vec!["-e".to_owned()]);
    let mut scripts = read_scripts(root, cancel)?;
    let mut filled = 0usize;
    let mut rewritten = Vec::new();
    let base_logs = application
        .map(|p| p.join("logs"))
        .unwrap_or_else(|| root.join("logs"));
    let log_dir = base_logs.join(format!(
        "tovek-{}-{}",
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_millis())
            .unwrap_or(0)
    ));
    fs::create_dir_all(&log_dir)?;
    // #region agent log
    agent_dbg(
        "H1",
        "native_export.rs:fill_with_tovek",
        "fill start",
        json!({
            "logDir": log_dir.display().to_string(),
            "failedWithBytecode": scripts.iter().filter(|s| s.status == "failed" && s.bytecode_file.is_some()).count(),
            "tovek": tovek.display().to_string(),
        }),
    );
    // #endregion

    let mut tovek_attempt = 0usize;
    for record in &mut scripts {
        cancel.check()?;
        if record.status != "failed" {
            rewritten.push(serde_json::to_string(record)?);
            continue;
        }
        let Some(relative) = record.bytecode_file.as_ref() else {
            rewritten.push(serde_json::to_string(record)?);
            continue;
        };
        let bytecode = match resolve_under_root(root, relative) {
            Ok(path) => path,
            Err(error) => {
                // #region agent log
                agent_dbg(
                    "H3",
                    "native_export.rs:fill_with_tovek",
                    "bytecode resolve failed",
                    json!({"relative": relative, "error": error.to_string()}),
                );
                // #endregion
                return Err(error);
            }
        };
        if !bytecode.is_file() {
            // #region agent log
            agent_dbg(
                "H3",
                "native_export.rs:fill_with_tovek",
                "bytecode missing on disk",
                json!({"path": bytecode.display().to_string()}),
            );
            // #endregion
            rewritten.push(serde_json::to_string(record)?);
            continue;
        }
        let cache_key = record
            .bytecode_hash
            .clone()
            .unwrap_or_else(|| sanitize_component(&record.name));
        let source_rel = format!("sources/{cache_key}.luau");
        let source_path = root.join(&source_rel);
        let mut command = Command::new(tovek);
        command.arg(&bytecode);
        let use_encoding = record.bytecode_roblox_encoded.unwrap_or(true);
        if use_encoding {
            for arg in &args {
                command.arg(arg);
            }
        }
        tovek_attempt += 1;
        // Keep shared label for pre-fix so H1 can be confirmed by logs.
        let label = format!("tovek-{tovek_attempt}-{}", sanitize_component(&cache_key));
        let stdout_log = log_dir.join(format!("{label}.stdout.log"));
        // #region agent log
        agent_dbg(
            "H1",
            "native_export.rs:fill_with_tovek",
            "before process::run",
            json!({
                "attempt": tovek_attempt,
                "label": label,
                "stdoutLogExists": stdout_log.exists(),
                "hash": cache_key,
            }),
        );
        // #endregion
        #[cfg(windows)]
        {
            let result = match crate::process::run(
                &mut command,
                cancel,
                Duration::from_secs(120),
                &log_dir,
                &label,
            ) {
                Ok(result) => result,
                Err(error) => {
                    // #region agent log
                    agent_dbg(
                        "H1",
                        "native_export.rs:fill_with_tovek",
                        "process::run error",
                        json!({
                            "attempt": tovek_attempt,
                            "label": label,
                            "error": error.to_string(),
                            "stdoutLogExists": stdout_log.exists(),
                        }),
                    );
                    // #endregion
                    return Err(error);
                }
            };
            // #region agent log
            agent_dbg(
                "H2",
                "native_export.rs:fill_with_tovek",
                "process::run finished",
                json!({
                    "attempt": tovek_attempt,
                    "success": result.status.success(),
                    "stdoutBytes": result.stdout.len(),
                    "label": label,
                }),
            );
            // #endregion
            if !result.status.success() {
                rewritten.push(serde_json::to_string(record)?);
                continue;
            }
            let mut file = fs::File::create(&source_path)?;
            file.write_all(&result.stdout)?;
            if result.stdout.is_empty() {
                rewritten.push(serde_json::to_string(record)?);
                continue;
            }
        }
        #[cfg(not(windows))]
        {
            let _ = (&command, &source_path, &label);
            rewritten.push(serde_json::to_string(record)?);
            continue;
        }
        record.status = "tovek".to_owned();
        record.source_file = Some(source_rel.replace('\\', "/"));
        record.decompiler = Some("tovek".to_owned());
        record.error = None;
        filled += 1;
        rewritten.push(serde_json::to_string(record)?);
    }

    if filled > 0 {
        let mut file = fs::File::create(root.join("manifest.partial.jsonl"))?;
        for line in rewritten {
            cancel.check()?;
            writeln!(file, "{line}")?;
        }
    }
    Ok(filled)
}

fn resolve_under_root(root: &Path, relative: &str) -> Result<PathBuf> {
    let candidate = if Path::new(relative).is_absolute() {
        PathBuf::from(relative)
    } else {
        root.join(relative.replace('/', std::path::MAIN_SEPARATOR_STR))
    };
    let canon = candidate.canonicalize().unwrap_or(candidate);
    if !canon.starts_with(root) {
        return Err("Bytecode path escapes native export root".into());
    }
    Ok(canon)
}

fn build_hierarchy(
    root: &Path,
    scripts: &[ScriptRecord],
    remotes: &[RemoteRecord],
    cancel: &CancelToken,
) -> Result<(Vec<Node>, HashMap<String, Arc<[u8]>>, Vec<Value>)> {
    let mut nodes: Vec<Node> = Vec::new();
    let mut id_by_path: HashMap<String, String> = HashMap::new();
    let mut sources: HashMap<String, Arc<[u8]>> = HashMap::new();
    let mut recovery = Vec::new();

    let ensure_path = |parts: &[String],
                       leaf_class: Option<&str>,
                       leaf_name: Option<&str>,
                       nodes: &mut Vec<Node>,
                       id_by_path: &mut HashMap<String, String>,
                       cancel: &CancelToken|
     -> Result<String> {
        let mut parent: Option<String> = None;
        let mut key = String::new();
        for (index, part) in parts.iter().enumerate() {
            cancel.check()?;
            if index != 0 {
                key.push('\u{1f}');
            }
            key.push_str(part);
            let is_leaf = index + 1 == parts.len();
            if let Some(existing) = id_by_path.get(&key).cloned() {
                // #region agent log
                if is_leaf {
                    if let Some(node) = nodes.iter().find(|n| n.id == existing) {
                        agent_dbg(
                            "H4",
                            "native_export.rs:ensure_path",
                            "reusing existing leaf path",
                            json!({
                                "keyParts": parts,
                                "existingId": existing,
                                "existingClass": node.class_name,
                                "wantedClass": leaf_class,
                            }),
                        );
                    }
                }
                // #endregion
                if is_leaf && let Some(wanted) = leaf_class {
                    let existing_class = nodes
                        .iter()
                        .find(|n| n.id == existing)
                        .map(|n| n.class_name.clone())
                        .unwrap_or_default();
                    let existing_script = is_script_class(&existing_class);
                    let wanted_script = is_script_class(wanted);
                    if !existing_script && wanted_script {
                        // Prefer script when a remote/folder already claimed the path.
                        if let Some(node) = nodes.iter_mut().find(|n| n.id == existing) {
                            node.class_name = wanted.to_owned();
                            if let Some(name) = leaf_name {
                                node.name = name.to_owned();
                            }
                        }
                    } else if existing_script && !wanted_script {
                        // Keep script; place colliding remote as a same-parent sibling.
                        let sibling_name = format!(
                            "{}_{}",
                            leaf_name.unwrap_or(part),
                            sanitize_component(wanted)
                        );
                        let sibling_key = match key.rsplit_once('') {
                            Some((prefix, _)) => format!("{prefix}{sibling_name}"),
                            None => sibling_name.clone(),
                        };
                        if let Some(existing_sibling) = id_by_path.get(&sibling_key) {
                            parent = Some(existing_sibling.clone());
                            continue;
                        }
                        let id = format!("n{}", nodes.len());
                        nodes.push(Node {
                            id: id.clone(),
                            parent_id: parent.clone(),
                            name: sibling_name.clone(),
                            class_name: wanted.to_owned(),
                            source_file: None,
                            status: None,
                            error: None,
                        });
                        id_by_path.insert(sibling_key, id.clone());
                        parent = Some(id);
                        continue;
                    }
                }
                parent = Some(existing);
                continue;
            }
            let class_name = if is_leaf {
                leaf_class.unwrap_or("Folder").to_owned()
            } else if index == 0 {
                part.clone()
            } else {
                "Folder".to_owned()
            };
            let name = if is_leaf {
                leaf_name.unwrap_or(part).to_owned()
            } else {
                part.clone()
            };
            let id = format!("n{}", nodes.len());
            nodes.push(Node {
                id: id.clone(),
                parent_id: parent.clone(),
                name,
                class_name,
                source_file: None,
                status: None,
                error: None,
            });
            id_by_path.insert(key.clone(), id.clone());
            parent = Some(id);
        }
        parent.ok_or_else(|| "Empty path".into())
    };

    // Scripts first so a ModuleScript wins the shared Roblox path over a remote.
    for script in scripts {
        cancel.check()?;
        if !is_script_class(&script.class_name) {
            continue;
        }
        let (parts, _mapping) = remap_script_path(script);
        let id = ensure_path(
            &parts,
            Some(script.class_name.as_str()),
            Some(script.name.as_str()),
            &mut nodes,
            &mut id_by_path,
            cancel,
        )?;
        if let Some(node) = nodes.iter_mut().find(|n| n.id == id) {
            node.status = Some(script.status.clone());
            node.error = script.error.clone();
            node.source_file = script.source_file.clone();
        }
        let recoverable = matches!(
            script.status.as_str(),
            "decompiled" | "cached" | "duplicate" | "tovek"
        );
        if recoverable && let Some(bytes) = load_source_bytes(root, script)? {
            sources.insert(id.clone(), Arc::<[u8]>::from(bytes));
        }
        recovery.push(json!({
            "id": id,
            "robloxPath": script.roblox_path,
            "status": script.status,
            "decompiler": script.decompiler,
            "bytecodeFile": script.bytecode_file,
        }));
    }

    for remote in remotes {
        cancel.check()?;
        let (parts, _mapping) = remap_remote_path(remote);
        let _ = ensure_path(
            &parts,
            Some(remote.class_name.as_str()),
            Some(remote.name.as_str()),
            &mut nodes,
            &mut id_by_path,
            cancel,
        )?;
    }

    Ok((nodes, sources, recovery))
}

fn is_script_class(class_name: &str) -> bool {
    matches!(class_name, "Script" | "LocalScript" | "ModuleScript")
}

fn load_source_bytes(root: &Path, script: &ScriptRecord) -> Result<Option<Vec<u8>>> {
    let mut candidates = Vec::new();
    if let Some(source) = &script.source_file {
        let relative = PathBuf::from(source.replace('/', std::path::MAIN_SEPARATOR_STR));
        if relative.is_absolute() {
            candidates.push(relative.clone());
        }
        candidates.push(root.join(&relative));
    }
    if let Some(hash) = &script.bytecode_hash {
        candidates.push(root.join("sources").join(format!("{hash}.luau")));
    }
    for candidate in candidates {
        if let Ok(canon) = candidate.canonicalize()
            && canon.starts_with(root)
            && canon.is_file()
        {
            return Ok(Some(fs::read(canon)?));
        }
    }
    Ok(None)
}

fn remap_script_path(record: &ScriptRecord) -> (Vec<String>, &'static str) {
    let raw = normalized_path(&record.path_segments, &record.roblox_path);
    if raw.len() >= 3 && raw[0] == "Players" {
        match raw[2].as_str() {
            "PlayerGui" => {
                let mut mapped = vec!["StarterGui".to_owned()];
                mapped.extend(raw[3..].iter().map(|part| sanitize_component(part)));
                return (mapped, "PlayerGui -> StarterGui");
            }
            "PlayerScripts" => {
                let mut mapped = vec![
                    "StarterPlayer".to_owned(),
                    "StarterPlayerScripts".to_owned(),
                ];
                mapped.extend(raw[3..].iter().map(|part| sanitize_component(part)));
                return (mapped, "PlayerScripts -> StarterPlayerScripts");
            }
            _ => {}
        }
    }
    if raw.len() == 1 && record.class_name == "LocalScript" {
        return (
            vec![
                "ReplicatedFirst".to_owned(),
                sanitize_component(&record.name),
            ],
            "detached LocalScript -> ReplicatedFirst",
        );
    }
    if is_known_service(raw.first().map(String::as_str)) {
        return (
            raw.iter().map(|part| sanitize_component(part)).collect(),
            "direct",
        );
    }
    let mut mapped = vec!["ReplicatedStorage".to_owned(), "_RuntimeOrphans".to_owned()];
    mapped.extend(raw.iter().map(|part| sanitize_component(part)));
    (
        mapped,
        "runtime orphan -> ReplicatedStorage/_RuntimeOrphans",
    )
}

fn remap_remote_path(record: &RemoteRecord) -> (Vec<String>, &'static str) {
    let raw = normalized_path(&record.path_segments, &record.roblox_path);
    if raw.len() >= 3 && raw[0] == "Players" {
        match raw[2].as_str() {
            "PlayerGui" => {
                let mut mapped = vec!["StarterGui".to_owned()];
                mapped.extend(raw[3..].iter().map(|part| sanitize_component(part)));
                return (mapped, "PlayerGui -> StarterGui");
            }
            "PlayerScripts" => {
                let mut mapped = vec![
                    "StarterPlayer".to_owned(),
                    "StarterPlayerScripts".to_owned(),
                ];
                mapped.extend(raw[3..].iter().map(|part| sanitize_component(part)));
                return (mapped, "PlayerScripts -> StarterPlayerScripts");
            }
            _ => {}
        }
    }
    if is_known_service(raw.first().map(String::as_str)) {
        return (
            raw.iter().map(|part| sanitize_component(part)).collect(),
            "direct",
        );
    }
    let mut mapped = vec!["ReplicatedStorage".to_owned(), "_RuntimeOrphans".to_owned()];
    mapped.extend(raw.iter().map(|part| sanitize_component(part)));
    (
        mapped,
        "runtime orphan -> ReplicatedStorage/_RuntimeOrphans",
    )
}

fn is_known_service(name: Option<&str>) -> bool {
    matches!(
        name,
        Some(
            "Lighting"
                | "ReplicatedFirst"
                | "ReplicatedStorage"
                | "StarterGui"
                | "StarterPlayer"
                | "Workspace"
                | "StarterPack"
                | "SoundService"
                | "Teams"
                | "Chat"
                | "TextChatService"
                | "MaterialService"
        )
    )
}

fn normalized_path(path_segments: &[String], roblox_path: &str) -> Vec<String> {
    if path_segments.is_empty() {
        roblox_path
            .split('.')
            .filter(|part| !part.is_empty())
            .map(str::to_owned)
            .collect()
    } else {
        path_segments.to_vec()
    }
}

fn sanitize_component(value: &str) -> String {
    let trimmed = value.trim();
    if trimmed.is_empty() {
        return "_unnamed".to_owned();
    }
    trimmed
        .chars()
        .map(|ch| match ch {
            '<' | '>' | ':' | '"' | '/' | '\\' | '|' | '?' | '*' => '_',
            c if c.is_control() => '_',
            c => c,
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn temp_dir(label: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let path = env::temp_dir().join(format!("potassium-native-{label}-{nanos}"));
        fs::create_dir_all(&path).unwrap();
        path
    }

    #[test]
    fn detects_native_export_and_builds_hierarchy() {
        let root = temp_dir("detect");
        fs::create_dir_all(root.join("sources")).unwrap();
        fs::write(
            root.join("sources/abc.luau"),
            b"return { ping = function() end }\n",
        )
        .unwrap();
        let record = json!({
            "index": 1,
            "name": "Util",
            "className": "ModuleScript",
            "robloxPath": "ReplicatedStorage.Util",
            "pathSegments": ["ReplicatedStorage", "Util"],
            "bytecodeHash": "abc",
            "sourceFile": "sources/abc.luau",
            "status": "decompiled",
            "decompiler": "potassium-native"
        });
        fs::write(
            root.join("manifest.partial.jsonl"),
            format!("{}\n", serde_json::to_string(&record).unwrap()),
        )
        .unwrap();
        fs::write(root.join("remotes.json"), b"[]").unwrap();
        fs::write(
            root.join("manifest.json"),
            serde_json::to_vec(&json!({
                "schemaVersion": 2,
                "format": "potassium-native-export",
                "formatVersion": 1,
                "placeId": 42
            }))
            .unwrap(),
        )
        .unwrap();
        fs::write(root.join("summary.json"), b"{\"processed\":1}").unwrap();

        assert!(is_native_export(&root));
        assert!(is_native_export(&root.join("manifest.partial.jsonl")));
        let summary = inspect(&root, &CancelToken::default()).unwrap();
        assert!(summary.contains("1 scripts"));

        let out = temp_dir("out");
        let message = convert(
            &root,
            &out.join("workspace"),
            "Native Fixture",
            &CancelToken::default(),
            None,
        )
        .unwrap();
        assert!(message.contains("Created hierarchy"));
        assert!(out.join("workspace/default.project.json").is_file());
        assert!(out.join("workspace/studio-import-manifest.json").is_file());
        let manifest: Value = serde_json::from_slice(
            &fs::read(out.join("workspace/studio-import-manifest.json")).unwrap(),
        )
        .unwrap();
        assert_eq!(manifest["schemaVersion"], 2);
        assert_eq!(manifest["placeId"], 42);
        let _ = fs::remove_dir_all(&root);
        let _ = fs::remove_dir_all(&out);
    }
}
