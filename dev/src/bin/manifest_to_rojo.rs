use std::{
    collections::HashSet,
    env,
    error::Error,
    fs,
    path::{Path, PathBuf},
};

use serde::{Deserialize, Serialize};
use serde_json::json;

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Report {
    place_id: u64,
    scripts: Vec<ScriptRecord>,
    #[serde(default)]
    remotes: Vec<RemoteRecord>,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct ScriptRecord {
    name: String,
    class_name: String,
    roblox_path: String,
    #[serde(default)]
    path_segments: Vec<String>,
    bytecode_hash: Option<String>,
    source_file: Option<String>,
    status: String,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct RemoteRecord {
    name: String,
    class_name: String,
    roblox_path: String,
    #[serde(default)]
    path_segments: Vec<String>,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct ExportRecord {
    roblox_path: String,
    class_name: String,
    bytecode_hash: Option<String>,
    source_file: String,
    rojo_file: String,
    mapping: &'static str,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct RemoteExportRecord {
    roblox_path: String,
    name: String,
    class_name: String,
    rojo_directory: String,
    mapping: &'static str,
}

struct Prepared<'a> {
    record: &'a ScriptRecord,
    parts: Vec<String>,
    mapping: &'static str,
}

fn main() -> Result<(), Box<dyn Error>> {
    #[cfg(windows)]
    let _shutdown = rbxl_script_extractor::control::ShutdownGuard::install().ok();
    let _worker = rbxl_script_extractor::control::WorkerGuard::enter();
    let cancel = rbxl_script_extractor::control::CancelToken::default();
    let all: Vec<_> = env::args_os().skip(1).collect();
    if all.first().is_some_and(|a| a == "--version") {
        println!("potassium-rojo {} hierarchy-v2", env!("CARGO_PKG_VERSION"));
        return Ok(());
    }
    if all.first().is_some_and(|a| a == "--help") {
        println!(
            "manifest_to_rojo [--no-tovek] [--no-tovek-update] <input> <new-or-empty-output-dir> [project-name]\n\
             manifest_to_rojo --inspect <input>\n\
             manifest_to_rojo --update-tovek [--check]"
        );
        return Ok(());
    }
    if all.first().is_some_and(|a| a == "--update-tovek") {
        let check_only = all.iter().any(|a| a == "--check");
        let app_dir = env::current_exe()
            .ok()
            .and_then(|p| p.parent().map(Path::to_path_buf));
        let outcome = rbxl_script_extractor::tovek::update_tovek(
            app_dir.as_deref(),
            None,
            check_only,
            !check_only,
            &cancel,
        )?;
        println!("{}", outcome.message);
        if outcome.status == "error" {
            return Err(outcome.message.into());
        }
        return Ok(());
    }
    if all.first().is_some_and(|a| a == "--inspect") {
        if all.len() != 2 {
            return Err("--inspect requires one manifest path".into());
        }
        println!(
            "{}",
            rbxl_script_extractor::inspect_with_cancel(Path::new(&all[1]), &cancel)?
        );
        return Ok(());
    }
    let mut tovek_enabled = true;
    let mut tovek_auto_update = true;
    let mut positional = Vec::new();
    for arg in all {
        if arg == "--no-tovek" {
            tovek_enabled = false;
        } else if arg == "--no-tovek-update" {
            tovek_auto_update = false;
        } else {
            positional.push(arg);
        }
    }
    let mut args = positional.into_iter();
    let manifest_path = PathBuf::from(
        args.next()
            .ok_or("usage: manifest_to_rojo <manifest.json> <output-project-dir> [project-name]")?,
    );
    let output_root = PathBuf::from(
        args.next()
            .ok_or("usage: manifest_to_rojo <manifest.json> <output-project-dir> [project-name]")?,
    );
    let project_name = args
        .next()
        .map(|value| value.to_string_lossy().into_owned())
        .unwrap_or_else(|| "Potassium Studio Import".to_owned());

    if args.next().is_some() {
        return Err("too many arguments".into());
    }

    let app_dir = env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(Path::to_path_buf));
    let tovek_opts = rbxl_script_extractor::tovek::ResolveOptions {
        enabled: tovek_enabled,
        allow_auto_update: tovek_auto_update,
        application_dir: app_dir,
    };

    if rbxl_script_extractor::native_export::is_native_export(&manifest_path)
        || (manifest_path.is_dir() && manifest_path.join("export.ahl").is_file())
        || rbxl_script_extractor::import::supported(&manifest_path)
    {
        println!(
            "{}",
            rbxl_script_extractor::convert_result_with_options(
                &manifest_path,
                &output_root,
                &project_name,
                &cancel,
                &tovek_opts,
                None,
            )?
        );
        return Ok(());
    }
    let value = rbxl_script_extractor::read_json_with_cancel(&manifest_path, &cancel)?;
    if value
        .get("schemaVersion")
        .and_then(|v| v.as_u64())
        .unwrap_or(1)
        != 1
    {
        return rbxl_script_extractor::convert_with_cancel(
            &manifest_path,
            &output_root,
            &project_name,
            &cancel,
        );
    }
    eprintln!(
        "Legacy v1: ancestor classes and duplicate identities unavailable; use the v2 exporter for exact hierarchy."
    );
    let report: Report = serde_json::from_value(value)?;
    let published_root = output_root;
    let transaction = rbxl_script_extractor::OutputTransaction::new(&published_root)?;
    let output_root = transaction.path().to_path_buf();
    let src_root = output_root.join("src");
    fs::create_dir_all(&src_root)?;
    for service in [
        "Lighting",
        "ReplicatedFirst",
        "ReplicatedStorage",
        "StarterGui",
        "Workspace",
        "StarterPlayer/StarterPlayerScripts",
        "StarterPlayer/StarterCharacterScripts",
    ] {
        fs::create_dir_all(src_root.join(service))?;
    }

    let prepared: Vec<Prepared<'_>> = report
        .scripts
        .iter()
        .filter(|record| {
            matches!(
                record.status.as_str(),
                "decompiled" | "duplicate" | "cached"
            )
        })
        .map(|record| {
            let (parts, mapping) = remap_path(record);
            Prepared {
                record,
                parts,
                mapping,
            }
        })
        .collect();

    // Build script ancestry once; do not scan every other script for each file.
    let mut script_ancestors = HashSet::new();
    for item in &prepared {
        cancel.check()?;
        let mut key = String::new();
        for (index, part) in item.parts.iter().enumerate() {
            if index != 0 {
                key.push('\u{1f}');
            }
            key.push_str(part);
            if index + 1 < item.parts.len() {
                script_ancestors.insert(key.clone());
            }
        }
    }
    let mut exported = Vec::new();
    let mut skipped = 0usize;

    for item in &prepared {
        cancel.check()?;
        let source_path = match resolve_source(&manifest_path, item.record) {
            Some(path) => path,
            None => {
                skipped += 1;
                continue;
            }
        };
        let source = cancel.read_file(&source_path)?;
        let has_script_children = script_ancestors.contains(&path_key(&item.parts));
        let (relative_file, containing_dir) = rojo_file_path(item, has_script_children);
        let mut destination = src_root.join(&relative_file);

        write_directory_metadata(&src_root, &containing_dir)?;
        if destination.exists() && fs::read(&destination)? != source {
            destination = add_hash_suffix(
                &destination,
                item.record.bytecode_hash.as_deref().unwrap_or("collision"),
            );
        }
        cancel.write_file(&destination, &source)?;

        exported.push(ExportRecord {
            roblox_path: item.record.roblox_path.clone(),
            class_name: item.record.class_name.clone(),
            bytecode_hash: item.record.bytecode_hash.clone(),
            source_file: source_path.display().to_string(),
            rojo_file: destination
                .strip_prefix(&output_root)?
                .to_string_lossy()
                .replace('\\', "/"),
            mapping: item.mapping,
        });
    }

    let mut exported_remotes = Vec::new();
    let mut remote_paths = HashSet::new();
    for remote in &report.remotes {
        cancel.check()?;
        let (parts, mapping) = remap_remote_path(remote);
        let key = path_key(&parts);
        if !remote_paths.insert(key) {
            continue;
        }

        let relative_dir: PathBuf = parts.iter().collect();
        let remote_dir = src_root.join(&relative_dir);
        let parent_dir = relative_dir.parent().unwrap_or_else(|| Path::new(""));
        write_directory_metadata(&src_root, parent_dir)?;
        fs::create_dir_all(&remote_dir)?;
        write_instance_metadata(&remote_dir, &remote.class_name)?;

        exported_remotes.push(RemoteExportRecord {
            roblox_path: remote.roblox_path.clone(),
            name: remote.name.clone(),
            class_name: remote.class_name.clone(),
            rojo_directory: relative_dir.to_string_lossy().replace('\\', "/"),
            mapping,
        });
    }

    let remote_count = exported_remotes.len();
    write_project_file(&output_root, &project_name)?;
    fs::write(
        output_root.join("remote-manifest.json"),
        serde_json::to_vec_pretty(&exported_remotes)?,
    )?;
    fs::write(
        output_root.join("studio-import-manifest.json"),
        serde_json::to_vec_pretty(&json!({
            "schemaVersion": 1,
            "placeId": report.place_id,
            "projectName": project_name,
            "exported": exported.len(),
            "skipped": skipped,
            "scripts": exported,
            "remoteCount": remote_count,
            "remotes": exported_remotes,
        }))?,
    )?;

    transaction.publish(&cancel)?;
    println!(
        "created Rojo project with {} scripts, {} remotes ({} scripts skipped) at {}",
        prepared.len() - skipped,
        remote_count,
        skipped,
        published_root.display()
    );
    Ok(())
}

fn remap_path(record: &ScriptRecord) -> (Vec<String>, &'static str) {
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

    let known_service = matches!(
        raw.first().map(String::as_str),
        Some(
            "Lighting"
                | "ReplicatedFirst"
                | "ReplicatedStorage"
                | "StarterGui"
                | "StarterPlayer"
                | "Workspace"
        )
    );
    if known_service {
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

    let known_service = matches!(
        raw.first().map(String::as_str),
        Some(
            "Lighting"
                | "ReplicatedFirst"
                | "ReplicatedStorage"
                | "StarterGui"
                | "StarterPlayer"
                | "Workspace"
        )
    );
    if known_service {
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

fn normalized_path(path_segments: &[String], roblox_path: &str) -> Vec<String> {
    if path_segments.is_empty() {
        roblox_path.split('.').map(str::to_owned).collect()
    } else {
        path_segments.to_vec()
    }
}

fn rojo_file_path(item: &Prepared<'_>, has_children: bool) -> (PathBuf, PathBuf) {
    let mut base = PathBuf::new();
    for part in &item.parts[..item.parts.len().saturating_sub(1)] {
        base.push(part);
    }
    let name = item
        .parts
        .last()
        .cloned()
        .unwrap_or_else(|| "unnamed".to_owned());
    let suffix = match item.record.class_name.as_str() {
        "LocalScript" => ".client.luau",
        "Script" => ".server.luau",
        _ => ".luau",
    };

    if has_children {
        base.push(name);
        let containing_dir = base.clone();
        base.push(format!("init{suffix}"));
        (base, containing_dir)
    } else {
        let containing_dir = base.clone();
        base.push(format!("{name}{suffix}"));
        (base, containing_dir)
    }
}

fn resolve_source(manifest_path: &Path, record: &ScriptRecord) -> Option<PathBuf> {
    let manifest_dir = manifest_path.parent()?;
    let source_file = record.source_file.as_deref()?;
    let relative = PathBuf::from(source_file.replace('/', "\\"));
    let mut candidates = Vec::new();

    if relative.is_absolute() {
        candidates.push(relative.clone());
    }
    if let Some(workspace) = manifest_dir.parent() {
        candidates.push(workspace.join(&relative));
    }
    candidates.push(manifest_dir.join(&relative));
    if let Some(hash) = &record.bytecode_hash {
        candidates.push(manifest_dir.join("sources").join(format!("{hash}.luau")));
    }
    let root = manifest_dir.canonicalize().ok()?;
    candidates
        .into_iter()
        .filter_map(|candidate| candidate.canonicalize().ok())
        .find(|candidate| candidate.starts_with(&root) && candidate.is_file())
}

fn write_directory_metadata(src_root: &Path, relative_dir: &Path) -> Result<(), Box<dyn Error>> {
    let mut current = src_root.to_path_buf();
    for component in relative_dir.components() {
        current.push(component.as_os_str());
        fs::create_dir_all(&current)?;
        let meta = current.join("init.meta.json");
        if !meta.exists() {
            fs::write(meta, b"{\n  \"ignoreUnknownInstances\": true\n}\n")?;
        }
    }
    Ok(())
}

fn write_instance_metadata(instance_dir: &Path, class_name: &str) -> Result<(), Box<dyn Error>> {
    fs::create_dir_all(instance_dir)?;
    let meta_path = instance_dir.join("init.meta.json");
    let mut metadata = if meta_path.exists() {
        serde_json::from_slice::<serde_json::Value>(&fs::read(&meta_path)?)?
    } else {
        json!({})
    };

    let object = metadata
        .as_object_mut()
        .ok_or("instance metadata must be a JSON object")?;
    object.insert("className".to_owned(), json!(class_name));
    object.insert("ignoreUnknownInstances".to_owned(), json!(true));
    fs::write(&meta_path, serde_json::to_vec_pretty(&metadata)?)?;
    Ok(())
}

fn write_project_file(output_root: &Path, project_name: &str) -> Result<(), Box<dyn Error>> {
    let project = json!({
        "name": project_name,
        "tree": {
            "$className": "DataModel",
            "Lighting": service("Lighting", "src/Lighting"),
            "ReplicatedFirst": service("ReplicatedFirst", "src/ReplicatedFirst"),
            "ReplicatedStorage": service("ReplicatedStorage", "src/ReplicatedStorage"),
            "StarterGui": service("StarterGui", "src/StarterGui"),
            "StarterPlayer": {
                "$className": "StarterPlayer",
                "$ignoreUnknownInstances": true,
                "StarterCharacterScripts": service(
                    "StarterCharacterScripts",
                    "src/StarterPlayer/StarterCharacterScripts"
                ),
                "StarterPlayerScripts": service(
                    "StarterPlayerScripts",
                    "src/StarterPlayer/StarterPlayerScripts"
                )
            },
            "Workspace": service("Workspace", "src/Workspace")
        }
    });
    fs::write(
        output_root.join("default.project.json"),
        serde_json::to_vec_pretty(&project)?,
    )?;
    Ok(())
}

fn service(class_name: &str, path: &str) -> serde_json::Value {
    json!({
        "$className": class_name,
        "$ignoreUnknownInstances": true,
        "$path": path
    })
}

fn path_key(parts: &[String]) -> String {
    parts.join("\u{1f}")
}

fn add_hash_suffix(path: &Path, hash: &str) -> PathBuf {
    let parent = path.parent().unwrap_or_else(|| Path::new(""));
    let stem = path
        .file_stem()
        .and_then(|value| value.to_str())
        .unwrap_or("script");
    let extension = path
        .extension()
        .and_then(|value| value.to_str())
        .unwrap_or("luau");
    let short_hash: String = hash.chars().take(8).collect();
    parent.join(format!("{stem}__{short_hash}.{extension}"))
}

fn sanitize_component(value: &str) -> String {
    let mut result: String = value
        .chars()
        .map(|ch| {
            if ch.is_control() || matches!(ch, '<' | '>' | ':' | '"' | '/' | '\\' | '|' | '?' | '*')
            {
                '_'
            } else {
                ch
            }
        })
        .collect();
    result = result
        .trim()
        .trim_end_matches([' ', '.'])
        .chars()
        .take(100)
        .collect();
    if result.is_empty() {
        result.push_str("unnamed");
    }
    let upper = result.to_ascii_uppercase();
    let reserved = matches!(upper.as_str(), "CON" | "PRN" | "AUX" | "NUL")
        || upper
            .strip_prefix("COM")
            .and_then(|value| value.parse::<u8>().ok())
            .is_some_and(|number| (1..=9).contains(&number))
        || upper
            .strip_prefix("LPT")
            .and_then(|value| value.parse::<u8>().ok())
            .is_some_and(|number| (1..=9).contains(&number));
    if reserved {
        result.insert(0, '_');
    }
    result
}
