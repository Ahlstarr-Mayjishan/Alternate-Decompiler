//! Supervised conversion & Tovek auto-update orchestration for both TUI and CLI modes.

use super::browser::{available_output, output_folder_name};
use super::reference;
use super::workers::{JobUpdate, find_converter, is_input};
use rbxl_script_extractor::control::CancelToken;
use rbxl_script_extractor::tovek::{self, ResolveOptions};
use std::{
    env, fs,
    path::{Path, PathBuf},
    process::Command,
    sync::mpsc::{self, Receiver},
};

pub(crate) struct ExportParams {
    pub(crate) manifest: PathBuf,
    pub(crate) destination: PathBuf,
    pub(crate) output_is_parent: bool,
    pub(crate) workspace: PathBuf,
    pub(crate) reference_options: reference::Options,
    pub(crate) tovek_enabled: bool,
    pub(crate) tovek_auto_update: bool,
}

pub(crate) fn spawn_export(params: ExportParams) -> (Receiver<JobUpdate>, CancelToken) {
    let output_name = output_folder_name(Some(&params.manifest));
    let converter = find_converter();
    let log_base = env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(Path::to_path_buf))
        .unwrap_or_else(|| params.workspace.clone());
    let (send, receive) = mpsc::channel();
    let cancel = CancelToken::default();
    let cancel_worker = cancel.clone();

    std::thread::spawn(move || {
        let _worker = rbxl_script_extractor::control::WorkerGuard::enter();
        let destination = if params.output_is_parent {
            match available_output(&params.destination, &output_name) {
                Ok(path) => path,
                Err(error) => {
                    let _ = send.send(JobUpdate::Finished(Err(error.to_string())));
                    return;
                }
            }
        } else {
            params.destination
        };
        let _ = send.send(JobUpdate::Destination(destination.clone()));
        let mut log = match rbxl_script_extractor::diagnostics::TaskLog::create(
            &log_base,
            &params.manifest,
            &destination,
        ) {
            Ok(log) => log,
            Err(error) => {
                let _ = send.send(JobUpdate::Finished(Err(format!(
                    "Cannot create diagnostics log: {error}. Check write permissions and free space."
                ))));
                return;
            }
        };
        let _ = send.send(JobUpdate::Log(log.path.clone()));
        let log_directory = log.directory.clone();
        let tovek_opts = ResolveOptions {
            enabled: params.tovek_enabled,
            allow_auto_update: params.tovek_auto_update,
            application_dir: Some(log_base.clone()),
        };

        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(
            || -> Result<String, String> {
                cancel_worker.check().map_err(|e| e.to_string())?;
                let _ = log.record("Validating input and destination");
                let _ = send.send(JobUpdate::Stage("Validating input and sources".to_owned()));
                let native = rbxl_script_extractor::native_export::is_native_export(&params.manifest);
                let ahl_folder =
                    params.manifest.is_dir() && params.manifest.join("export.ahl").is_file();
                if !is_input(&params.manifest)
                    || !(params.manifest.is_file() || native || ahl_folder)
                    || !destination.parent().is_some_and(Path::is_dir)
                {
                    return Err(
                        "Selected source or destination is no longer valid. Select it again and retry."
                            .to_owned(),
                    );
                }
                let project_name = destination
                    .file_name()
                    .map(|n| n.to_string_lossy().into_owned())
                    .filter(|n| !n.is_empty())
                    .unwrap_or_else(|| "Potassium Studio Import".to_owned());

                if native || ahl_folder || rbxl_script_extractor::import::supported(&params.manifest) {
                    let mut on_stage = |stage: &str| {
                        let _ = log.record(stage);
                        let _ = send.send(JobUpdate::Stage(stage.to_owned()));
                    };
                    return rbxl_script_extractor::convert_result_with_options(
                        &params.manifest,
                        &destination,
                        &project_name,
                        &cancel_worker,
                        &tovek_opts,
                        Some(&mut on_stage),
                    )
                    .map_err(|e| e.to_string())
                    .map(|msg| polish_output(&destination, msg));
                }

                let summary = rbxl_script_extractor::inspect_with_cancel(
                    &params.manifest,
                    &cancel_worker,
                )
                .map_err(|e| format!("Invalid export: {e}"))?;
                if !summary.starts_with("Legacy v1:") {
                    let _ = log.record("Writing hierarchy workspace directly");
                    let _ = send.send(JobUpdate::Stage(
                        "Writing script and remote workspace".to_owned(),
                    ));
                    return rbxl_script_extractor::convert_result_with_options(
                        &params.manifest,
                        &destination,
                        &project_name,
                        &cancel_worker,
                        &tovek_opts,
                        None,
                    )
                    .map_err(|e| e.to_string())
                    .map(|msg| polish_output(&destination, msg));
                }

                let converter = converter.ok_or(
                    "Place the matching manifest_to_rojo.exe beside this app for legacy v1 input.",
                )?;
                let _ = log.record("Checking legacy converter version");
                let version = rbxl_script_extractor::process::run(
                    Command::new(&converter).arg("--version"),
                    &cancel_worker,
                    std::time::Duration::from_secs(10),
                    &log_directory,
                    "version",
                )
                .map_err(|e| e.to_string())?;
                let expected = format!("potassium-rojo {} hierarchy-v2", env!("CARGO_PKG_VERSION"));
                if !version.status.success()
                    || String::from_utf8_lossy(&version.stdout).trim() != expected
                {
                    return Err(format!(
                        "Matching converter {} hierarchy-v2 required beside this app. Reinstall both executables from the same release.",
                        env!("CARGO_PKG_VERSION")
                    ));
                }
                let transaction = rbxl_script_extractor::OutputTransaction::new(&destination)
                    .map_err(|e| e.to_string())?;
                let child_output = transaction.path().join("project");
                let _ = log.record(
                    "Building legacy project inside owned staging; streams: converter.stdout.log, converter.stderr.log",
                );
                let _ = send.send(JobUpdate::Stage("Building the Rojo project".to_owned()));
                let output = rbxl_script_extractor::process::run(
                    Command::new(&converter)
                        .arg(&params.manifest)
                        .arg(&child_output)
                        .arg(project_name),
                    &cancel_worker,
                    std::time::Duration::from_secs(300),
                    &log_directory,
                    "converter",
                )
                .map_err(|e| e.to_string())?;
                if !output.status.success() {
                    let details = String::from_utf8_lossy(&output.stderr);
                    let _ = log.record(&format!(
                        "Legacy converter exit status: {}\n{details}",
                        output.status
                    ));
                    return Err(details
                        .lines()
                        .rev()
                        .find(|line| !line.trim().is_empty())
                        .unwrap_or("Converter failed; open its full error log with L.")
                        .to_owned());
                }
                // A zero exit code alone is insufficient evidence of a complete export.
                let _: serde_json::Value = serde_json::from_slice(
                    &fs::read(child_output.join("default.project.json")).map_err(|e| {
                        format!("Converter did not create a complete project: {e}")
                    })?,
                )
                .map_err(|e| e.to_string())?;
                let _: serde_json::Value = serde_json::from_slice(
                    &fs::read(child_output.join("studio-import-manifest.json")).map_err(|e| {
                        format!("Converter did not create its import manifest: {e}")
                    })?,
                )
                .map_err(|e| e.to_string())?;
                let _ = log.record("Publishing completed workspace");
                transaction
                    .publish_subdir("project", &cancel_worker)
                    .map_err(|e| e.to_string())?;
                Ok(String::from_utf8_lossy(&output.stdout)
                    .lines()
                    .rev()
                    .find(|line| !line.trim().is_empty())
                    .unwrap_or("Created legacy workspace.")
                    .to_owned())
            },
        ))
        .unwrap_or_else(|_| {
            Err("Export worker encountered an unexpected error. Unfinished staging was removed; retry or open the log with L.".to_owned())
        });

        let result = if result.is_ok() {
            let _ = log.record(
                "Workspace published. Building source links in a supervised background task.",
            );
            let _ = send.send(JobUpdate::Stage(
                "Mapping script links · Esc cancels".to_owned(),
            ));
            let analysis = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                reference::analyze(
                    &destination,
                    &log_base,
                    &log_directory,
                    &params.reference_options,
                    &cancel_worker,
                )
            }))
            .unwrap_or_else(|_| {
                Err(
                    "Background source-link worker stopped unexpectedly; the converted workspace is preserved."
                        .to_owned(),
                )
            });
            match analysis {
                Ok(outcome) => {
                    let _ = send.send(JobUpdate::Reference(outcome.details(&destination)));
                    Ok(outcome.status())
                }
                Err(error) => {
                    let _ = log.record(&format!("LINK ANALYSIS INCOMPLETE: {error}"));
                    let _ = send.send(JobUpdate::Reference(vec![
                        format!("Source links incomplete: {error}"),
                        "Converted files are preserved. L opens the complete log.".to_owned(),
                    ]));
                    Ok(reference::incomplete(cancel_worker.is_cancelled()))
                }
            }
        } else if cancel_worker.is_cancelled() {
            Err(
                "Cancelled safely. Output was not published; press C to retry. L opens the log."
                    .to_owned(),
            )
        } else {
            result
        };

        let _ = log.record(&match &result {
            Ok(message) => format!("COMPLETED: {message}"),
            Err(message) => format!("FAILED: {message}"),
        });
        let _ = send.send(JobUpdate::Finished(result));
    });

    (receive, cancel)
}

pub(crate) fn spawn_tovek_update(
    application: PathBuf,
) -> (Receiver<Result<tovek::UpdateOutcome, String>>, CancelToken) {
    let (send, receive) = mpsc::channel();
    let cancel = CancelToken::default();
    let cancel_worker = cancel.clone();
    std::thread::spawn(move || {
        let _worker = rbxl_script_extractor::control::WorkerGuard::enter();
        let res = tovek::update_tovek(Some(&application), None, false, false, &cancel_worker)
            .map_err(|e| e.to_string());
        let _ = send.send(res);
    });
    (receive, cancel)
}

pub(crate) fn run_cli_convert(
    input: &Path,
    output: &Path,
    name: &str,
    tovek_enabled: bool,
    tovek_auto_update: bool,
    polish_enabled: bool,
    annotate_types: bool,
) -> ! {
    let application = env::current_exe()
        .ok()
        .and_then(|path| path.parent().map(Path::to_path_buf))
        .unwrap_or_else(|| PathBuf::from("."));
    let cancel = CancelToken::default();
    let opts = ResolveOptions {
        enabled: tovek_enabled,
        allow_auto_update: tovek_auto_update,
        application_dir: Some(application.clone()),
    };
    match rbxl_script_extractor::convert_result_with_options(
        input, output, name, &cancel, &opts, None,
    ) {
        Ok(message) => {
            println!("{message}");
            if polish_enabled {
                match rbxl_script_extractor::decompile_polish::polish_path_with_options(
                    output,
                    None,
                    true,
                    annotate_types,
                ) {
                    Ok(summary) => {
                        println!(
                            "Polished workspace: modified {}/{} scripts, renamed {} vars, decoded {} obf literals (avg readability {:.1}/100)",
                            summary.files_modified,
                            summary.files_scanned,
                            summary.total_renames,
                            summary.total_decoded_string_chars + summary.total_decoded_obf_literals,
                            summary.average_readability_score
                        );
                    }
                    Err(err) => {
                        eprintln!("Polish warning (continuing with unpolished sources): {err}");
                    }
                }
            }
            let mut log = match rbxl_script_extractor::diagnostics::TaskLog::create(
                &application,
                input,
                output,
            ) {
                Ok(log) => log,
                Err(error) => {
                    eprintln!(
                        "Workspace created; links incomplete: cannot create diagnostics log: {error}. Exported files are preserved."
                    );
                    std::process::exit(2);
                }
            };
            let _ = log.record("Workspace published; mapping source links in background.");
            match reference::analyze(
                output,
                &application,
                &log.directory,
                &reference::Options::default(),
                &cancel,
            ) {
                Ok(outcome) => {
                    let status = outcome.status();
                    let _ = log.record(&status);
                    println!("{status}");
                }
                Err(error) => {
                    let _ = log.record(&format!("LINK ANALYSIS INCOMPLETE: {error}"));
                    eprintln!(
                        "Workspace created; links incomplete: {error}. Exported files are preserved. Log: {}",
                        log.path.display()
                    );
                    std::process::exit(2);
                }
            }
            std::process::exit(0);
        }
        Err(error) => {
            eprintln!("{error}");
            std::process::exit(1);
        }
    }
}

/// Default-path readability: polish the converted workspace in place unless the user opted out
/// with `POTASSIUM_RAW=1` (exact-diff mode). Failures never fail the conversion.
fn polish_output(destination: &Path, message: String) -> String {
    if std::env::var_os("POTASSIUM_RAW").is_some_and(|v| v == "1") {
        return message;
    }
    match rbxl_script_extractor::decompile_polish::polish_path_with_options(
        destination,
        None,
        true,
        false,
    ) {
        Ok(summary) => format!(
            "{message}\nPolished {}/{} scripts, renamed {} names (avg readability {:.1}/100). Set POTASSIUM_RAW=1 for raw output.",
            summary.files_modified,
            summary.files_scanned,
            summary.total_renames,
            summary.average_readability_score
        ),
        Err(err) => format!("{message}\nPolish skipped: {err}"),
    }
}
