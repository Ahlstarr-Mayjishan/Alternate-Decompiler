//! Unified offline Luau bytecode decompiler pipeline (Tovek + fallback chain + verified auto-update).
//!
//! Guarantees:
//! - Never modifies any file inside the caller's export/input directory.
//! - Deduplicates work by `(bytecode_hash, roblox_encoded)` across all scripts.
//! - Uses Tovek's native parallel `decompile-folder` + `--cache-dir` when available, with Pass 2
//!   `--allow-certified-dispatcher` retry for strict-mode refusals, and Pass 3 fallback decompilers.
//! - Reads complete stdout log files (never truncating at 64 KiB) when invoking single-file CLIs.
//! - Never hardcodes user-specific local paths.

use crate::Result;
use crate::control::CancelToken;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, HashMap, HashSet},
    env,
    fs::{self, File},
    io::Write,
    path::{Path, PathBuf},
    process::Command,
    sync::{Arc, Mutex},
    time::{Duration, SystemTime, UNIX_EPOCH},
};

const UPDATE_COOLDOWN_SECS: u64 = 24 * 60 * 60;
const MIN_LUAU_BYTECODE_VERSION: u8 = 3;
const MAX_LUAU_BYTECODE_VERSION: u8 = 14;
const MAX_SINGLE_BYTECODE_BYTES: u64 = 64 * 1024 * 1024;
#[cfg(windows)]
const UPDATE_SCRIPT_PS1: &str = include_str!("../scripts/Update-Tovek.ps1");

#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct FallbackDecompiler {
    pub name: String,
    pub path: PathBuf,
    #[serde(default)]
    pub args: Vec<String>,
    #[serde(default = "default_timeout_secs")]
    pub timeout_secs: u64,
}

fn default_timeout_secs() -> u64 {
    60
}

#[derive(Debug, Clone, Default, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct TovekConfig {
    #[serde(default)]
    pub tovek_path: Option<PathBuf>,
    #[serde(default)]
    pub tovek_args: Option<Vec<String>>,
    #[serde(default)]
    pub tovek_auto_update: Option<bool>,
    #[serde(default)]
    pub tovek_style: Option<String>,
    #[serde(default)]
    pub tovek_assume_standard_libraries: Option<bool>,
    #[serde(default)]
    pub tovek_assume_no_nan: Option<bool>,
    #[serde(default)]
    pub tovek_synthesize_arithmetic_loops: Option<bool>,
    #[serde(default)]
    pub tovek_dont_reuse_var: Option<bool>,
    #[serde(default)]
    pub tovek_emit_upvalue_analysis: Option<bool>,
    #[serde(default)]
    pub tovek_disasm_fallback: Option<bool>,
    #[serde(default)]
    pub tovek_cache_dir: Option<PathBuf>,
    #[serde(default)]
    pub fallback_decompilers: Vec<FallbackDecompiler>,
}

impl TovekConfig {
    pub fn auto_update_enabled(&self) -> bool {
        self.tovek_auto_update.unwrap_or(true)
    }

    pub fn style(&self) -> &str {
        match self.tovek_style.as_deref() {
            Some("compact") => "compact",
            _ => "default",
        }
    }

    pub fn assume_standard_libraries(&self) -> bool {
        self.tovek_assume_standard_libraries.unwrap_or(false)
    }

    pub fn assume_no_nan(&self) -> bool {
        self.tovek_assume_no_nan.unwrap_or(false)
    }

    pub fn synthesize_arithmetic_loops(&self) -> bool {
        self.tovek_synthesize_arithmetic_loops.unwrap_or(false)
    }

    pub fn dont_reuse_var(&self) -> bool {
        self.tovek_dont_reuse_var.unwrap_or(false)
    }

    pub fn emit_upvalue_analysis(&self) -> bool {
        self.tovek_emit_upvalue_analysis.unwrap_or(false)
    }

    pub fn disasm_fallback_enabled(&self) -> bool {
        self.tovek_disasm_fallback.unwrap_or(true)
    }
}

#[derive(Debug, Clone)]
pub struct ResolveOptions {
    pub enabled: bool,
    pub allow_auto_update: bool,
    pub application_dir: Option<PathBuf>,
}

impl Default for ResolveOptions {
    fn default() -> Self {
        Self {
            enabled: true,
            allow_auto_update: true,
            application_dir: None,
        }
    }
}

#[derive(Debug, Clone)]
pub struct BytecodeJob {
    pub cache_key: String,
    pub bytecode_path: PathBuf,
    pub roblox_encoded: bool,
}

#[derive(Debug, Clone)]
pub struct ResolvedSource {
    pub bytes: Arc<[u8]>,
    pub decompiler: String,
    pub from_cache: bool,
}

#[derive(Debug, Clone, Default, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct TovekCacheStats {
    pub hits: u64,
    pub misses: u64,
    pub executable_sha256: Option<String>,
}

#[derive(Debug, Clone, Default, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct TovekSummary {
    pub enabled: bool,
    pub tool_path: Option<String>,
    pub tool_version: Option<String>,
    pub mode: String,
    pub unique_bytecodes: usize,
    pub unpacked_containers: usize,
    pub recovered_strict: usize,
    pub recovered_dispatcher: usize,
    pub recovered_fallback: usize,
    pub recovered_disasm: usize,
    pub skipped_invalid_bytecode: usize,
    pub failed: usize,
    pub cache_dir: Option<String>,
    pub cache: TovekCacheStats,
    pub update_note: Option<String>,
}

impl TovekSummary {
    pub fn total_recovered(&self) -> usize {
        self.recovered_strict
            + self.recovered_dispatcher
            + self.recovered_fallback
            + self.recovered_disasm
    }
}

#[derive(Debug, Default)]
pub struct ResolveOutcome {
    pub sources: HashMap<String, ResolvedSource>,
    pub errors: HashMap<String, String>,
    pub summary: TovekSummary,
}

#[derive(Debug, Clone, Default, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct UpdateOutcome {
    pub status: String,
    pub updated: bool,
    pub current_version: Option<String>,
    pub latest_tag: Option<String>,
    pub executable: Option<String>,
    pub message: String,
}

#[derive(Debug, Default, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
struct UpdateState {
    last_checked_unix: u64,
    last_tag: Option<String>,
    last_status: Option<String>,
}

pub fn load_config(application: Option<&Path>, export_root: Option<&Path>) -> TovekConfig {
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
            if config.tovek_path.is_none()
                && let Some(p) = parsed.tovek_path
                && !p.as_os_str().is_empty()
            {
                config.tovek_path = Some(p);
            }
            if config.tovek_args.is_none() && parsed.tovek_args.is_some() {
                config.tovek_args = parsed.tovek_args;
            }
            if config.tovek_auto_update.is_none() && parsed.tovek_auto_update.is_some() {
                config.tovek_auto_update = parsed.tovek_auto_update;
            }
            if config.tovek_style.is_none() && parsed.tovek_style.is_some() {
                config.tovek_style = parsed.tovek_style;
            }
            if config.tovek_assume_standard_libraries.is_none()
                && parsed.tovek_assume_standard_libraries.is_some()
            {
                config.tovek_assume_standard_libraries = parsed.tovek_assume_standard_libraries;
            }
            if config.tovek_assume_no_nan.is_none() && parsed.tovek_assume_no_nan.is_some() {
                config.tovek_assume_no_nan = parsed.tovek_assume_no_nan;
            }
            if config.tovek_synthesize_arithmetic_loops.is_none()
                && parsed.tovek_synthesize_arithmetic_loops.is_some()
            {
                config.tovek_synthesize_arithmetic_loops = parsed.tovek_synthesize_arithmetic_loops;
            }
            if config.tovek_dont_reuse_var.is_none() && parsed.tovek_dont_reuse_var.is_some() {
                config.tovek_dont_reuse_var = parsed.tovek_dont_reuse_var;
            }
            if config.tovek_emit_upvalue_analysis.is_none()
                && parsed.tovek_emit_upvalue_analysis.is_some()
            {
                config.tovek_emit_upvalue_analysis = parsed.tovek_emit_upvalue_analysis;
            }
            if config.tovek_disasm_fallback.is_none() && parsed.tovek_disasm_fallback.is_some() {
                config.tovek_disasm_fallback = parsed.tovek_disasm_fallback;
            }
            if config.tovek_cache_dir.is_none()
                && let Some(dir) = parsed.tovek_cache_dir
                && !dir.as_os_str().is_empty()
            {
                config.tovek_cache_dir = Some(dir);
            }
            if config.fallback_decompilers.is_empty() && !parsed.fallback_decompilers.is_empty() {
                config.fallback_decompilers = parsed.fallback_decompilers;
            }
        }
    }

    // Environment variable overrides config file.
    if let Ok(path) = env::var("POTASSIUM_TOVEK") {
        let trimmed = path.trim();
        if !trimmed.is_empty() {
            config.tovek_path = Some(PathBuf::from(trimmed));
        }
    }
    if let Ok(flag) = env::var("POTASSIUM_TOVEK_AUTO_UPDATE") {
        let lower = flag.trim().to_ascii_lowercase();
        if matches!(lower.as_str(), "0" | "false" | "no" | "off") {
            config.tovek_auto_update = Some(false);
        } else if matches!(lower.as_str(), "1" | "true" | "yes" | "on") {
            config.tovek_auto_update = Some(true);
        }
    }
    if let Ok(flag) = env::var("POTASSIUM_TOVEK_DISASM_FALLBACK") {
        let lower = flag.trim().to_ascii_lowercase();
        if matches!(lower.as_str(), "0" | "false" | "no" | "off") {
            config.tovek_disasm_fallback = Some(false);
        } else if matches!(lower.as_str(), "1" | "true" | "yes" | "on") {
            config.tovek_disasm_fallback = Some(true);
        }
    }

    // Auto-discover managed installation or PATH if not explicitly configured.
    if config
        .tovek_path
        .as_ref()
        .is_none_or(|p| p.as_os_str().is_empty() || !p.is_file())
    {
        if let Some(managed) = find_managed_tovek(application) {
            config.tovek_path = Some(managed);
        } else if let Some(in_path) = find_in_path(&["luau-lifter.exe", "tovek.cmd", "tovek.exe"]) {
            config.tovek_path = Some(in_path);
        }
    }

    if config.tovek_args.is_none() {
        config.tovek_args = Some(vec!["-e".to_owned()]);
    }
    config
}

pub fn default_cache_dir(application: Option<&Path>, config: &TovekConfig) -> PathBuf {
    if let Some(dir) = &config.tovek_cache_dir
        && !dir.as_os_str().is_empty()
    {
        return dir.clone();
    }
    if let Ok(dir) = env::var("POTASSIUM_TOVEK_CACHE") {
        let trimmed = dir.trim();
        if !trimmed.is_empty() {
            return PathBuf::from(trimmed);
        }
    }
    if let Ok(local_app) = env::var("LOCALAPPDATA")
        && !local_app.trim().is_empty()
    {
        return PathBuf::from(local_app)
            .join("PotassiumRojoTUI")
            .join("tovek-cache");
    }
    if let Some(app) = application {
        return app.join(".tovek-cache");
    }
    env::temp_dir().join("potassium-rojo-tovek-cache")
}

pub fn managed_install_root(application: Option<&Path>) -> PathBuf {
    if let Ok(root) = env::var("POTASSIUM_TOVEK_INSTALL_DIR")
        && !root.trim().is_empty()
    {
        return PathBuf::from(root);
    }
    if let Ok(local_app) = env::var("LOCALAPPDATA")
        && !local_app.trim().is_empty()
    {
        return PathBuf::from(local_app)
            .join("PotassiumRojoTUI")
            .join("tools")
            .join("tovek");
    }
    if let Some(app) = application {
        return app.join("tools").join("tovek");
    }
    env::temp_dir().join("potassium-rojo-tovek")
}

fn find_managed_tovek(application: Option<&Path>) -> Option<PathBuf> {
    let mut roots = Vec::new();
    if let Some(app) = application {
        roots.push(app.join("tools").join("tovek").join("current"));
    }
    roots.push(managed_install_root(application).join("current"));
    for dir in roots {
        let exe = dir.join("luau-lifter.exe");
        if exe.is_file() {
            return Some(exe);
        }
    }
    None
}

fn find_in_path(names: &[&str]) -> Option<PathBuf> {
    let path_var = env::var_os("PATH")?;
    for dir in env::split_paths(&path_var) {
        for name in names {
            let candidate = dir.join(name);
            if candidate.is_file() {
                return Some(candidate);
            }
        }
    }
    None
}

/// Validates that raw bytes look like a Luau bytecode blob (versions v3..=v14).
pub fn validate_bytecode_header(bytes: &[u8]) -> std::result::Result<u8, &'static str> {
    let Some(&version) = bytes.first() else {
        return Err("Empty bytecode payload");
    };
    if !(MIN_LUAU_BYTECODE_VERSION..=MAX_LUAU_BYTECODE_VERSION).contains(&version) {
        return Err("Unsupported or invalid Luau bytecode version header");
    }
    if bytes.len() < 4 {
        return Err("Truncated Luau bytecode payload");
    }
    Ok(version)
}

/// Standard RFC 4648 base64 encoding without extra crate dependencies.
pub fn encode_base64(input: &[u8]) -> String {
    const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity(input.len().div_ceil(3) * 4);
    let mut chunks = input.chunks_exact(3);
    for chunk in &mut chunks {
        let n = ((chunk[0] as u32) << 16) | ((chunk[1] as u32) << 8) | (chunk[2] as u32);
        out.push(TABLE[((n >> 18) & 0x3f) as usize] as char);
        out.push(TABLE[((n >> 12) & 0x3f) as usize] as char);
        out.push(TABLE[((n >> 6) & 0x3f) as usize] as char);
        out.push(TABLE[(n & 0x3f) as usize] as char);
    }
    let rem = chunks.remainder();
    match rem.len() {
        1 => {
            let n = (rem[0] as u32) << 16;
            out.push(TABLE[((n >> 18) & 0x3f) as usize] as char);
            out.push(TABLE[((n >> 12) & 0x3f) as usize] as char);
            out.push('=');
            out.push('=');
        }
        2 => {
            let n = ((rem[0] as u32) << 16) | ((rem[1] as u32) << 8);
            out.push(TABLE[((n >> 18) & 0x3f) as usize] as char);
            out.push(TABLE[((n >> 12) & 0x3f) as usize] as char);
            out.push(TABLE[((n >> 6) & 0x3f) as usize] as char);
            out.push('=');
        }
        _ => {}
    }
    out
}

pub fn update_tovek(
    application: Option<&Path>,
    current_version: Option<&str>,
    check_only: bool,
    force: bool,
    cancel: &CancelToken,
) -> Result<UpdateOutcome> {
    #[cfg(windows)]
    {
        cancel.check()?;
        let install_root = managed_install_root(application);
        let stage = make_temp_dir("tovek-updater")?;
        let _cleanup = TempDirGuard(stage.clone());
        let script_path = stage.join("Update-Tovek.ps1");
        fs::write(&script_path, UPDATE_SCRIPT_PS1)?;
        let log_dir = stage.join("logs");
        fs::create_dir_all(&log_dir)?;

        let mut cmd = Command::new("powershell.exe");
        cmd.args([
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
        ]);
        cmd.arg(&script_path);
        cmd.arg("-InstallRoot").arg(&install_root);
        if let Some(ver) = current_version
            && !ver.trim().is_empty()
        {
            cmd.arg("-CurrentVersion").arg(ver.trim());
        }
        if check_only {
            cmd.arg("-CheckOnly");
        }
        if force {
            cmd.arg("-Force");
        }
        cmd.arg("-Json");

        let result = crate::process::run(
            &mut cmd,
            cancel,
            Duration::from_secs(180),
            &log_dir,
            "update",
        )?;
        let full_stdout = fs::read_to_string(log_dir.join("update.stdout.log"))
            .unwrap_or_else(|_| String::from_utf8_lossy(&result.stdout).into_owned());
        let json_line = full_stdout
            .lines()
            .rev()
            .find(|line| line.trim_start().starts_with('{'))
            .unwrap_or("");
        if let Ok(parsed) = serde_json::from_str::<UpdateOutcome>(json_line) {
            return Ok(parsed);
        }
        let stderr_text = String::from_utf8_lossy(&result.stderr).trim().to_owned();
        Ok(UpdateOutcome {
            status: "error".to_owned(),
            updated: false,
            current_version: current_version.map(str::to_owned),
            latest_tag: None,
            executable: None,
            message: if stderr_text.is_empty() {
                format!("Tovek updater exited with {}", result.status)
            } else {
                format!("Tovek updater failed: {stderr_text}")
            },
        })
    }
    #[cfg(not(windows))]
    {
        let _ = (application, current_version, check_only, force, cancel);
        Ok(UpdateOutcome {
            status: "unsupported".to_owned(),
            updated: false,
            current_version: None,
            latest_tag: None,
            executable: None,
            message: "Automatic Tovek updates are currently implemented for Windows only."
                .to_owned(),
        })
    }
}

fn maybe_auto_update(
    config: &mut TovekConfig,
    options: &ResolveOptions,
    cache_dir: &Path,
    current_version: Option<&str>,
    cancel: &CancelToken,
) -> Option<String> {
    if !options.allow_auto_update || !config.auto_update_enabled() {
        return None;
    }
    // Respect explicit custom wrappers (like test mocks) when env var is explicitly set to a non-luau-lifter script.
    if env::var_os("POTASSIUM_TOVEK").is_some()
        && current_version.is_none_or(|v| !v.to_ascii_lowercase().contains("luau-lifter"))
    {
        return None;
    }
    let state_path = cache_dir.join("tovek-update-state.json");
    let now = unix_now();
    if let Ok(bytes) = fs::read(&state_path)
        && let Ok(state) = serde_json::from_slice::<UpdateState>(&bytes)
        && now.saturating_sub(state.last_checked_unix) < UPDATE_COOLDOWN_SECS
    {
        return None;
    }
    let outcome = match update_tovek(
        options.application_dir.as_deref(),
        current_version,
        false,
        false,
        cancel,
    ) {
        Ok(outcome) => outcome,
        Err(err) => {
            return Some(format!("Auto-update check skipped: {err}"));
        }
    };
    let _ = fs::create_dir_all(cache_dir);
    let state = UpdateState {
        last_checked_unix: now,
        last_tag: outcome.latest_tag.clone(),
        last_status: Some(outcome.status.clone()),
    };
    if let Ok(text) = serde_json::to_vec_pretty(&state) {
        let _ = fs::write(&state_path, text);
    }
    if outcome.updated
        && let Some(exe) = &outcome.executable
        && Path::new(exe).is_file()
    {
        config.tovek_path = Some(PathBuf::from(exe));
        return Some(outcome.message);
    }
    if outcome.status == "up_to_date" {
        return None;
    }
    Some(outcome.message)
}

/// Resolves missing script sources from dumped Luau bytecode files without touching input folders.
pub fn resolve_sources(
    jobs: &[BytecodeJob],
    export_root: Option<&Path>,
    options: &ResolveOptions,
    cancel: &CancelToken,
    mut progress: Option<&mut dyn FnMut(&str)>,
) -> Result<ResolveOutcome> {
    let mut outcome = ResolveOutcome::default();
    outcome.summary.enabled = options.enabled;
    if !options.enabled || jobs.is_empty() {
        outcome.summary.mode = if options.enabled {
            "none".to_owned()
        } else {
            "disabled".to_owned()
        };
        return Ok(outcome);
    }

    let mut config = load_config(options.application_dir.as_deref(), export_root);
    let cache_dir = default_cache_dir(options.application_dir.as_deref(), &config);
    outcome.summary.cache_dir = Some(cache_dir.display().to_string());

    // Deduplicate jobs by cache_key, transparently unpack RSB1/Zstd containers,
    // validate Luau bytecode headers, and auto-detect opcode decode key (203 vs 1).
    let mut unique_jobs: Vec<ValidatedJob> = Vec::new();
    let mut seen = HashSet::new();
    for job in jobs {
        cancel.check()?;
        if !seen.insert(job.cache_key.clone()) {
            continue;
        }
        let meta = match fs::metadata(&job.bytecode_path) {
            Ok(meta) if meta.is_file() => meta,
            _ => {
                outcome.errors.insert(
                    job.cache_key.clone(),
                    "Bytecode file missing on disk".into(),
                );
                outcome.summary.skipped_invalid_bytecode += 1;
                continue;
            }
        };
        if meta.len() > MAX_SINGLE_BYTECODE_BYTES {
            outcome.errors.insert(
                job.cache_key.clone(),
                format!(
                    "Bytecode exceeds {} MiB safety limit",
                    MAX_SINGLE_BYTECODE_BYTES / (1024 * 1024)
                ),
            );
            outcome.summary.skipped_invalid_bytecode += 1;
            continue;
        }
        let raw_bytes = fs::read(&job.bytecode_path)?;
        let (bytes, container) = match crate::bytecode::normalize_bytecode(&raw_bytes) {
            Ok(pair) => pair,
            Err(reason) => {
                outcome.errors.insert(job.cache_key.clone(), reason);
                outcome.summary.skipped_invalid_bytecode += 1;
                continue;
            }
        };
        if container != crate::bytecode::BytecodeContainer::Raw {
            outcome.summary.unpacked_containers += 1;
        }
        let decode_key = match crate::bytecode::parse_chunk(&bytes) {
            Ok(chunk) if !chunk.protos.is_empty() => {
                crate::bytecode::detect_decode_key(&chunk, job.roblox_encoded)
            }
            _ => {
                if job.roblox_encoded {
                    203
                } else {
                    1
                }
            }
        };
        unique_jobs.push(ValidatedJob {
            cache_key: job.cache_key.clone(),
            bytes,
            decode_key,
            container,
        });
    }
    // Sort deterministically by cache_key so staged filenames are identical across runs
    // and across different exports sharing the same bytecode hash (maximizing Tovek cache hits).
    unique_jobs.sort_by(|a, b| a.cache_key.cmp(&b.cache_key));

    outcome.summary.unique_bytecodes = unique_jobs.len();
    if unique_jobs.is_empty() {
        outcome.summary.mode = "skipped-invalid".to_owned();
        return Ok(outcome);
    }

    // Probe current Tovek tool version & run optional 24h auto-update check.
    let mut version_text = config
        .tovek_path
        .as_deref()
        .filter(|p| p.is_file())
        .and_then(|p| probe_version(p, cancel));

    if let Some(note) = maybe_auto_update(
        &mut config,
        options,
        &cache_dir,
        version_text.as_deref(),
        cancel,
    ) {
        outcome.summary.update_note = Some(note);
        version_text = config
            .tovek_path
            .as_deref()
            .filter(|p| p.is_file())
            .and_then(|p| probe_version(p, cancel));
    }

    let tovek_exe = config.tovek_path.clone().filter(|p| p.is_file());
    outcome.summary.tool_path = tovek_exe.as_ref().map(|p| p.display().to_string());
    outcome.summary.tool_version = version_text.clone();

    if let Some(exe) = tovek_exe {
        let supports_folder = version_text
            .as_deref()
            .is_some_and(|v| v.to_ascii_lowercase().contains("luau-lifter"));
        if supports_folder {
            outcome.summary.mode = "decompile-folder".to_owned();
            run_tovek_folder_passes(
                &exe,
                &config,
                &cache_dir,
                &unique_jobs,
                cancel,
                &mut outcome,
                &mut progress,
            )?;
        } else {
            outcome.summary.mode = "single-file".to_owned();
            run_single_file_tovek(
                &exe,
                &config,
                &cache_dir,
                &unique_jobs,
                cancel,
                &mut outcome,
                &mut progress,
            )?;
        }
    } else {
        outcome.summary.mode = "unavailable".to_owned();
        for job in &unique_jobs {
            outcome
                .errors
                .entry(job.cache_key.clone())
                .or_insert_with(|| "Tovek executable not configured or not found".to_owned());
        }
    }

    // Pass 3: Optional fallback decompiler chain (LunaUX / PumbaaDev / custom CLI) for unresolved scripts.
    if !config.fallback_decompilers.is_empty() {
        let unresolved: Vec<&ValidatedJob> = unique_jobs
            .iter()
            .filter(|job| !outcome.sources.contains_key(&job.cache_key))
            .collect();
        if !unresolved.is_empty() {
            run_fallback_chain(
                &config.fallback_decompilers,
                &cache_dir,
                &unresolved,
                cancel,
                &mut outcome,
                &mut progress,
            )?;
        }
    }

    // Pass 4: Pure-Rust Luau Bytecode Intelligence & Disassembler fallback when all
    // external decompilers refuse or are unavailable, so AI agents are never completely blind.
    if config.disasm_fallback_enabled() {
        let unresolved: Vec<&ValidatedJob> = unique_jobs
            .iter()
            .filter(|job| !outcome.sources.contains_key(&job.cache_key))
            .collect();
        if !unresolved.is_empty() {
            if let Some(cb) = progress {
                cb(&format!(
                    "Pass 4 bytecode intelligence fallback: {} bytecode(s)...",
                    unresolved.len()
                ));
            }
            for job in unresolved {
                cancel.check()?;
                if let Ok(chunk) = crate::bytecode::parse_chunk(&job.bytes)
                    && !chunk.protos.is_empty()
                {
                    let reason = outcome
                        .errors
                        .get(&job.cache_key)
                        .map(String::as_str)
                        .unwrap_or("External decompiler refused bytecode");
                    let rendered = crate::bytecode::render_disasm_fallback(
                        &chunk,
                        job.container,
                        job.decode_key,
                        reason,
                    );
                    outcome.sources.insert(
                        job.cache_key.clone(),
                        ResolvedSource {
                            bytes: Arc::<[u8]>::from(rendered.into_bytes()),
                            decompiler: "bytecode-disasm".to_owned(),
                            from_cache: false,
                        },
                    );
                    outcome.errors.remove(&job.cache_key);
                    outcome.summary.recovered_disasm += 1;
                }
            }
        }
    }

    outcome.summary.failed = unique_jobs
        .iter()
        .filter(|job| !outcome.sources.contains_key(&job.cache_key))
        .count();

    Ok(outcome)
}

fn probe_version(exe: &Path, cancel: &CancelToken) -> Option<String> {
    #[cfg(windows)]
    {
        let stage = make_temp_dir("tovek-ver").ok()?;
        let _guard = TempDirGuard(stage.clone());
        let mut cmd = Command::new(exe);
        cmd.arg("--version");
        let output =
            crate::process::run(&mut cmd, cancel, Duration::from_secs(10), &stage, "ver").ok()?;
        if !output.status.success() {
            return None;
        }
        let text = String::from_utf8_lossy(&output.stdout).trim().to_owned();
        if text.is_empty() { None } else { Some(text) }
    }
    #[cfg(not(windows))]
    {
        let _ = (exe, cancel);
        None
    }
}

struct ValidatedJob {
    cache_key: String,
    bytes: Vec<u8>,
    decode_key: u16,
    container: crate::bytecode::BytecodeContainer,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum FolderPassMode {
    Strict,
    Dispatcher,
    NoSynthDispatcher,
}

type SingleFileResult = (String, std::result::Result<Vec<u8>, String>);

fn looks_like_wrong_decode_key(reason: &str) -> bool {
    let lower = reason.to_ascii_lowercase();
    const KEY_ERROR_HINTS: &[&str] = &[
        "invalid opcode",
        "unknown opcode",
        "bad opcode",
        "unexpected opcode",
        "decode",
        "parse bytecode",
        "failed to parse",
        "unsupported opcode",
    ];
    KEY_ERROR_HINTS.iter().any(|needle| lower.contains(needle))
}

fn should_retry_with_dispatcher(reason: &str) -> bool {
    let lower = reason.to_ascii_lowercase();
    // Only skip Pass 2 (--allow-certified-dispatcher) for errors that are structurally
    // independent of CFG dispatcher synthesis.
    const NON_DISPATCHER_ERRORS: &[&str] = &[
        "needs more locals",
        "builtin call names another function",
        "open setlist",
        "tuple-order proof",
    ];
    !NON_DISPATCHER_ERRORS
        .iter()
        .any(|needle| lower.contains(needle))
}

fn load_negative_cache(path: &Path) -> HashMap<String, String> {
    fs::read(path)
        .ok()
        .and_then(|bytes| serde_json::from_slice::<HashMap<String, String>>(&bytes).ok())
        .unwrap_or_default()
}

fn save_negative_cache(path: &Path, map: &HashMap<String, String>) {
    if map.is_empty() {
        return;
    }
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let tmp = path.with_extension(format!("tmp-{}", std::process::id()));
    if let Ok(bytes) = serde_json::to_vec_pretty(map)
        && fs::write(&tmp, bytes).is_ok()
    {
        let _ = fs::rename(&tmp, path);
    }
    let _ = fs::remove_file(&tmp);
}

fn run_tovek_folder_passes(
    exe: &Path,
    config: &TovekConfig,
    cache_dir: &Path,
    jobs: &[ValidatedJob],
    cancel: &CancelToken,
    outcome: &mut ResolveOutcome,
    progress: &mut Option<&mut dyn FnMut(&str)>,
) -> Result<()> {
    // Group by auto-detected decode key: 203 (Roblox encoded) vs 1 (standard Luau bytecode).
    let mut by_key: BTreeMap<u16, Vec<&ValidatedJob>> = BTreeMap::new();
    for item in jobs {
        by_key.entry(item.decode_key).or_default().push(item);
    }

    fs::create_dir_all(cache_dir)?;
    let strict_cache = cache_dir.join("strict");
    let dispatcher_cache = cache_dir.join("dispatcher");
    let nosynth_cache = cache_dir.join("dispatcher-nosynth");
    let failed_cache_dir = cache_dir.join("failed");
    fs::create_dir_all(&strict_cache)?;
    fs::create_dir_all(&dispatcher_cache)?;
    fs::create_dir_all(&nosynth_cache)?;
    let _ = fs::create_dir_all(&failed_cache_dir);

    let tool_ver = outcome.summary.tool_version.clone().unwrap_or_default();

    for (decode_key, group) in by_key {
        cancel.check()?;
        let neg_bucket = tool_cache_bucket(
            exe,
            &[
                tool_ver.clone(),
                format!("key={decode_key}"),
                format!("style={}", config.style()),
                format!("stdlib={}", config.assume_standard_libraries()),
                format!("nonan={}", config.assume_no_nan()),
                format!("arith={}", config.synthesize_arithmetic_loops()),
                format!("noreuse={}", config.dont_reuse_var()),
                format!("upval={}", config.emit_upvalue_analysis()),
                "pass2b=nosynth".to_owned(),
            ],
        );
        let neg_path = failed_cache_dir.join(format!("{neg_bucket}.json"));
        let mut neg_cache = load_negative_cache(&neg_path);

        let mut active_group: Vec<&ValidatedJob> = Vec::with_capacity(group.len());
        for item in &group {
            if let Some(cached_err) = neg_cache.get(&item.cache_key) {
                outcome
                    .errors
                    .insert(item.cache_key.clone(), cached_err.clone());
            } else {
                active_group.push(*item);
            }
        }
        if active_group.is_empty() {
            continue;
        }

        if let Some(cb) = progress.as_deref_mut() {
            cb(&format!(
                "Tovek Pass 1: {} bytecode(s) (key={decode_key})...",
                active_group.len()
            ));
        }

        let failed_pass1 = invoke_decompile_folder_pass(
            exe,
            config,
            &strict_cache,
            decode_key,
            FolderPassMode::Strict,
            &active_group,
            cancel,
            outcome,
        )?;

        // Automatic opposite-key retry (203 <-> 1) when Pass 1 hits opcode/decode errors.
        let mut wrong_key_retry: Vec<&ValidatedJob> = Vec::new();
        let mut after_pass1: Vec<&ValidatedJob> = Vec::new();
        for item in failed_pass1 {
            let reason = outcome
                .errors
                .get(&item.cache_key)
                .map(String::as_str)
                .unwrap_or("");
            if looks_like_wrong_decode_key(reason) {
                wrong_key_retry.push(item);
            } else {
                after_pass1.push(item);
            }
        }

        let alt_key: u16 = if decode_key == 203 { 1 } else { 203 };
        let mut alt_key_retry_pass2: Vec<&ValidatedJob> = Vec::new();
        if !wrong_key_retry.is_empty() {
            cancel.check()?;
            if let Some(cb) = progress.as_deref_mut() {
                cb(&format!(
                    "Tovek Pass 1b (auto opposite-key retry, key={alt_key}): {} bytecode(s)...",
                    wrong_key_retry.len()
                ));
            }
            let still_failed_alt = invoke_decompile_folder_pass(
                exe,
                config,
                &strict_cache,
                alt_key,
                FolderPassMode::Strict,
                &wrong_key_retry,
                cancel,
                outcome,
            )?;
            for item in still_failed_alt {
                let reason = outcome
                    .errors
                    .get(&item.cache_key)
                    .map(String::as_str)
                    .unwrap_or("");
                if !looks_like_wrong_decode_key(reason) && should_retry_with_dispatcher(reason) {
                    alt_key_retry_pass2.push(item);
                } else {
                    after_pass1.push(item);
                }
            }
        }

        let mut retry_pass2: Vec<&ValidatedJob> = Vec::new();
        let mut terminal_failures: Vec<&ValidatedJob> = Vec::new();
        for item in after_pass1 {
            let reason = outcome
                .errors
                .get(&item.cache_key)
                .map(String::as_str)
                .unwrap_or("");
            if should_retry_with_dispatcher(reason) {
                retry_pass2.push(item);
            } else {
                terminal_failures.push(item);
            }
        }

        for (pass2_key, batch) in [(decode_key, retry_pass2), (alt_key, alt_key_retry_pass2)] {
            if batch.is_empty() {
                continue;
            }
            cancel.check()?;
            if let Some(cb) = progress.as_deref_mut() {
                cb(&format!(
                    "Tovek Pass 2 (dispatcher retry, key={pass2_key}): {} bytecode(s)...",
                    batch.len()
                ));
            }
            let failed_pass2 = invoke_decompile_folder_pass(
                exe,
                config,
                &dispatcher_cache,
                pass2_key,
                FolderPassMode::Dispatcher,
                &batch,
                cancel,
                outcome,
            )?;

            // Pass 2b: --no-synth-helpers --allow-certified-dispatcher for residual structuring refusals.
            let mut retry_pass2b: Vec<&ValidatedJob> = Vec::new();
            for item in failed_pass2 {
                let reason = outcome
                    .errors
                    .get(&item.cache_key)
                    .map(String::as_str)
                    .unwrap_or("");
                if should_retry_with_dispatcher(reason) {
                    retry_pass2b.push(item);
                } else {
                    terminal_failures.push(item);
                }
            }
            if !retry_pass2b.is_empty() {
                cancel.check()?;
                if let Some(cb) = progress.as_deref_mut() {
                    cb(&format!(
                        "Tovek Pass 2b (no-synth-helpers dispatcher, key={pass2_key}): {} bytecode(s)...",
                        retry_pass2b.len()
                    ));
                }
                let failed_pass2b = invoke_decompile_folder_pass(
                    exe,
                    config,
                    &nosynth_cache,
                    pass2_key,
                    FolderPassMode::NoSynthDispatcher,
                    &retry_pass2b,
                    cancel,
                    outcome,
                )?;
                terminal_failures.extend(failed_pass2b);
            }
        }

        if !terminal_failures.is_empty() {
            let mut changed = false;
            for item in terminal_failures {
                if let Some(reason) = outcome.errors.get(&item.cache_key)
                    && neg_cache.get(&item.cache_key) != Some(reason)
                {
                    neg_cache.insert(item.cache_key.clone(), reason.clone());
                    changed = true;
                }
            }
            if changed {
                save_negative_cache(&neg_path, &neg_cache);
            }
        }
    }
    Ok(())
}

#[allow(clippy::too_many_arguments)]
fn invoke_decompile_folder_pass<'a>(
    exe: &Path,
    config: &TovekConfig,
    pass_cache_dir: &Path,
    decode_key: u16,
    pass_mode: FolderPassMode,
    group: &[&'a ValidatedJob],
    cancel: &CancelToken,
    outcome: &mut ResolveOutcome,
) -> Result<Vec<&'a ValidatedJob>> {
    let stage = make_temp_dir("tovek-batch")?;
    let _cleanup = TempDirGuard(stage.clone());
    let in_dir = stage.join("in");
    let out_dir = stage.join("out");
    let log_dir = stage.join("logs");
    fs::create_dir_all(&in_dir)?;
    fs::create_dir_all(&out_dir)?;
    fs::create_dir_all(&log_dir)?;

    let mut stem_to_key: HashMap<String, String> = HashMap::with_capacity(group.len());
    let mut used_stems: HashSet<String> = HashSet::with_capacity(group.len());
    let mut item_stems: Vec<String> = Vec::with_capacity(group.len());
    for item in group.iter() {
        cancel.check()?;
        let base = sanitize_stem(&item.cache_key);
        let stem = if used_stems.insert(base.clone()) {
            base
        } else {
            let mut suffix = 2usize;
            loop {
                let candidate = format!("{base}_{suffix}");
                if used_stems.insert(candidate.clone()) {
                    break candidate;
                }
                suffix += 1;
            }
        };
        let wrapped = format!("-- potassium-rojo-tui\n{}\n", encode_base64(&item.bytes));
        fs::write(in_dir.join(format!("{stem}.lua")), wrapped)?;
        stem_to_key.insert(stem.clone(), item.cache_key.clone());
        item_stems.push(stem);
    }

    let mut cmd = Command::new(exe);
    cmd.arg("decompile-folder")
        .arg("--key")
        .arg(decode_key.to_string())
        .arg("--threads")
        .arg("0")
        .arg("--cache-dir")
        .arg(pass_cache_dir)
        .arg("--style")
        .arg(config.style());
    if config.assume_standard_libraries() {
        cmd.arg("--assume-standard-libraries");
    }
    if config.assume_no_nan() {
        cmd.arg("--assume-no-nan");
    }
    if config.synthesize_arithmetic_loops() {
        cmd.arg("--synthesize-arithmetic-loops");
    }
    if config.dont_reuse_var() {
        cmd.arg("--dont-reuse-var");
    }
    if config.emit_upvalue_analysis() {
        cmd.arg("--emit-upvalue-analysis");
    }
    match pass_mode {
        FolderPassMode::Strict => {}
        FolderPassMode::Dispatcher => {
            cmd.arg("--allow-certified-dispatcher");
        }
        FolderPassMode::NoSynthDispatcher => {
            cmd.arg("--no-synth-helpers");
            cmd.arg("--allow-certified-dispatcher");
        }
    }
    cmd.arg(&in_dir).arg(&out_dir);

    #[cfg(windows)]
    {
        let label = match pass_mode {
            FolderPassMode::Strict => "tovek-pass1",
            FolderPassMode::Dispatcher => "tovek-pass2",
            FolderPassMode::NoSynthDispatcher => "tovek-pass2b",
        };
        let timeout = Duration::from_secs((group.len() as u64).clamp(60, 600));
        let result = crate::process::run(&mut cmd, cancel, timeout, &log_dir, label)?;
        let full_stderr = fs::read_to_string(log_dir.join(format!("{label}.stderr.log")))
            .unwrap_or_else(|_| String::from_utf8_lossy(&result.stderr).into_owned());
        let full_stdout = fs::read_to_string(log_dir.join(format!("{label}.stdout.log")))
            .unwrap_or_else(|_| String::from_utf8_lossy(&result.stdout).into_owned());

        parse_tovek_cache_line(&full_stderr, &mut outcome.summary.cache);
        let parsed_errors = parse_folder_fail_lines(&full_stdout, &full_stderr);

        let mut remaining = Vec::new();
        for (idx, item) in group.iter().enumerate() {
            cancel.check()?;
            let stem = &item_stems[idx];
            let produced = out_dir.join(format!("{stem}.luau"));
            if produced.is_file() {
                let text = fs::read(&produced)?;
                if !text.is_empty() && std::str::from_utf8(&text).is_ok() {
                    let decompiler = match pass_mode {
                        FolderPassMode::Strict => "tovek".to_owned(),
                        FolderPassMode::Dispatcher | FolderPassMode::NoSynthDispatcher => {
                            "tovek-dispatcher".to_owned()
                        }
                    };
                    outcome.sources.insert(
                        item.cache_key.clone(),
                        ResolvedSource {
                            bytes: Arc::<[u8]>::from(text),
                            decompiler,
                            from_cache: outcome.summary.cache.hits > 0
                                && outcome.summary.cache.misses == 0,
                        },
                    );
                    outcome.errors.remove(&item.cache_key);
                    match pass_mode {
                        FolderPassMode::Strict => outcome.summary.recovered_strict += 1,
                        FolderPassMode::Dispatcher | FolderPassMode::NoSynthDispatcher => {
                            outcome.summary.recovered_dispatcher += 1
                        }
                    }
                    continue;
                }
            }
            let reason = parsed_errors
                .get(&format!("{stem}.lua"))
                .cloned()
                .unwrap_or_else(|| match pass_mode {
                    FolderPassMode::Strict => {
                        "Tovek strict pass failed to decompile bytecode".to_owned()
                    }
                    FolderPassMode::Dispatcher => {
                        "Tovek refused bytecode in strict and dispatcher passes".to_owned()
                    }
                    FolderPassMode::NoSynthDispatcher => {
                        "Tovek refused bytecode in strict, dispatcher, and no-synth-helpers passes"
                            .to_owned()
                    }
                });
            outcome.errors.insert(item.cache_key.clone(), reason);
            remaining.push(*item);
        }
        Ok(remaining)
    }
    #[cfg(not(windows))]
    {
        let _ = (&cmd, &stem_to_key);
        Ok(group.to_vec())
    }
}

fn parse_tovek_cache_line(stderr: &str, stats: &mut TovekCacheStats) {
    for line in stderr.lines() {
        if let Some(rest) = line.strip_prefix("TOVEK_CACHE ")
            && let Ok(val) = serde_json::from_str::<Value>(rest.trim())
        {
            stats.hits += val.get("hits").and_then(Value::as_u64).unwrap_or(0);
            stats.misses += val.get("misses").and_then(Value::as_u64).unwrap_or(0);
            if stats.executable_sha256.is_none() {
                stats.executable_sha256 = val
                    .get("executable_sha256")
                    .and_then(Value::as_str)
                    .map(str::to_owned);
            }
        }
    }
}

fn parse_folder_fail_lines(stdout: &str, stderr: &str) -> HashMap<String, String> {
    let mut map = HashMap::new();
    for text in [stdout, stderr] {
        let mut lines = text.lines().peekable();
        while let Some(line) = lines.next() {
            if let Some(file) = line.trim().strip_prefix("FAIL ") {
                let file_name = file.trim().to_owned();
                let reason = lines
                    .peek()
                    .map(|next| next.trim())
                    .filter(|next| {
                        !next.is_empty()
                            && !next.starts_with("FAIL ")
                            && !next.starts_with("----")
                            && !next.starts_with("Done:")
                    })
                    .map(str::to_owned)
                    .unwrap_or_else(|| "Tovek decompilation failed".to_owned());
                map.insert(file_name, reason);
            }
        }
    }
    map
}

fn run_single_file_tovek(
    exe: &Path,
    config: &TovekConfig,
    cache_dir: &Path,
    jobs: &[ValidatedJob],
    cancel: &CancelToken,
    outcome: &mut ResolveOutcome,
    progress: &mut Option<&mut dyn FnMut(&str)>,
) -> Result<()> {
    let args = config
        .tovek_args
        .clone()
        .unwrap_or_else(|| vec!["-e".to_owned()]);
    let single_cache = cache_dir
        .join("single-file")
        .join(tool_cache_bucket(exe, &args));
    fs::create_dir_all(&single_cache)?;

    let stage = make_temp_dir("tovek-single")?;
    let _cleanup = TempDirGuard(stage.clone());
    let bc_dir = stage.join("bc");
    let log_dir = stage.join("logs");
    fs::create_dir_all(&bc_dir)?;
    fs::create_dir_all(&log_dir)?;

    let mut uncached = Vec::new();
    for job in jobs {
        cancel.check()?;
        let cached_path = single_cache.join(format!("{}.luau", sanitize_stem(&job.cache_key)));
        if cached_path.is_file()
            && let Ok(text) = fs::read(&cached_path)
            && !text.is_empty()
            && std::str::from_utf8(&text).is_ok()
        {
            outcome.summary.cache.hits += 1;
            outcome.summary.recovered_strict += 1;
            outcome.sources.insert(
                job.cache_key.clone(),
                ResolvedSource {
                    bytes: Arc::<[u8]>::from(text),
                    decompiler: "tovek".to_owned(),
                    from_cache: true,
                },
            );
        } else {
            uncached.push((
                job.cache_key.clone(),
                job.bytes.clone(),
                job.decode_key == 203,
            ));
        }
    }

    if uncached.is_empty() {
        return Ok(());
    }

    let workers = std::thread::available_parallelism()
        .map(|n| n.get().clamp(1, 4))
        .unwrap_or(2)
        .min(uncached.len());

    if let Some(cb) = progress.as_deref_mut() {
        cb(&format!(
            "Tovek single-file: {} bytecode(s) ({workers} workers)...",
            uncached.len()
        ));
    }

    let queue = Mutex::new(uncached.into_iter().enumerate());
    let results: Mutex<Vec<SingleFileResult>> = Mutex::new(Vec::new());

    std::thread::scope(|scope| {
        for _ in 0..workers {
            scope.spawn(|| {
                loop {
                    if cancel.is_cancelled() {
                        break;
                    }
                    let next = {
                        let mut guard = queue.lock().unwrap_or_else(|e| e.into_inner());
                        guard.next()
                    };
                    let Some((idx, (cache_key, bytes, encoded))) = next else {
                        break;
                    };
                    let bc_file =
                        bc_dir.join(format!("j{idx:05}_{}.bin", sanitize_stem(&cache_key)));
                    if let Err(err) = fs::write(&bc_file, &bytes) {
                        results
                            .lock()
                            .unwrap_or_else(|e| e.into_inner())
                            .push((cache_key, Err(err.to_string())));
                        continue;
                    }
                    let label = format!("tovek-{idx:05}-{}", sanitize_stem(&cache_key));
                    let mut cmd = Command::new(exe);
                    cmd.arg(&bc_file);
                    if encoded {
                        for arg in &args {
                            cmd.arg(arg);
                        }
                    }
                    #[cfg(windows)]
                    let res = match crate::process::run(
                        &mut cmd,
                        cancel,
                        Duration::from_secs(120),
                        &log_dir,
                        &label,
                    ) {
                        Ok(out) => {
                            if !out.status.success() {
                                let err_msg =
                                    fs::read_to_string(log_dir.join(format!("{label}.stderr.log")))
                                        .unwrap_or_else(|_| {
                                            String::from_utf8_lossy(&out.stderr).into_owned()
                                        });
                                let trimmed = err_msg.trim().to_owned();
                                Err(if trimmed.is_empty() {
                                    format!("Tovek exited with {}", out.status)
                                } else {
                                    trimmed
                                })
                            } else {
                                // Read complete stdout log file so outputs > 64 KiB are never truncated.
                                let stdout_path = log_dir.join(format!("{label}.stdout.log"));
                                match fs::read(&stdout_path) {
                                    Ok(full) if !full.is_empty() => {
                                        if std::str::from_utf8(&full).is_ok() {
                                            Ok(full)
                                        } else {
                                            Err("Tovek output is not valid UTF-8".to_owned())
                                        }
                                    }
                                    Ok(_) => Err("Tovek returned empty output".to_owned()),
                                    Err(err) => Err(err.to_string()),
                                }
                            }
                        }
                        Err(err) => Err(err.to_string()),
                    };
                    #[cfg(not(windows))]
                    let res: std::result::Result<Vec<u8>, String> =
                        Err("Windows process runner required".to_owned());

                    results
                        .lock()
                        .unwrap_or_else(|e| e.into_inner())
                        .push((cache_key, res));
                }
            });
        }
    });

    cancel.check()?;
    for (cache_key, res) in results.into_inner().unwrap_or_else(|e| e.into_inner()) {
        outcome.summary.cache.misses += 1;
        match res {
            Ok(bytes) => {
                let cached_path = single_cache.join(format!("{}.luau", sanitize_stem(&cache_key)));
                let tmp_cache = single_cache.join(format!(
                    ".tmp-{}-{}.luau",
                    std::process::id(),
                    sanitize_stem(&cache_key)
                ));
                if let Ok(mut f) = File::create(&tmp_cache)
                    && f.write_all(&bytes).is_ok()
                {
                    let _ = fs::rename(&tmp_cache, &cached_path);
                }
                let _ = fs::remove_file(&tmp_cache);
                outcome.summary.recovered_strict += 1;
                outcome.sources.insert(
                    cache_key,
                    ResolvedSource {
                        bytes: Arc::<[u8]>::from(bytes),
                        decompiler: "tovek".to_owned(),
                        from_cache: false,
                    },
                );
            }
            Err(reason) => {
                outcome.errors.insert(cache_key, reason);
            }
        }
    }
    Ok(())
}

fn run_fallback_chain(
    fallbacks: &[FallbackDecompiler],
    cache_dir: &Path,
    unresolved: &[&ValidatedJob],
    cancel: &CancelToken,
    outcome: &mut ResolveOutcome,
    progress: &mut Option<&mut dyn FnMut(&str)>,
) -> Result<()> {
    let stage = make_temp_dir("tovek-fallback")?;
    let _cleanup = TempDirGuard(stage.clone());
    let bc_dir = stage.join("bc");
    let log_dir = stage.join("logs");
    fs::create_dir_all(&bc_dir)?;
    fs::create_dir_all(&log_dir)?;

    let mut pending: Vec<&ValidatedJob> = unresolved.to_vec();
    for (fb_idx, fb) in fallbacks.iter().enumerate() {
        cancel.check()?;
        if pending.is_empty() || !fb.path.is_file() {
            continue;
        }
        if let Some(cb) = progress.as_deref_mut() {
            cb(&format!(
                "Fallback decompiler '{}': {} bytecode(s)...",
                fb.name,
                pending.len()
            ));
        }
        let fb_cache = cache_dir
            .join("fallback")
            .join(sanitize_stem(&fb.name))
            .join(tool_cache_bucket(&fb.path, &fb.args));
        let _ = fs::create_dir_all(&fb_cache);

        let mut still_pending = Vec::new();
        for (idx, item) in pending.into_iter().enumerate() {
            cancel.check()?;
            let cache_key = &item.cache_key;
            let bytes = &item.bytes;
            let cached_path = fb_cache.join(format!("{}.luau", sanitize_stem(cache_key)));
            if cached_path.is_file()
                && let Ok(text) = fs::read(&cached_path)
                && !text.is_empty()
                && std::str::from_utf8(&text).is_ok()
            {
                outcome.summary.cache.hits += 1;
                outcome.summary.recovered_fallback += 1;
                outcome.sources.insert(
                    cache_key.clone(),
                    ResolvedSource {
                        bytes: Arc::<[u8]>::from(text),
                        decompiler: format!("fallback:{}", fb.name),
                        from_cache: true,
                    },
                );
                outcome.errors.remove(cache_key);
                continue;
            }

            let bc_file = bc_dir.join(format!(
                "fb{fb_idx}_{idx:05}_{}.bin",
                sanitize_stem(cache_key)
            ));
            fs::write(&bc_file, bytes)?;
            let mut cmd = Command::new(&fb.path);
            let mut replaced = false;
            for arg in &fb.args {
                if arg == "{file}" {
                    cmd.arg(&bc_file);
                    replaced = true;
                } else {
                    cmd.arg(arg);
                }
            }
            if !replaced {
                cmd.arg(&bc_file);
            }

            #[cfg(windows)]
            {
                let label = format!("fb{fb_idx}-{idx:05}-{}", sanitize_stem(cache_key));
                let res = crate::process::run(
                    &mut cmd,
                    cancel,
                    Duration::from_secs(fb.timeout_secs.clamp(5, 300)),
                    &log_dir,
                    &label,
                );
                if let Ok(out) = res
                    && out.status.success()
                {
                    let full =
                        fs::read(log_dir.join(format!("{label}.stdout.log"))).unwrap_or(out.stdout);
                    if !full.is_empty() && std::str::from_utf8(&full).is_ok() {
                        let _ = fs::write(&cached_path, &full);
                        outcome.summary.recovered_fallback += 1;
                        outcome.sources.insert(
                            cache_key.clone(),
                            ResolvedSource {
                                bytes: Arc::<[u8]>::from(full),
                                decompiler: format!("fallback:{}", fb.name),
                                from_cache: false,
                            },
                        );
                        outcome.errors.remove(cache_key);
                        continue;
                    }
                }
            }
            still_pending.push(item);
        }
        pending = still_pending;
    }
    Ok(())
}

fn tool_cache_bucket(exe: &Path, args: &[String]) -> String {
    let mut hasher: u64 = 0xcbf29ce484222325;
    let mut feed = |bytes: &[u8]| {
        for &b in bytes {
            hasher ^= b as u64;
            hasher = hasher.wrapping_mul(0x100000001b3);
        }
    };
    feed(exe.to_string_lossy().as_bytes());
    if let Ok(meta) = fs::metadata(exe) {
        feed(&meta.len().to_le_bytes());
        if let Ok(modified) = meta.modified()
            && let Ok(dur) = modified.duration_since(UNIX_EPOCH)
        {
            feed(&dur.as_secs().to_le_bytes());
        }
    }
    for arg in args {
        feed(b"\0");
        feed(arg.as_bytes());
    }
    format!("b{hasher:016x}")
}

fn sanitize_stem(value: &str) -> String {
    let cleaned: String = value
        .chars()
        .map(|c| {
            if c.is_ascii_alphanumeric() || c == '_' || c == '-' {
                c
            } else {
                '_'
            }
        })
        .take(48)
        .collect();
    if cleaned.is_empty() {
        "item".to_owned()
    } else {
        cleaned
    }
}

fn make_temp_dir(prefix: &str) -> Result<PathBuf> {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let path = env::temp_dir().join(format!("potassium-{prefix}-{}-{nanos}", std::process::id()));
    fs::create_dir_all(&path)?;
    Ok(path)
}

fn unix_now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

struct TempDirGuard(PathBuf);
impl Drop for TempDirGuard {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

pub fn summary_json(summary: &TovekSummary) -> Value {
    json!(summary)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn base64_encodes_rfc4648_vectors() {
        assert_eq!(encode_base64(b""), "");
        assert_eq!(encode_base64(b"f"), "Zg==");
        assert_eq!(encode_base64(b"fo"), "Zm8=");
        assert_eq!(encode_base64(b"foo"), "Zm9v");
        assert_eq!(encode_base64(b"foobar"), "Zm9vYmFy");
    }

    #[test]
    fn validates_luau_bytecode_headers() {
        assert!(validate_bytecode_header(b"").is_err());
        assert!(validate_bytecode_header(&[0, 1, 2, 3]).is_err());
        assert!(validate_bytecode_header(&[2, 1, 2, 3]).is_err());
        assert!(validate_bytecode_header(&[15, 1, 2, 3]).is_err());
        assert!(validate_bytecode_header(&[6, 1, 2]).is_err());
        assert_eq!(validate_bytecode_header(&[6, 3, 0, 1]).unwrap(), 6);
        assert_eq!(validate_bytecode_header(&[14, 3, 0, 1]).unwrap(), 14);
    }

    #[test]
    fn parses_tovek_cache_and_fail_lines() {
        let stderr = r#"TOVEK_CACHE {"hits":3,"misses":1,"executable_sha256":"deadbeef"}
FAIL s00001_bad.lua
      a builtin call names another function (math)
"#;
        let mut cache = TovekCacheStats::default();
        parse_tovek_cache_line(stderr, &mut cache);
        assert_eq!(cache.hits, 3);
        assert_eq!(cache.misses, 1);
        assert_eq!(cache.executable_sha256.as_deref(), Some("deadbeef"));

        let fails = parse_folder_fail_lines("", stderr);
        assert_eq!(
            fails.get("s00001_bad.lua").map(String::as_str),
            Some("a builtin call names another function (math)")
        );
    }

    #[cfg(windows)]
    #[test]
    fn single_file_tovek_preserves_outputs_above_64kib_and_uses_cache_without_touching_input() {
        let root = make_temp_dir("tovek-unit").unwrap();
        let _guard = TempDirGuard(root.clone());
        let input_dir = root.join("input");
        let cache_dir = root.join("cache");
        fs::create_dir_all(&input_dir).unwrap();

        let bc_path = input_dir.join("sample.bin");
        let bc_bytes = vec![6_u8, 3, 0, 1, 2, 3, 4, 5];
        fs::write(&bc_path, &bc_bytes).unwrap();

        // Mock CLI emits a > 70 KiB Luau file and writes a call counter file to prove caching.
        let calls_file = root.join("calls.txt");
        let mock_cmd = root.join("mock_tovek.cmd");
        fs::write(
            &mock_cmd,
            format!(
                "@echo off\r\nif \"%1\"==\"--version\" (\r\n  echo mock-tovek 1.0\r\n  exit /b 0\r\n)\r\necho call>>\"{}\"\r\npython -c \"print('-- ' + 'x' * 75000)\"\r\n",
                calls_file.display()
            ),
        )
        .unwrap();

        let cfg = json!({
            "tovekPath": mock_cmd.display().to_string(),
            "tovekArgs": ["-e"],
            "tovekAutoUpdate": false,
            "tovekCacheDir": cache_dir.display().to_string(),
        });
        fs::write(
            input_dir.join("potassium-rojo-tui.json"),
            serde_json::to_vec(&cfg).unwrap(),
        )
        .unwrap();

        let jobs = vec![
            BytecodeJob {
                cache_key: "hash_large".to_owned(),
                bytecode_path: bc_path.clone(),
                roblox_encoded: true,
            },
            BytecodeJob {
                cache_key: "hash_large".to_owned(),
                bytecode_path: bc_path.clone(),
                roblox_encoded: true,
            },
        ];
        let opts = ResolveOptions {
            enabled: true,
            allow_auto_update: false,
            application_dir: None,
        };

        let first = resolve_sources(
            &jobs,
            Some(&input_dir),
            &opts,
            &CancelToken::default(),
            None,
        )
        .unwrap();
        assert_eq!(first.summary.unique_bytecodes, 1);
        assert_eq!(first.summary.recovered_strict, 1);
        let src = first.sources.get("hash_large").unwrap();
        assert!(
            src.bytes.len() > 70_000,
            "output must not truncate at 64 KiB"
        );
        assert!(!src.from_cache);
        assert_eq!(
            fs::read_to_string(&calls_file).unwrap().lines().count(),
            1,
            "duplicate hash must only invoke decompiler once"
        );

        // Input folder must remain untouched (no sources/ or rewritten files created).
        assert!(!input_dir.join("sources").exists());
        assert_eq!(fs::read(&bc_path).unwrap(), bc_bytes);

        // Second run must serve from external cache with zero new process invocations.
        let second = resolve_sources(
            &jobs,
            Some(&input_dir),
            &opts,
            &CancelToken::default(),
            None,
        )
        .unwrap();
        assert_eq!(second.summary.cache.hits, 1);
        assert!(second.sources.get("hash_large").unwrap().from_cache);
        assert_eq!(
            fs::read_to_string(&calls_file).unwrap().lines().count(),
            1,
            "second run must hit external cache"
        );
    }

    #[cfg(windows)]
    #[test]
    fn fallback_decompiler_chain_recovers_when_primary_fails() {
        let root = make_temp_dir("tovek-fb").unwrap();
        let _guard = TempDirGuard(root.clone());
        let input_dir = root.join("input");
        let cache_dir = root.join("cache");
        fs::create_dir_all(&input_dir).unwrap();

        let bc_path = input_dir.join("hard.bin");
        fs::write(&bc_path, [6_u8, 3, 0, 1, 9, 9]).unwrap();

        let failing_tovek = root.join("fail_tovek.cmd");
        fs::write(
            &failing_tovek,
            "@echo off\r\nif \"%1\"==\"--version\" (echo mock-fail & exit /b 0)\r\necho refused 1>&2\r\nexit /b 1\r\n",
        )
        .unwrap();

        let secondary = root.join("lunaux_mock.cmd");
        fs::write(
            &secondary,
            "@echo off\r\necho return \"recovered by fallback\"\r\nexit /b 0\r\n",
        )
        .unwrap();

        let cfg = json!({
            "tovekPath": failing_tovek.display().to_string(),
            "tovekAutoUpdate": false,
            "tovekCacheDir": cache_dir.display().to_string(),
            "fallbackDecompilers": [{
                "name": "lunaux",
                "path": secondary.display().to_string(),
                "args": ["{file}"]
            }]
        });
        fs::write(
            input_dir.join("potassium-rojo-tui.json"),
            serde_json::to_vec(&cfg).unwrap(),
        )
        .unwrap();

        let jobs = vec![BytecodeJob {
            cache_key: "hard_hash".to_owned(),
            bytecode_path: bc_path,
            roblox_encoded: true,
        }];
        let opts = ResolveOptions {
            enabled: true,
            allow_auto_update: false,
            application_dir: None,
        };

        let out = resolve_sources(
            &jobs,
            Some(&input_dir),
            &opts,
            &CancelToken::default(),
            None,
        )
        .unwrap();
        assert_eq!(out.summary.recovered_fallback, 1);
        assert_eq!(out.summary.failed, 0);
        let resolved = out.sources.get("hard_hash").unwrap();
        assert_eq!(resolved.decompiler, "fallback:lunaux");
        assert!(String::from_utf8_lossy(&resolved.bytes).contains("recovered by fallback"));
    }

    #[test]
    fn selective_pass2_skips_non_dispatcher_errors() {
        assert!(!should_retry_with_dispatcher(
            "the output needs more locals at once than Luau allows (200)"
        ));
        assert!(!should_retry_with_dispatcher(
            "a builtin call names another function (math) at prototype 702, pc 49901"
        ));
        assert!(!should_retry_with_dispatcher(
            "an open SETLIST without a proved native constructor"
        ));
        assert!(!should_retry_with_dispatcher(
            "prototype 0, pc 11: cannot preserve open call results across an operation without a tuple-order proof"
        ));
        assert!(should_retry_with_dispatcher(
            "control-flow structuring failed: residual goto/label would be invalid Luau"
        ));
        assert!(should_retry_with_dispatcher(""));
        assert!(should_retry_with_dispatcher("generic unknown failure"));
    }

    #[test]
    fn negative_cache_persists_and_reloads() {
        let dir = make_temp_dir("tovek-neg-cache").unwrap();
        let _guard = TempDirGuard(dir.clone());
        let path = dir.join("failed").join("b1234.json");
        let mut map = HashMap::new();
        map.insert(
            "abc123".to_owned(),
            "needs more locals at once than Luau allows (200)".to_owned(),
        );
        save_negative_cache(&path, &map);
        let reloaded = load_negative_cache(&path);
        assert_eq!(reloaded, map);
    }

    #[test]
    fn detects_wrong_decode_key_errors() {
        assert!(looks_like_wrong_decode_key("invalid opcode 0xfe at pc 3"));
        assert!(looks_like_wrong_decode_key(
            "Failed to parse bytecode header"
        ));
        assert!(!looks_like_wrong_decode_key(
            "control-flow structuring failed: residual goto/label"
        ));
    }

    #[cfg(windows)]
    #[test]
    fn rsb1_container_unpacks_and_pass4_recovers_when_decompiler_refuses() {
        let root = make_temp_dir("tovek-pass4").unwrap();
        let _guard = TempDirGuard(root.clone());
        let input_dir = root.join("input");
        let cache_dir = root.join("cache");
        fs::create_dir_all(&input_dir).unwrap();

        // Load real Luau v14 fixture and wrap it in an XXH32-scrambled RSB1 container.
        let fixture = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("tests/fixtures/native-export-smoke/bytecode/smoke2.bin");
        let raw_bc = fs::read(&fixture).unwrap();
        let compressed = zstd::stream::encode_all(raw_bc.as_slice(), 1).unwrap();
        let mut plain_rsb1 = Vec::new();
        plain_rsb1.extend_from_slice(b"RSB1");
        plain_rsb1.extend_from_slice(&(raw_bc.len() as u32).to_le_bytes());
        plain_rsb1.extend_from_slice(&compressed);
        let h = crate::bytecode::xxh32(&plain_rsb1, 42).to_le_bytes();
        let scrambled: Vec<u8> = plain_rsb1
            .iter()
            .enumerate()
            .map(|(i, &b)| b ^ h[i & 3].wrapping_add((i as u8).wrapping_mul(41)))
            .collect();

        let bc_path = input_dir.join("scrambled.bin");
        fs::write(&bc_path, &scrambled).unwrap();

        let failing_tovek = root.join("fail_tovek.cmd");
        fs::write(
            &failing_tovek,
            "@echo off\r\nif \"%1\"==\"--version\" (echo mock-fail & exit /b 0)\r\necho refused by mock 1>&2\r\nexit /b 1\r\n",
        )
        .unwrap();

        let cfg = json!({
            "tovekPath": failing_tovek.display().to_string(),
            "tovekAutoUpdate": false,
            "tovekCacheDir": cache_dir.display().to_string(),
            "tovekDisasmFallback": true,
        });
        fs::write(
            input_dir.join("potassium-rojo-tui.json"),
            serde_json::to_vec(&cfg).unwrap(),
        )
        .unwrap();

        let jobs = vec![BytecodeJob {
            cache_key: "rsb1_v14".to_owned(),
            bytecode_path: bc_path,
            roblox_encoded: true, // Intentionally wrong: auto-key detection should flip to 1!
        }];
        let opts = ResolveOptions {
            enabled: true,
            allow_auto_update: false,
            application_dir: None,
        };
        let out = resolve_sources(
            &jobs,
            Some(&input_dir),
            &opts,
            &CancelToken::default(),
            None,
        )
        .unwrap();
        assert_eq!(out.summary.unpacked_containers, 1);
        assert_eq!(out.summary.recovered_disasm, 1);
        assert_eq!(out.summary.failed, 0);
        let src = out.sources.get("rsb1_v14").unwrap();
        assert_eq!(src.decompiler, "bytecode-disasm");
        let text = String::from_utf8_lossy(&src.bytes);
        assert!(text.contains("--!nocheck"));
        assert!(text.contains("container=rsb1-scrambled"));
        assert!(text.contains("key=1"));
        assert!(text.contains("return nil"));
    }
}
