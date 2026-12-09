//! Legacy single-file Tovek worker pool and Pass 3 external fallback decompiler chain.

use super::config::{
    FallbackDecompiler, ResolveOutcome, ResolvedSource, TempDirGuard, TovekConfig, ValidatedJob,
    make_temp_dir, sanitize_stem, tool_cache_bucket,
};
use crate::Result;
use crate::control::CancelToken;
use std::{
    fs::{self, File},
    io::Write,
    path::Path,
    process::Command,
    sync::{Arc, Mutex},
    time::Duration,
};

type SingleFileResult = (String, std::result::Result<Vec<u8>, String>);

pub(crate) fn run_single_file_tovek(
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

pub(crate) fn run_fallback_chain(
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
