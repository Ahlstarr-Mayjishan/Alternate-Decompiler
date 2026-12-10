//! Parallel `decompile-folder` execution (Pass 1 strict, Pass 1b auto-key retry, Pass 2/2b dispatcher) and negative cache.

use super::config::{
    ResolveOutcome, ResolvedSource, TempDirGuard, TovekCacheStats, TovekConfig, ValidatedJob,
    encode_base64, make_temp_dir, sanitize_stem, tool_cache_bucket,
};
use crate::Result;
use crate::control::CancelToken;
use serde_json::Value;
use std::{
    collections::{BTreeMap, HashMap, HashSet},
    fs,
    path::Path,
    process::Command,
    sync::Arc,
    time::Duration,
};

#[derive(Clone, Copy, PartialEq, Eq)]
enum FolderPassMode {
    Strict,
    Dispatcher,
    NoSynthDispatcher,
}

pub(crate) fn looks_like_wrong_decode_key(reason: &str) -> bool {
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

pub(crate) fn should_retry_with_dispatcher(reason: &str) -> bool {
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

pub(crate) fn load_negative_cache(path: &Path) -> HashMap<String, String> {
    fs::read(path)
        .ok()
        .and_then(|bytes| serde_json::from_slice::<HashMap<String, String>>(&bytes).ok())
        .unwrap_or_default()
}

pub(crate) fn save_negative_cache(path: &Path, map: &HashMap<String, String>) {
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

pub(crate) fn run_tovek_folder_passes(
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
        let result = match crate::process::run(&mut cmd, cancel, timeout, &log_dir, label) {
            Ok(result) => result,
            Err(err) => {
                // A timeout or spawn failure in one batch must not abort the whole convert:
                // record the reason per script and let later passes (fallback chain, disasm) run.
                cancel.check()?;
                let reason = format!("Tovek {label} batch failed: {err}");
                for item in group {
                    outcome
                        .errors
                        .insert(item.cache_key.clone(), reason.clone());
                }
                return Ok(group.to_vec());
            }
        };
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

pub(crate) fn parse_tovek_cache_line(stderr: &str, stats: &mut TovekCacheStats) {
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

pub(crate) fn parse_folder_fail_lines(stdout: &str, stderr: &str) -> HashMap<String, String> {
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
