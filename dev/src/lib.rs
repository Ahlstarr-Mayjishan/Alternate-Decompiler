pub mod bytecode;
pub mod control;
pub mod decompile_polish;
pub mod diagnostics;
pub mod import;
pub mod native_export;
#[cfg(windows)]
pub mod process;
pub mod tovek;
use control::CancelToken;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, HashMap},
    fs,
    path::{Path, PathBuf},
};
pub type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
#[derive(Clone, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Node {
    pub id: String,
    pub parent_id: Option<String>,
    pub name: String,
    pub class_name: String,
    pub source_file: Option<String>,
    pub status: Option<String>,
    pub error: Option<String>,
}
#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct ManifestReport {
    schema_version: u64,
    hierarchy_format: String,
    place_id: u64,
    nodes: Vec<ManifestNode>,
}
#[derive(Deserialize)]
struct ManifestNode {
    #[serde(flatten)]
    node: Node,
    #[serde(default)]
    properties: BTreeMap<String, Value>,
}
struct Report {
    place_id: u64,
    nodes: Vec<Node>,
    properties: HashMap<String, BTreeMap<String, Value>>,
}
fn validate_report(report: ManifestReport, cancel: &CancelToken) -> Result<Report> {
    if report.schema_version != 2 || report.hierarchy_format != "potassium-nodes-v2" {
        return Err("Unsupported hierarchy format; expected potassium-nodes-v2".into());
    }
    if report.nodes.len() > 200_000 {
        return Err("Input exceeds 200000 nodes".into());
    }
    let mut nodes = Vec::with_capacity(report.nodes.len());
    let mut properties = HashMap::new();
    for entry in report.nodes {
        cancel.check()?;
        import::validate_properties(&entry.node.class_name, &entry.properties)?;
        if !entry.properties.is_empty() {
            properties.insert(entry.node.id.clone(), entry.properties);
        }
        nodes.push(entry.node);
    }
    validate_nodes_with_cancel(&nodes, cancel)?;
    Ok(Report {
        place_id: report.place_id,
        nodes,
        properties,
    })
}
fn read_with_cancel(path: &Path, cancel: &CancelToken) -> Result<Report> {
    cancel.check()?;
    let report = serde_json::from_reader(std::io::BufReader::new(cancel.open_input(path)?))?;
    validate_report(report, cancel)
}
pub(crate) fn validate_nodes_with_cancel(nodes: &[Node], cancel: &CancelToken) -> Result<()> {
    if nodes.len() > 200_000 {
        return Err("Input exceeds 200000 nodes".into());
    }
    let mut by_id = HashMap::new();
    for (i, n) in nodes.iter().enumerate() {
        cancel.check()?;
        if n.id.is_empty() || n.class_name.is_empty() || by_id.insert(n.id.clone(), i).is_some() {
            return Err("Empty/duplicate node ID or empty class".into());
        }
        if n.source_file.is_some() && !is_script(&n.class_name) {
            return Err("Source on a non-script node".into());
        }
    }
    // Shared ancestors need validation only once. Zero means unvisited, while
    // completed entries store their root-inclusive depth (at most 128).
    let mut depths = vec![0_usize; nodes.len()];
    let mut visiting = vec![false; nodes.len()];
    let mut path = Vec::with_capacity(128);
    for (index, n) in nodes.iter().enumerate() {
        cancel.check()?;
        let mut current = index;
        path.clear();
        let mut depth;
        loop {
            cancel.check()?;
            if visiting[current] {
                return Err("Hierarchy cycle".into());
            }
            if depths[current] != 0 {
                depth = depths[current];
                if path.len() + depth > 128 {
                    return Err("Hierarchy exceeds 128 levels".into());
                }
                break;
            }
            visiting[current] = true;
            path.push(current);
            if path.len() > 128 {
                return Err("Hierarchy exceeds 128 levels".into());
            }
            match &nodes[current].parent_id {
                None => {
                    depth = 0;
                    break;
                }
                Some(id) => {
                    current = *by_id.get(id).ok_or_else(|| {
                        format!("Missing parent ID '{id}' referenced by '{}'", n.id)
                    })?;
                }
            }
        }
        for &entry in path.iter().rev() {
            depth += 1;
            depths[entry] = depth;
            visiting[entry] = false;
        }
    }
    Ok(())
}
fn is_script(c: &str) -> bool {
    matches!(c, "ModuleScript" | "Script" | "LocalScript")
}
pub(crate) fn needs_studio_archive(class: &str) -> bool {
    matches!(class, "RobloxReplicatedStorage" | "Player" | "PlayerGui")
}
fn write_json(path: &Path, value: &Value, cancel: &CancelToken) -> Result<()> {
    use std::io::Write;
    let mut writer = cancel.writer(std::io::BufWriter::new(fs::File::create(path)?));
    serde_json::to_writer_pretty(&mut writer, value)?;
    writer.flush()?;
    Ok(())
}
// A manifest can name the same source with several relative aliases. Resolve
// each unique spelling once, then share bytes by canonical path. Plan metadata
// before loading any source so excessive totals fail without buffering a prefix.
struct SourcePlan {
    files: Vec<PathBuf>,
    references: HashMap<String, usize>,
    limit: u64,
}
impl SourcePlan {
    fn new(root: &Path, nodes: &[Node], cancel: &CancelToken, limit: u64) -> Result<Self> {
        let mut files = Vec::new();
        let mut references = HashMap::new();
        let mut spellings = HashMap::new();
        let mut canonical = HashMap::new();
        let mut total = 0_u64;
        for node in nodes {
            cancel.check()?;
            let Some(value) = &node.source_file else {
                continue;
            };
            let index = if let Some(index) = spellings.get(value) {
                *index
            } else {
                let path = source_path(root, value, cancel)?;
                let index = if let Some(index) = canonical.get(&path) {
                    *index
                } else {
                    let bytes = cancel.open_input(&path)?.file_bytes()?;
                    if bytes > limit.saturating_sub(total) {
                        return Err(Self::budget_error(limit, &path).into());
                    }
                    total += bytes;
                    let index = files.len();
                    canonical.insert(path.clone(), index);
                    files.push(path);
                    index
                };
                spellings.insert(value.clone(), index);
                index
            };
            references.insert(node.id.clone(), index);
        }
        Ok(Self {
            files,
            references,
            limit,
        })
    }
    fn budget_size(limit: u64) -> String {
        if limit.is_multiple_of(1024 * 1024) {
            format!("{} MiB", limit / (1024 * 1024))
        } else {
            format!("{limit} byte")
        }
    }
    fn budget_error(limit: u64, path: &Path) -> String {
        format!(
            "Manifest sources exceed the supported {} total source limit: {}",
            Self::budget_size(limit),
            path.display()
        )
    }
    fn visit(&self, cancel: &CancelToken, mut visitor: impl FnMut(Vec<u8>)) -> Result<()> {
        let mut remaining = self.limit;
        for path in &self.files {
            cancel.check()?;
            // Metadata was only a preflight. Bound this newly opened handle
            // and the stream by the remaining budget if files changed or grew.
            let bytes = cancel
                .read_file_with_limit(path, remaining)
                .map_err(|error| format!("Could not read manifest source {} within the {} total source limit; {error}", path.display(), Self::budget_size(self.limit)))?;
            std::str::from_utf8(&bytes).map_err(|error| {
                format!("Source is not valid utf-8: {}: {error}", path.display())
            })?;
            remaining -= bytes.len() as u64;
            visitor(bytes);
        }
        Ok(())
    }
    fn load(&self, cancel: &CancelToken) -> Result<HashMap<String, std::sync::Arc<[u8]>>> {
        let mut loaded: Vec<std::sync::Arc<[u8]>> = Vec::with_capacity(self.files.len());
        self.visit(cancel, |bytes| loaded.push(bytes.into()))?;
        Ok(self
            .references
            .iter()
            .map(|(id, index)| (id.clone(), loaded[*index].clone()))
            .collect())
    }
}

fn source_path(root: &Path, value: &str, cancel: &CancelToken) -> Result<PathBuf> {
    cancel.check()?;
    let normalized = value.replace('\\', "/");
    if normalized.split('/').any(|c| c == ".." || c.contains(':'))
        || Path::new(&normalized).is_absolute()
    {
        return Err("Source must be a relative path inside the export".into());
    }
    let path = root.join(normalized).canonicalize()?;
    if !path.starts_with(root) {
        return Err("Source escapes export directory".into());
    }
    Ok(path)
}

pub fn inspect(path: &Path) -> Result<String> {
    inspect_with_cancel(path, &CancelToken::default())
}
pub fn inspect_with_cancel(path: &Path, cancel: &CancelToken) -> Result<String> {
    cancel.check()?;
    if native_export::is_native_export(path) {
        return native_export::inspect(path, cancel);
    }
    if path.is_dir() && path.join("export.ahl").is_file() {
        return Ok(import::read_with_cancel(&path.join("export.ahl"), cancel)?
            .summary
            .text());
    }
    if import::supported(path) {
        return Ok(import::read_with_cancel(path, cancel)?.summary.text());
    }
    if path.is_dir() {
        return Err(
            "Not a supported export folder (expected export.ahl, manifest.partial.jsonl, or native manifest.json)"
                .into(),
        );
    }
    Ok(inspect_manifest_with_cancel(path, cancel)?.0)
}
pub fn read_json_with_cancel(path: &Path, cancel: &CancelToken) -> Result<Value> {
    Ok(serde_json::from_reader(std::io::BufReader::new(
        cancel.open_input(path)?,
    ))?)
}
/// Validate one parsed manifest and return it for the background preview counts.
pub fn inspect_manifest_with_cancel(path: &Path, cancel: &CancelToken) -> Result<(String, Value)> {
    cancel.check()?;
    let value = read_json_with_cancel(path, cancel)?;
    if value
        .get("schemaVersion")
        .and_then(Value::as_u64)
        .unwrap_or(1)
        == 1
    {
        let summary = format!(
            "Legacy v1: {} scripts; ancestor classes/duplicate identities unavailable",
            value["scripts"]
                .as_array()
                .ok_or("scripts must be an array")?
                .len()
        );
        return Ok((summary, value));
    }
    let report = validate_report(ManifestReport::deserialize(&value)?, cancel)?;
    let root = path
        .parent()
        .ok_or("Manifest has no parent")?
        .canonicalize()?;
    let mut scripts = 0;
    let mut missing = 0;
    for n in &report.nodes {
        cancel.check()?;
        if is_script(&n.class_name) {
            scripts += 1;
            if n.source_file.is_none() {
                missing += 1;
            }
        }
    }
    SourcePlan::new(&root, &report.nodes, cancel, control::MAX_INPUT_BYTES)?
        .visit(cancel, |_| {})?;
    Ok((
        format!(
            "Hierarchy v2: {} nodes, {scripts} scripts, {missing} scripts without source",
            report.nodes.len()
        ),
        value,
    ))
}
pub fn convert(path: &Path, output: &Path, name: &str) -> Result<()> {
    convert_with_cancel(path, output, name, &CancelToken::default())
}
pub fn convert_with_cancel(
    path: &Path,
    output: &Path,
    name: &str,
    cancel: &CancelToken,
) -> Result<()> {
    println!(
        "{}",
        convert_result_with_cancel(path, output, name, cancel)?
    );
    Ok(())
}
pub fn convert_result_with_cancel(
    path: &Path,
    output: &Path,
    name: &str,
    cancel: &CancelToken,
) -> Result<String> {
    convert_result_with_cancel_and_app(path, output, name, cancel, None)
}

/// Same as [`convert_result_with_cancel`], with an optional application directory
/// used to locate Tovek config / supervised logs.
pub fn convert_result_with_cancel_and_app(
    path: &Path,
    output: &Path,
    name: &str,
    cancel: &CancelToken,
    application: Option<&Path>,
) -> Result<String> {
    let options = tovek::ResolveOptions {
        enabled: true,
        allow_auto_update: true,
        application_dir: application.map(Path::to_path_buf),
    };
    convert_result_with_options(path, output, name, cancel, &options, None)
}

pub fn convert_result_with_options(
    path: &Path,
    output: &Path,
    name: &str,
    cancel: &CancelToken,
    tovek_options: &tovek::ResolveOptions,
    progress: Option<&mut dyn FnMut(&str)>,
) -> Result<String> {
    cancel.check()?;
    if native_export::is_native_export(path) {
        return native_export::convert_with_options(
            path,
            output,
            name,
            cancel,
            tovek_options,
            progress,
        );
    }
    if path.is_dir() && path.join("export.ahl").is_file() {
        return import::convert_with_options(
            &path.join("export.ahl"),
            output,
            name,
            cancel,
            tovek_options,
            progress,
        );
    }
    if import::supported(path) {
        return import::convert_with_options(path, output, name, cancel, tovek_options, progress);
    }
    let report = read_with_cancel(path, cancel)?;
    let root = path
        .parent()
        .ok_or("Manifest has no parent")?
        .canonicalize()?;
    let sources =
        SourcePlan::new(&root, &report.nodes, cancel, control::MAX_INPUT_BYTES)?.load(cancel)?;
    write_hierarchy_with_cancel(
        &report.nodes,
        &sources,
        &report.properties,
        output,
        name,
        json!({"placeId": report.place_id,
        "note":"Exact exported ancestry. Missing sources are empty placeholders. Exported script Disabled and RunContext properties are preserved; other scene properties are not converted."}),
        cancel,
    )?;
    Ok(format!(
        "Created hierarchy project: {} nodes, {} sources",
        report.nodes.len(),
        sources.len()
    ))
}

/// Owns one newly created sibling staging folder. Only a successful publish
/// makes its content visible as the requested workspace.
pub struct OutputTransaction {
    staging: PathBuf,
    output: PathBuf,
    empty_existed: bool,
}
impl Drop for OutputTransaction {
    fn drop(&mut self) {
        if self.staging.exists() {
            let _ = fs::remove_dir_all(&self.staging);
        }
    }
}
impl OutputTransaction {
    pub fn new(output: &Path) -> Result<Self> {
        let parent = output
            .parent()
            .filter(|p| !p.as_os_str().is_empty())
            .unwrap_or(Path::new("."));
        // Nested destinations like `outA/ws` are valid; create missing parents only.
        if parent != Path::new(".") {
            fs::create_dir_all(parent)?;
        }
        let parent = parent.canonicalize()?;
        let output = parent.join(
            output
                .file_name()
                .ok_or("Destination needs a folder name")?,
        );
        let empty_existed = output.exists();
        if let Ok(info) = fs::symlink_metadata(&output)
            && (info.file_type().is_symlink()
                || !info.is_dir()
                || fs::read_dir(&output)?.next().is_some())
        {
            return Err(
            "Destination must be a new or empty directory; existing files are never overwritten"
                .into(),
        );
        }
        use std::sync::atomic::{AtomicU64, Ordering};
        static NEXT: AtomicU64 = AtomicU64::new(0);
        let staging = loop {
            let candidate = parent.join(format!(
                ".potassium-stage-{}-{}",
                std::process::id(),
                NEXT.fetch_add(1, Ordering::Relaxed)
            ));
            match fs::create_dir(&candidate) {
                Ok(()) => break candidate,
                Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => continue,
                Err(e) => return Err(e.into()),
            }
        };
        Ok(Self {
            staging,
            output,
            empty_existed,
        })
    }
    pub fn path(&self) -> &Path {
        &self.staging
    }
    fn cleanup(&self) -> Result<()> {
        if self.staging.exists() {
            fs::remove_dir_all(&self.staging).map_err(|error| format!("Could not remove owned staging {}: {error}. Close programs using it and retry.", self.staging.display()))?;
        }
        Ok(())
    }
    pub fn abort(self) -> Result<()> {
        self.cleanup()
    }
    pub fn publish(self, cancel: &CancelToken) -> Result<()> {
        self.publish_path(None, cancel)
    }
    /// A supervised legacy converter writes inside our staging directory so
    /// an abrupt child termination cannot leave its own staging data elsewhere.
    pub fn publish_subdir(self, child: &str, cancel: &CancelToken) -> Result<()> {
        let mut components = Path::new(child).components();
        if !matches!(components.next(), Some(std::path::Component::Normal(_)))
            || components.next().is_some()
        {
            return Err("Invalid staging child directory".into());
        }
        let path = self.staging.join(child);
        let info = fs::symlink_metadata(&path)?;
        if !info.is_dir() || info.file_type().is_symlink() {
            return Err("Converter workspace is not a regular directory".into());
        }
        self.publish_path(Some(path), cancel)
    }
    fn publish_path(self, staged_child: Option<PathBuf>, cancel: &CancelToken) -> Result<()> {
        if let Err(error) = cancel.check() {
            self.cleanup()?;
            return Err(error);
        }
        // remove_dir fails if new files appeared in the chosen empty target.
        if self.empty_existed
            && let Err(error) = fs::remove_dir(&self.output)
        {
            self.cleanup()?;
            return Err(error.into());
        }
        if let Err(error) = fs::rename(
            staged_child.as_deref().unwrap_or(&self.staging),
            &self.output,
        ) {
            if self.empty_existed && !self.output.exists() {
                let _ = fs::create_dir(&self.output);
            }
            self.cleanup()?;
            return Err(error.into());
        }
        Ok(())
    }
}
pub(crate) fn write_hierarchy_with_cancel(
    nodes: &[Node],
    sources: &HashMap<String, std::sync::Arc<[u8]>>,
    properties: &HashMap<String, BTreeMap<String, Value>>,
    output: &Path,
    name: &str,
    metadata: Value,
    cancel: &CancelToken,
) -> Result<()> {
    validate_nodes_with_cancel(nodes, cancel)?;
    let transaction = OutputTransaction::new(output)?;
    let written = (|| -> Result<()> {
        let staging = transaction.path();
        let ids: HashMap<_, _> = nodes
            .iter()
            .enumerate()
            .map(|(i, n)| (n.id.as_str(), i))
            .collect();
        let mut children = vec![Vec::new(); nodes.len()];
        let mut roots = Vec::new();
        for (i, n) in nodes.iter().enumerate() {
            cancel.check()?;
            if let Some(id) = &n.parent_id {
                children[*ids.get(id.as_str()).ok_or("Missing parent ID")?].push(i);
            } else {
                roots.push(i);
            }
        }
        fs::create_dir(staging.join("src"))?;
        let mut writer = HierarchyWriter {
            nodes,
            sources,
            properties,
            children,
            root: staging,
            mapping: Vec::new(),
            cancel,
        };
        for index in roots {
            writer.emit(index, &staging.join("src"))?;
        }
        write_json(
            &staging.join("default.project.json"),
            &json!({"name": name,"tree":{"$className":"DataModel","$path":"src","$ignoreUnknownInstances":true}}),
            cancel,
        )?;
        let mut manifest = metadata;
        manifest["schemaVersion"] = json!(2);
        manifest["studioCompatibility"] = Value::Array(writer.mapping.iter().filter_map(|node| {
            node.get("studioClassName").map(|class| json!({"id":node["id"],"originalClassName":node["className"],"studioClassName":class,"mode":"editable-archive"}))
        }).collect());
        if manifest["studioCompatibility"]
            .as_array()
            .is_some_and(|items| !items.is_empty())
        {
            let note = manifest["note"].as_str().unwrap_or("");
            manifest["note"] = json!(format!(
                "{note} Runtime-only containers are editable Folder archives; original identities remain in nodes and studioCompatibility."
            ));
        }
        manifest["nodes"] = Value::Array(writer.mapping);
        manifest["scriptsWithoutSource"] = json!(
            nodes
                .iter()
                .filter(|n| is_script(&n.class_name) && !sources.contains_key(&n.id))
                .count()
        );
        write_json(
            &staging.join("studio-import-manifest.json"),
            &manifest,
            cancel,
        )?;
        Ok(())
    })();
    if let Err(error) = written {
        return match transaction.abort() {
            Ok(()) => Err(error),
            Err(cleanup) => Err(format!("{error}; {cleanup}").into()),
        };
    }
    transaction.publish(cancel)
}
struct HierarchyWriter<'a> {
    nodes: &'a [Node],
    sources: &'a HashMap<String, std::sync::Arc<[u8]>>,
    properties: &'a HashMap<String, BTreeMap<String, Value>>,
    children: Vec<Vec<usize>>,
    root: &'a Path,
    mapping: Vec<Value>,
    cancel: &'a CancelToken,
}
impl HierarchyWriter<'_> {
    fn emit(&mut self, index: usize, parent: &Path) -> Result<()> {
        self.cancel.check()?;
        let node = &self.nodes[index];
        let dir = parent.join(format!("n{index:x}"));
        let body = dir.join("b");
        // Keep the package extractable with ordinary Windows tools.
        if body
            .join("default.project.json")
            .as_os_str()
            .to_string_lossy()
            .encode_utf16()
            .count()
            > 245
        {
            return Err(
                "Output hierarchy path is too long; choose a shorter destination or reduce nesting"
                    .into(),
            );
        }
        fs::create_dir_all(&body)?;
        let mut tree = json!({"$path":"b","$ignoreUnknownInstances":true});
        let mut rojo_file: Option<PathBuf> = None;
        if is_script(&node.class_name) {
            let filename = match node.class_name.as_str() {
                "Script" => "init.server.luau",
                "LocalScript" => "init.client.luau",
                _ => "init.luau",
            };
            let file = body.join(filename);
            let content = self
                .sources
                .get(&node.id)
                .map(|source| source.as_ref())
                .unwrap_or(b"-- Source unavailable in export.\n");
            use std::io::Write;
            let mut output = fs::File::create(&file)?;
            for chunk in content.chunks(64 * 1024) {
                self.cancel.check()?;
                output.write_all(chunk)?;
            }
            rojo_file = Some(file.strip_prefix(self.root)?.to_path_buf());
        } else if needs_studio_archive(&node.class_name) {
            // Studio discards these runtime-only containers and their children.
            // Preserve its contents as an editable archive, while the manifest
            // retains the original identity. A lookalike Folder is unchanged.
            tree["$className"] = json!("Folder");
            tree["$attributes"] =
                json!({"PotassiumOriginalClass":node.class_name,"PotassiumStudioArchive":true});
        } else {
            tree["$className"] = json!(node.class_name);
        }
        if let Some(properties) = self.properties.get(&node.id)
            && !properties.is_empty()
        {
            tree["$properties"] = json!(properties);
        }
        write_json(
            &dir.join("default.project.json"),
            &json!({"name":node.name,"tree":tree}),
            self.cancel,
        )?;
        let mut mapped = json!({"id":node.id,"parentId":node.parent_id,"name":node.name,"className":node.class_name,"rojoFile":rojo_file,"sourceFile":node.source_file,"status":node.status,"error":node.error});
        if needs_studio_archive(&node.class_name) {
            mapped["studioClassName"] = json!("Folder");
        }
        self.mapping.push(mapped);
        for child in self.children[index].clone() {
            self.emit(child, &body)?;
        }
        Ok(())
    }
}

#[cfg(test)]
mod resilience_tests {
    use super::*;
    use std::sync::{
        Arc,
        atomic::{AtomicU64, Ordering},
    };
    struct Temp(PathBuf);
    impl Temp {
        fn new() -> Self {
            static NEXT: AtomicU64 = AtomicU64::new(0);
            let path = std::env::temp_dir().join(format!(
                "potassium-resilience-{}-{}",
                std::process::id(),
                NEXT.fetch_add(1, Ordering::Relaxed)
            ));
            fs::create_dir(&path).unwrap();
            Self(path)
        }
    }
    impl Drop for Temp {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }
    fn node(id: usize) -> Node {
        Node {
            id: format!("n{id}"),
            parent_id: None,
            name: format!("Script {id}"),
            class_name: "ModuleScript".to_owned(),
            source_file: None,
            status: None,
            error: None,
        }
    }

    #[test]
    fn hierarchy_depth_cache_preserves_boundaries_and_forward_parents() {
        let cancel = CancelToken::default();
        let mut nodes: Vec<_> = (0..128).map(node).collect();
        for i in 1..128 {
            nodes[i].parent_id = Some(nodes[i - 1].id.clone());
        }
        nodes.reverse();
        validate_nodes_with_cancel(&nodes, &cancel).unwrap();
        // This leaf reaches an already memoized ancestor at the depth limit.
        let mut leaf = node(128);
        leaf.parent_id = Some("n127".into());
        nodes.push(leaf);
        assert_eq!(
            validate_nodes_with_cancel(&nodes, &cancel)
                .unwrap_err()
                .to_string(),
            "Hierarchy exceeds 128 levels"
        );
        nodes.pop();
        nodes[127].parent_id = Some("n127".into());
        assert_eq!(
            validate_nodes_with_cancel(&nodes, &cancel)
                .unwrap_err()
                .to_string(),
            "Hierarchy cycle"
        );
        nodes[127].parent_id = Some("absent".into());
        assert!(
            validate_nodes_with_cancel(&nodes, &cancel)
                .unwrap_err()
                .to_string()
                .starts_with("Missing parent ID")
        );
        cancel.cancel();
        assert!(validate_nodes_with_cancel(&nodes, &cancel).is_err());
    }

    #[test]
    fn manifest_relative_aliases_share_source_bytes_and_charge_budget_once() {
        let temp = Temp::new();
        fs::write(temp.0.join("source.luau"), b"return 42").unwrap();
        let mut nodes: Vec<_> = (0..4).map(node).collect();
        for (n, path) in nodes.iter_mut().zip([
            "source.luau",
            "./source.luau",
            ".\\source.luau",
            "././source.luau",
        ]) {
            n.source_file = Some(path.to_owned());
        }
        let token = CancelToken::default();
        let plan = SourcePlan::new(&temp.0.canonicalize().unwrap(), &nodes, &token, 9).unwrap();
        assert_eq!(plan.files.len(), 1);
        let sources = plan.load(&token).unwrap();
        assert_eq!(sources.len(), 4);
        for bytes in sources.values() {
            assert_eq!(bytes.as_ref(), b"return 42");
            assert!(Arc::ptr_eq(bytes, &sources["n0"]));
        }
    }

    #[test]
    fn manifest_total_budget_rejects_before_reading_sources_and_charges_distinct_files() {
        let temp = Temp::new();
        // Invalid UTF-8 proves budget preflight precedes content validation.
        fs::write(temp.0.join("a.luau"), [255; 6]).unwrap();
        fs::write(temp.0.join("b.luau"), [255; 6]).unwrap();
        let mut nodes: Vec<_> = (0..2).map(node).collect();
        nodes[0].source_file = Some("a.luau".to_owned());
        nodes[1].source_file = Some("b.luau".to_owned());
        let error = SourcePlan::new(
            &temp.0.canonicalize().unwrap(),
            &nodes,
            &CancelToken::default(),
            10,
        )
        .err()
        .unwrap()
        .to_string();
        assert!(error.contains("10 byte total source limit"), "{error}");
        assert!(error.contains("b.luau"), "{error}");
    }

    #[test]
    fn manifest_budget_enforces_actual_bytes_when_sources_change_after_preflight() {
        let temp = Temp::new();
        fs::write(temp.0.join("a.luau"), b"aaaa").unwrap();
        fs::write(temp.0.join("b.luau"), b"bbbb").unwrap();
        let mut nodes: Vec<_> = (0..2).map(node).collect();
        nodes[0].source_file = Some("a.luau".to_owned());
        nodes[1].source_file = Some("b.luau".to_owned());
        let token = CancelToken::default();
        let plan = SourcePlan::new(&temp.0.canonicalize().unwrap(), &nodes, &token, 8).unwrap();
        let mut visits = 0;
        let error = plan
            .visit(&token, |_| {
                visits += 1;
                fs::write(temp.0.join("b.luau"), b"bbbbb").unwrap();
            })
            .unwrap_err()
            .to_string();
        assert_eq!(visits, 1);
        assert!(error.contains("8 byte total source limit"), "{error}");
        assert!(error.contains("4 byte limit"), "{error}");
        // Shrinking sources releases their actual bytes, allowing another file
        // to grow within the same total budget without truncating it.
        fs::write(temp.0.join("a.luau"), b"aaa").unwrap();
        let sources = plan.load(&token).unwrap();
        assert_eq!(sources["n0"].as_ref(), b"aaa");
        assert_eq!(sources["n1"].as_ref(), b"bbbbb");
    }

    #[test]
    fn manifest_source_plan_keeps_path_utf8_regular_file_and_cancel_validation() {
        let temp = Temp::new();
        let root = temp.0.canonicalize().unwrap();
        let mut n = node(0);
        let token = CancelToken::default();
        for value in [
            "../source.luau",
            "C:/source.luau",
            "..\\source.luau",
            "/source.luau",
        ] {
            n.source_file = Some(value.to_owned());
            assert!(SourcePlan::new(&root, &[n.clone()], &token, 8).is_err());
        }
        n.source_file = Some(".".to_owned());
        assert!(SourcePlan::new(&root, &[n.clone()], &token, 8).is_err());
        fs::write(root.join("source.luau"), [255]).unwrap();
        n.source_file = Some("source.luau".to_owned());
        let plan = SourcePlan::new(&root, &[n], &token, 8).unwrap();
        assert!(plan.load(&token).unwrap_err().to_string().contains("utf-8"));
        token.cancel();
        assert!(
            plan.load(&token)
                .unwrap_err()
                .to_string()
                .contains("cancelled")
        );
    }

    #[test]
    fn cancellation_during_writes_removes_only_owned_staging_and_can_retry() {
        let temp = Temp::new();
        let target = temp.0.join("project");
        fs::create_dir(&target).unwrap();
        fs::write(temp.0.join("neighbor.txt"), b"keep").unwrap();
        let token = CancelToken::default();
        let observer = token.clone();
        let parent = temp.0.clone();
        let watcher = std::thread::spawn(move || {
            let start = std::time::Instant::now();
            while start.elapsed() < std::time::Duration::from_secs(5) {
                for item in fs::read_dir(&parent).unwrap().flatten() {
                    if item
                        .file_name()
                        .to_string_lossy()
                        .starts_with(".potassium-stage-")
                        && item.path().join("src/n0/b/init.luau").exists()
                    {
                        observer.cancel();
                        return true;
                    }
                }
                std::thread::sleep(std::time::Duration::from_millis(1));
            }
            observer.cancel();
            false
        });
        let nodes: Vec<_> = (0..2000).map(node).collect();
        let shared: Arc<[u8]> = vec![b'a'; 128 * 1024].into();
        let sources = nodes
            .iter()
            .map(|node| (node.id.clone(), shared.clone()))
            .collect();
        let result = write_hierarchy_with_cancel(
            &nodes,
            &sources,
            &HashMap::new(),
            &target,
            "test",
            json!({}),
            &token,
        );
        assert!(
            watcher.join().unwrap(),
            "cancellation must be requested after actual staged writes"
        );
        assert!(result.unwrap_err().to_string().contains("cancelled"));
        assert_eq!(fs::read_dir(&target).unwrap().count(), 0);
        assert_eq!(fs::read(temp.0.join("neighbor.txt")).unwrap(), b"keep");
        assert_eq!(fs::read_dir(&temp.0).unwrap().count(), 2);
        write_hierarchy_with_cancel(
            &nodes[..1],
            &sources,
            &HashMap::new(),
            &target,
            "retry",
            json!({}),
            &CancelToken::default(),
        )
        .unwrap();
        assert!(target.join("default.project.json").is_file());
    }

    #[test]
    fn actual_io_error_after_partial_staged_writes_keeps_target_empty() {
        let temp = Temp::new();
        let target = temp.0.join("project");
        fs::create_dir(&target).unwrap();
        let transaction = OutputTransaction::new(&target).unwrap();
        let staged = transaction.path().to_path_buf();
        fs::create_dir(staged.join("src")).unwrap();
        let nodes = vec![node(0), node(1)];
        let sources = HashMap::new();
        let properties = HashMap::new();
        let token = CancelToken::default();
        let mut writer = HierarchyWriter {
            nodes: &nodes,
            sources: &sources,
            properties: &properties,
            children: vec![Vec::new(); 2],
            root: &staged,
            mapping: Vec::new(),
            cancel: &token,
        };
        writer.emit(0, &staged.join("src")).unwrap();
        fs::write(staged.join("src/n1"), b"filesystem obstacle").unwrap();
        assert!(writer.emit(1, &staged.join("src")).is_err());
        transaction.abort().unwrap();
        assert!(!staged.exists());
        assert_eq!(fs::read_dir(target).unwrap().count(), 0);
    }

    #[cfg(windows)]
    #[test]
    fn denied_write_after_partial_output_is_cleaned_without_touching_destination() {
        let temp = Temp::new();
        let target = temp.0.join("project");
        fs::create_dir(&target).unwrap();
        let transaction = OutputTransaction::new(&target).unwrap();
        let staged = transaction.path().to_path_buf();
        fs::create_dir(staged.join("src")).unwrap();
        let nodes = vec![node(0), node(1)];
        let sources = HashMap::new();
        let properties = HashMap::new();
        let token = CancelToken::default();
        let mut writer = HierarchyWriter {
            nodes: &nodes,
            sources: &sources,
            properties: &properties,
            children: vec![Vec::new(); 2],
            root: &staged,
            mapping: Vec::new(),
            cancel: &token,
        };
        writer.emit(0, &staged.join("src")).unwrap();
        let blocked = staged.join("src/n1/b/init.luau");
        fs::create_dir_all(blocked.parent().unwrap()).unwrap();
        fs::write(&blocked, b"locked").unwrap();
        let original = fs::metadata(&blocked).unwrap().permissions();
        let mut readonly = original.clone();
        readonly.set_readonly(true);
        fs::set_permissions(&blocked, readonly).unwrap();
        let error = writer.emit(1, &staged.join("src")).unwrap_err();
        fs::set_permissions(&blocked, original).unwrap();
        assert_eq!(
            error
                .downcast_ref::<std::io::Error>()
                .unwrap()
                .raw_os_error(),
            Some(5)
        );
        transaction.abort().unwrap();
        assert!(!staged.exists());
        assert_eq!(fs::read_dir(target).unwrap().count(), 0);
    }

    #[test]
    fn destination_changes_before_publish_are_preserved() {
        let temp = Temp::new();
        let target = temp.0.join("project");
        fs::create_dir(&target).unwrap();
        let transaction = OutputTransaction::new(&target).unwrap();
        let staged = transaction.path().to_path_buf();
        fs::write(staged.join("result"), b"new").unwrap();
        fs::write(target.join("keep.txt"), b"untouched").unwrap();
        assert!(transaction.publish(&CancelToken::default()).is_err());
        assert_eq!(fs::read(target.join("keep.txt")).unwrap(), b"untouched");
        assert!(!staged.exists());
    }

    #[test]
    fn dropped_transaction_never_removes_the_target_or_its_sibling() {
        let temp = Temp::new();
        let target = temp.0.join("new-project");
        fs::write(temp.0.join("other.txt"), b"keep").unwrap();
        let staged;
        {
            let transaction = OutputTransaction::new(&target).unwrap();
            staged = transaction.path().to_path_buf();
            fs::write(staged.join("partial"), b"unfinished").unwrap();
        }
        assert!(!staged.exists());
        assert!(!target.exists());
        assert_eq!(fs::read(temp.0.join("other.txt")).unwrap(), b"keep");
    }
}
