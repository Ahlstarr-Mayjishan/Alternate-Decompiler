//! Verified GitHub auto-updater (`Kiet1308/Tovek`) and binary version probing.

use super::config::{
    ResolveOptions, TempDirGuard, TovekConfig, make_temp_dir, managed_install_root, unix_now,
};
use crate::Result;
use crate::control::CancelToken;
use serde::{Deserialize, Serialize};
use std::{
    env, fs,
    path::{Path, PathBuf},
    process::Command,
    time::Duration,
};

const UPDATE_COOLDOWN_SECS: u64 = 24 * 60 * 60;
#[cfg(windows)]
const UPDATE_SCRIPT_PS1: &str = include_str!("../../scripts/Update-Tovek.ps1");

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

pub(crate) fn maybe_auto_update(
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

pub(crate) fn probe_version(exe: &Path, cancel: &CancelToken) -> Option<String> {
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
