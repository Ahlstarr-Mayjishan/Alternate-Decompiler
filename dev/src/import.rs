//! Direct readers for portable AHL bundles and Roblox place/model files.
mod binary;
mod snapshot;
mod xml;
use crate::control::CancelToken;
use crate::tovek::{self, BytecodeJob, ResolveOptions};
use crate::{Node, Result, is_script};
use rbx_dom_weak::{WeakDom, types::Variant};
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, HashMap, HashSet},
    io::{BufRead, BufReader},
    path::{Path, PathBuf},
};

#[derive(Default, Clone, Debug)]
pub struct Summary {
    pub classes: BTreeMap<String, usize>,
    pub nodes: usize,
    pub missing_sources: usize,
    pub recoverable_bytecode: usize,
}
impl Summary {
    pub fn text(&self) -> String {
        let scripts: usize = ["Script", "LocalScript", "ModuleScript"]
            .iter()
            .map(|c| self.classes.get(*c).copied().unwrap_or(0))
            .sum();
        let remotes: usize = ["RemoteEvent", "RemoteFunction", "UnreliableRemoteEvent"]
            .iter()
            .map(|c| self.classes.get(*c).copied().unwrap_or(0))
            .sum();
        let bytecode_note = if self.recoverable_bytecode > 0 {
            format!(" ({} bytecode ready for Tovek)", self.recoverable_bytecode)
        } else {
            String::new()
        };
        format!(
            "{} nodes, {scripts} scripts, {remotes} remotes, {} scripts without source{bytecode_note}{}",
            self.nodes,
            self.missing_sources,
            if self
                .classes
                .keys()
                .any(|class| crate::needs_studio_archive(class))
            {
                "; runtime containers kept as editable archives"
            } else {
                ""
            }
        )
    }
}
#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct AhlNode {
    #[serde(flatten)]
    node: Node,
    source_id: Option<String>,
    #[serde(default)]
    properties: BTreeMap<String, Value>,
    #[serde(default)]
    bytecode_file: Option<String>,
    #[serde(default)]
    bytecode_hash: Option<String>,
    #[serde(default)]
    bytecode_roblox_encoded: Option<bool>,
}
#[derive(Clone, Debug)]
pub struct BytecodeRef {
    pub cache_key: String,
    pub path: PathBuf,
    pub roblox_encoded: bool,
}
#[derive(Deserialize)]
struct Ahl {
    #[serde(rename = "placeId", default)]
    place_id: u64,
    #[serde(rename = "gameContext", default)]
    game_context: Value,
    format: String,
    #[serde(rename = "formatVersion")]
    version: u64,
    #[serde(rename = "schemaVersion")]
    schema: u64,
    #[serde(rename = "hierarchyFormat")]
    hierarchy: String,
    nodes: Vec<AhlNode>,
    sources: Vec<AhlSource>,
}
#[derive(Deserialize)]
struct AhlSource {
    id: String,
    source: String,
}
pub struct Import {
    pub nodes: Vec<Node>,
    pub summary: Summary,
    sources: HashMap<String, std::sync::Arc<[u8]>>,
    properties: HashMap<String, BTreeMap<String, Value>>,
    bytecode_refs: HashMap<String, BytecodeRef>,
    export_root: Option<PathBuf>,
    cleanup: Value,
    place_id: u64,
    game_context: Value,
}
pub fn supported(path: &Path) -> bool {
    path.extension().and_then(|s| s.to_str()).is_some_and(|s| {
        matches!(
            s.to_ascii_lowercase().as_str(),
            "ahl" | "rbxlx" | "rbxmx" | "rbxl" | "rbxm"
        )
    })
}
pub fn read(path: &Path) -> Result<Import> {
    read_with_cancel(path, &CancelToken::default())
}
pub fn read_with_cancel(path: &Path, cancel: &CancelToken) -> Result<Import> {
    cancel.check()?;
    let extension = path
        .extension()
        .and_then(|s| s.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    match extension.as_str() {
        "ahl" => read_ahl(path, cancel),
        "rbxlx" | "rbxmx" | "rbxl" | "rbxm" => {
            // Some exporters use a binary extension for XML. Trust the file's
            // signature, keeping the original bytes and filename untouched.
            let input = cancel.open_input(path)?;
            let file_bytes = input.file_bytes()?;
            let mut reader = BufReader::new(input);
            if reader.fill_buf()?.starts_with(b"<roblox!") {
                from_dom(
                    rbx_binary::from_reader(binary::FrameReader::new(reader, file_bytes))?,
                    cancel,
                )
            } else {
                xml::read(path, cancel)
            }
        }
        _ => Err("Expected .ahl, .rbxlx, .rbxmx, .rbxl or .rbxm".into()),
    }
}
fn read_ahl(path: &Path, cancel: &CancelToken) -> Result<Import> {
    let file: Ahl = serde_json::from_reader(BufReader::new(cancel.open_input(path)?))?;
    if file.format != "potassium-ahl"
        || file.version != 1
        || file.schema != 2
        || file.hierarchy != "potassium-nodes-v2"
    {
        return Err("Unsupported AHL format/version".into());
    }
    let mut by_source = HashMap::new();
    for source in file.sources {
        cancel.check()?;
        if source.id.is_empty()
            || by_source
                .insert(
                    source.id,
                    std::sync::Arc::<[u8]>::from(source.source.into_bytes()),
                )
                .is_some()
        {
            return Err("Duplicate or empty AHL source ID".into());
        }
    }
    let export_root = path
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .and_then(|p| p.canonicalize().ok());
    let mut result = Import {
        nodes: Vec::new(),
        summary: Summary::default(),
        sources: HashMap::new(),
        properties: HashMap::new(),
        bytecode_refs: HashMap::new(),
        export_root: export_root.clone(),
        cleanup: Value::Null,
        place_id: file.place_id,
        game_context: file.game_context,
    };
    for item in file.nodes {
        cancel.check()?;
        if item.node.source_file.is_some() {
            return Err("AHL sources must be embedded; external sourceFile is not allowed".into());
        }
        let has_source = if let Some(id) = item.source_id {
            if !is_script(&item.node.class_name) {
                return Err("Source on a non-script AHL node".into());
            }
            result.sources.insert(
                item.node.id.clone(),
                by_source.get(&id).ok_or("Missing AHL source ID")?.clone(),
            );
            true
        } else {
            false
        };
        if !has_source
            && is_script(&item.node.class_name)
            && let Some(relative) = item.bytecode_file
            && let Some(root) = export_root.as_deref()
            && let Some(bc_path) = resolve_bytecode_under_root(root, &relative)?
        {
            let cache_key = item
                .bytecode_hash
                .filter(|h| !h.trim().is_empty())
                .unwrap_or_else(|| crate::tovek::content_cache_key(&bc_path));
            result.bytecode_refs.insert(
                item.node.id.clone(),
                BytecodeRef {
                    cache_key,
                    path: bc_path,
                    roblox_encoded: item.bytecode_roblox_encoded.unwrap_or(true),
                },
            );
        }
        validate_properties(&item.node.class_name, &item.properties)?;
        result
            .properties
            .insert(item.node.id.clone(), item.properties);
        result.nodes.push(item.node);
    }
    crate::validate_nodes_with_cancel(&result.nodes, cancel)?;
    if file.place_id == 1537690962 {
        result.cleanup = snapshot::clean_bss(
            &mut result.nodes,
            &mut result.sources,
            &mut result.properties,
            cancel,
        )?;
    }
    finish(result, cancel)
}
fn resolve_bytecode_under_root(root: &Path, relative: &str) -> Result<Option<PathBuf>> {
    let rel_path = Path::new(relative);
    if rel_path.is_absolute()
        || rel_path.components().any(|c| {
            matches!(
                c,
                std::path::Component::ParentDir
                    | std::path::Component::RootDir
                    | std::path::Component::Prefix(_)
            )
        })
    {
        return Err("AHL bytecodeFile escapes export directory".into());
    }
    let joined = root.join(relative.replace('/', std::path::MAIN_SEPARATOR_STR));
    if !joined.exists() {
        return Ok(None);
    }
    let canon = joined.canonicalize()?;
    if !canon.starts_with(root) {
        return Err("AHL bytecodeFile escapes export directory".into());
    }
    if canon.is_file() {
        Ok(Some(canon))
    } else {
        Ok(None)
    }
}
pub(crate) fn validate_properties(class: &str, props: &BTreeMap<String, Value>) -> Result<()> {
    for (name, value) in props {
        match name.as_str() {
            "Disabled" if matches!(class, "Script" | "LocalScript") && value.is_boolean() => {}
            "RunContext"
                if class == "Script"
                    && value.as_str().is_some_and(|s| {
                        matches!(s, "Legacy" | "Server" | "Client" | "Plugin")
                    }) => {}
            _ => {
                return Err(
                    format!("Unsupported or invalid script property {class}.{name}").into(),
                );
            }
        }
    }
    Ok(())
}
fn from_dom(dom: WeakDom, cancel: &CancelToken) -> Result<Import> {
    let mut result = Import {
        nodes: Vec::new(),
        summary: Summary::default(),
        sources: HashMap::new(),
        properties: HashMap::new(),
        bytecode_refs: HashMap::new(),
        export_root: None,
        cleanup: Value::Null,
        place_id: 0,
        game_context: Value::Null,
    };
    let mut stack: Vec<_> = dom
        .root()
        .children()
        .iter()
        .rev()
        .map(|r| (*r, None))
        .collect();
    while let Some((reference, parent_id)) = stack.pop() {
        cancel.check()?;
        let instance = dom
            .get_by_ref(reference)
            .ok_or("Invalid Roblox instance reference")?;
        let id = format!("n{:06x}", result.nodes.len());
        let class = instance.class.to_string();
        if is_script(&class)
            && let Some(Variant::String(source)) =
                instance.properties.get(&rbx_dom_weak::ustr("Source"))
        {
            result
                .sources
                .insert(id.clone(), std::sync::Arc::from(source.as_bytes()));
        }
        let mut props = BTreeMap::new();
        if matches!(class.as_str(), "Script" | "LocalScript")
            && let Some(Variant::Bool(value)) =
                instance.properties.get(&rbx_dom_weak::ustr("Disabled"))
        {
            props.insert("Disabled".to_owned(), json!(value));
        }
        if class == "Script"
            && let Some(Variant::Enum(value)) =
                instance.properties.get(&rbx_dom_weak::ustr("RunContext"))
        {
            let context = match value.to_u32() {
                0 => "Legacy",
                1 => "Server",
                2 => "Client",
                3 => "Plugin",
                _ => return Err("Unknown Script.RunContext".into()),
            };
            props.insert("RunContext".to_owned(), json!(context));
        }
        result.properties.insert(id.clone(), props);
        result.nodes.push(Node {
            id: id.clone(),
            parent_id,
            name: instance.name.clone(),
            class_name: class,
            source_file: None,
            status: None,
            error: None,
        });
        stack.extend(
            instance
                .children()
                .iter()
                .rev()
                .map(|r| (*r, Some(id.clone()))),
        );
    }
    // Match the tool's script workspace scope, adding remotes and their ancestors.
    let index: HashMap<_, _> = result
        .nodes
        .iter()
        .enumerate()
        .map(|(i, n)| (n.id.clone(), i))
        .collect();
    let mut keep = HashSet::new();
    for node in &result.nodes {
        cancel.check()?;
        if is_script(&node.class_name)
            || matches!(
                node.class_name.as_str(),
                "RemoteEvent" | "RemoteFunction" | "UnreliableRemoteEvent"
            )
        {
            let mut current = Some(node.id.as_str());
            while let Some(id) = current {
                if !keep.insert(id.to_owned()) {
                    break;
                }
                current = result.nodes[*index.get(id).ok_or("Missing parent")?]
                    .parent_id
                    .as_deref();
            }
        }
    }
    result.nodes.retain(|n| keep.contains(&n.id));
    result.sources.retain(|id, _| keep.contains(id));
    result.properties.retain(|id, _| keep.contains(id));
    finish(result, cancel)
}
fn finish(mut result: Import, cancel: &CancelToken) -> Result<Import> {
    crate::validate_nodes_with_cancel(&result.nodes, cancel)?;
    result.summary.nodes = result.nodes.len();
    result.summary.missing_sources = 0;
    result.summary.recoverable_bytecode = 0;
    result.summary.classes.clear();
    for n in &result.nodes {
        cancel.check()?;
        *result
            .summary
            .classes
            .entry(n.class_name.clone())
            .or_default() += 1;
        if is_script(&n.class_name) && !result.sources.contains_key(&n.id) {
            result.summary.missing_sources += 1;
            if result.bytecode_refs.contains_key(&n.id) {
                result.summary.recoverable_bytecode += 1;
            }
        }
    }
    Ok(result)
}

pub fn inspect(path: &Path) -> Result<String> {
    Ok(read(path)?.summary.text())
}
pub fn convert(path: &Path, output: &Path, name: &str) -> Result<String> {
    convert_with_progress(path, output, name, |_| {})
}
pub fn convert_with_progress(
    path: &Path,
    output: &Path,
    name: &str,
    progress: impl FnMut(&'static str),
) -> Result<String> {
    convert_with_cancel(path, output, name, &CancelToken::default(), progress)
}
pub fn convert_with_cancel(
    path: &Path,
    output: &Path,
    name: &str,
    cancel: &CancelToken,
    mut progress: impl FnMut(&'static str),
) -> Result<String> {
    let mut forward = |msg: &str| match msg {
        "Reading and validating the input file" => {
            progress("Reading and validating the input file")
        }
        "Writing script and remote workspace" => progress("Writing script and remote workspace"),
        _ => progress("Running offline Tovek decompiler"),
    };
    convert_with_options(
        path,
        output,
        name,
        cancel,
        &ResolveOptions::default(),
        Some(&mut forward),
    )
}

pub fn convert_with_options(
    path: &Path,
    output: &Path,
    name: &str,
    cancel: &CancelToken,
    tovek_options: &ResolveOptions,
    mut progress: Option<&mut dyn FnMut(&str)>,
) -> Result<String> {
    cancel.check()?;
    if let Some(cb) = progress.as_deref_mut() {
        cb("Reading and validating the input file");
    }
    let mut imported = read_with_cancel(path, cancel)?;
    let mut tovek_meta = Value::Null;
    let mut recovered_nodes = 0usize;

    if !imported.bytecode_refs.is_empty() && tovek_options.enabled {
        let jobs: Vec<BytecodeJob> = imported
            .bytecode_refs
            .values()
            .map(|r| BytecodeJob {
                cache_key: r.cache_key.clone(),
                bytecode_path: r.path.clone(),
                roblox_encoded: r.roblox_encoded,
            })
            .collect();
        let resolved = tovek::resolve_sources(
            &jobs,
            imported.export_root.as_deref(),
            tovek_options,
            cancel,
            progress
                .as_mut()
                .map(|cb| &mut **cb as &mut dyn FnMut(&str)),
        )?;
        for node in &mut imported.nodes {
            cancel.check()?;
            if imported.sources.contains_key(&node.id) {
                continue;
            }
            if let Some(bc_ref) = imported.bytecode_refs.get(&node.id) {
                if let Some(src) = resolved.sources.get(&bc_ref.cache_key) {
                    imported.sources.insert(node.id.clone(), src.bytes.clone());
                    node.status = Some(src.decompiler.clone());
                    node.error = None;
                    recovered_nodes += 1;
                } else if let Some(err) = resolved.errors.get(&bc_ref.cache_key) {
                    let prev = node.error.as_deref().unwrap_or("");
                    node.error = Some(if prev.is_empty() {
                        format!("Offline decompile: {err}")
                    } else {
                        format!("{prev} | offline decompile: {err}")
                    });
                }
            }
        }
        tovek_meta = tovek::summary_json(&resolved.summary);
        imported = finish(imported, cancel)?;
    }

    if let Some(cb) = progress {
        cb("Writing script and remote workspace");
    }
    crate::write_hierarchy_with_cancel(
        &imported.nodes,
        &imported.sources,
        &imported.properties,
        output,
        name,
        json!({
            "inputFormat": path.extension().unwrap_or_default().to_string_lossy(),
            "placeId": imported.place_id,
            "gameContext": imported.game_context,
            "snapshotCleanup": imported.cleanup,
            "tovek": tovek_meta,
            "tovekFilled": recovered_nodes,
            "note": "Script/remote workspace. Snapshot cleanup and offline Tovek recovery, when applied, are recorded in snapshotCleanup and tovek. Other scene data and properties are not converted."
        }),
        cancel,
    )?;
    if recovered_nodes > 0 {
        Ok(format!(
            "Created workspace (Tovek recovered {recovered_nodes} scripts): {}",
            imported.summary.text()
        ))
    } else {
        Ok(format!("Created workspace: {}", imported.summary.text()))
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    #[test]
    fn duplicated_sources_share_storage_after_decode() {
        let temp = std::env::temp_dir().join(format!("ahl-shared-{}.ahl", std::process::id()));
        let bundle = json!({"format":"potassium-ahl","formatVersion":1,"schemaVersion":2,"hierarchyFormat":"potassium-nodes-v2",
            "nodes":[{"id":"a","name":"Same","className":"ModuleScript","sourceId":"code"},{"id":"b","name":"Same","className":"ModuleScript","sourceId":"code"}],
            "sources":[{"id":"code","source":"return 42"}]});
        fs::write(&temp, serde_json::to_vec(&bundle).unwrap()).unwrap();
        let imported = read(&temp).unwrap();
        fs::remove_file(temp).unwrap();
        assert!(std::sync::Arc::ptr_eq(
            &imported.sources["a"],
            &imported.sources["b"]
        ));
        assert_eq!(imported.summary.classes["ModuleScript"], 2);
    }
}
