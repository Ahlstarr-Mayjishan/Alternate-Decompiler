//! Background workers for settings persistence, input preview inspection, and Tovek updates.

use super::browser::{BackgroundReader, persist_config};
use super::view::{ExportStats, manifest_summary};
use std::{
    env,
    path::{Path, PathBuf},
    sync::{Arc, atomic::AtomicBool},
};

pub(crate) enum JobUpdate {
    Stage(String),
    Log(PathBuf),
    Destination(PathBuf),
    Reference(Vec<String>),
    Finished(Result<String, String>),
}

pub(crate) struct PreviewUpdate {
    pub(crate) path: PathBuf,
    pub(crate) generation: u64,
    pub(crate) result: Result<(Vec<String>, Option<ExportStats>), String>,
}

pub(crate) struct PreviewRequest {
    pub(crate) path: PathBuf,
    pub(crate) cancel: Arc<AtomicBool>,
    pub(crate) generation: u64,
}

pub(crate) struct SettingsRequest {
    pub(crate) path: PathBuf,
    pub(crate) bytes: Vec<u8>,
    pub(crate) generation: u64,
}

pub(crate) struct SettingsUpdate {
    pub(crate) generation: u64,
    pub(crate) result: Result<(), String>,
}

pub(crate) fn settings_reader() -> BackgroundReader<SettingsRequest, SettingsUpdate> {
    BackgroundReader::new(|request: SettingsRequest| {
        let _operation = rbxl_script_extractor::control::WorkerGuard::enter();
        SettingsUpdate {
            generation: request.generation,
            result: persist_config(&request.path, &request.bytes).map_err(|e| e.to_string()),
        }
    })
}

pub(crate) fn preview_reader() -> BackgroundReader<PreviewRequest, PreviewUpdate> {
    BackgroundReader::new(|request: PreviewRequest| {
        let _operation = rbxl_script_extractor::control::WorkerGuard::enter();
        let cancel = rbxl_script_extractor::control::CancelToken::from_flag(request.cancel);
        let result = (|| -> Result<_, String> {
            cancel.check().map_err(|e| e.to_string())?;
            if rbxl_script_extractor::native_export::is_native_export(&request.path) {
                let text = rbxl_script_extractor::native_export::inspect(&request.path, &cancel)
                    .map_err(|e| e.to_string())?;
                return Ok((
                    vec![
                        text,
                        "Format: Potassium Native Exporter (jsonl + optional Tovek)".to_owned(),
                    ],
                    None,
                ));
            }
            let target = if request.path.is_dir() && request.path.join("export.ahl").is_file() {
                request.path.join("export.ahl")
            } else {
                request.path.clone()
            };
            if rbxl_script_extractor::import::supported(&target) {
                let imported = rbxl_script_extractor::import::read_with_cancel(&target, &cancel)
                    .map_err(|e| e.to_string())?;
                let summary = imported.summary;
                let count = |c: &str| summary.classes.get(c).copied().unwrap_or(0);
                let stats = ExportStats {
                    scripts: count("Script"),
                    local_scripts: count("LocalScript"),
                    module_scripts: count("ModuleScript"),
                    remote_events: count("RemoteEvent"),
                    remote_functions: count("RemoteFunction"),
                    unreliable_events: count("UnreliableRemoteEvent"),
                };
                let mut lines = stats.lines();
                lines.extend([
                    String::new(),
                    summary.text(),
                    "Scope: scripts, remotes and ancestors".to_owned(),
                ]);
                Ok((lines, Some(stats)))
            } else {
                let (_, value) =
                    rbxl_script_extractor::inspect_manifest_with_cancel(&target, &cancel)
                        .map_err(|e| e.to_string())?;
                Ok(manifest_summary(&value))
            }
        })();
        PreviewUpdate {
            path: request.path,
            generation: request.generation,
            result,
        }
    })
}

pub(crate) fn is_input(path: &Path) -> bool {
    path.file_name().is_some_and(|n| {
        matches!(
            n.to_string_lossy().as_ref(),
            "manifest.json" | "manifest.partial.jsonl" | "summary.json"
        )
    }) || (path.is_dir() && path.join("export.ahl").is_file())
        || rbxl_script_extractor::native_export::is_native_export(path)
        || rbxl_script_extractor::import::supported(path)
}

pub(crate) fn find_converter() -> Option<PathBuf> {
    let executable = env::current_exe().ok()?;
    let parent = executable.parent()?;
    let path = parent.join("manifest_to_rojo.exe");
    path.is_file().then_some(path)
}
