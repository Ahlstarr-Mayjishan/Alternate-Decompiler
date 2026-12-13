#![cfg_attr(not(windows), allow(dead_code))]

#[cfg(not(windows))]
fn main() {
    eprintln!("potassium-rojo-tui currently requires Windows Console.");
}

#[cfg(windows)]
#[path = "tui/renderer.rs"]
mod renderer;

#[cfg(windows)]
#[path = "tui/browser.rs"]
mod browser;

#[cfg(windows)]
#[path = "tui/mcp_setup.rs"]
mod mcp_setup;

#[cfg(windows)]
#[path = "tui/reference.rs"]
mod reference;

#[cfg(windows)]
#[path = "tui/console.rs"]
mod console;

#[cfg(windows)]
#[path = "tui/view.rs"]
mod view;

#[cfg(windows)]
#[path = "tui/workers.rs"]
mod workers;

#[cfg(windows)]
#[path = "tui/convert.rs"]
mod convert;

#[cfg(windows)]
#[path = "tui/layout.rs"]
mod layout;

#[cfg(windows)]
#[path = "tui/state.rs"]
mod state;

#[cfg(windows)]
#[path = "tui/input.rs"]
mod input;

#[cfg(all(windows, test))]
#[path = "tui/tests.rs"]
mod tests;

#[cfg(windows)]
fn main() {
    let raw_args: Vec<_> = std::env::args_os().skip(1).collect();
    if raw_args.first().is_some_and(|a| a == "--help") {
        println!(
            "potassium-rojo-tui [--no-tovek] [--no-tovek-update] [--workspace <folder> | --input <file> | <file>]\n\
             potassium-rojo-tui --inspect <file-or-export-folder>\n\
             potassium-rojo-tui --inspect-bytecode <file.bin|file.luac> [--cfg] [--json]\n\
             potassium-rojo-tui --polish <file-or-workspace> [--in-place | --out <dir>] [--annotate-types] [--json]\n\
             potassium-rojo-tui --diff <old-workspace> <new-workspace> [--compact | --md]\n\
             potassium-rojo-tui --convert [--no-tovek] [--no-tovek-update] [--polish|--no-polish] [--annotate-types] <input> <empty-output-folder> [project-name]\n\
             potassium-rojo-tui --convert-native [--no-tovek] [--no-tovek-update] [--polish|--no-polish] [--annotate-types] <native-export-dir> <empty-output-folder> [project-name]\n\
             potassium-rojo-tui --reindex <converted-workspace> [--spy-log <log.jsonl>] [--previous <old-ws>] [--watch <file>]\n\
             potassium-rojo-tui --query <converted-workspace> <overview|surface|clusters|graph|path|impact|uimap|diff|remote|callers|trace|symbol|table|mechanic|flows|statebus|classes|dossier|health|search|slice> [args...] [--compact]\n\
             potassium-rojo-tui --mcp <converted-workspace>\n\
             potassium-rojo-tui --setup-mcp <converted-workspace>\n\
             potassium-rojo-tui --install-mcp <parent-folder> [<export-subfolder>]\n\
             potassium-rojo-tui --update-tovek [--check]"
        );
        return;
    }
    if raw_args.first().is_some_and(|a| a == "--version") {
        println!(
            "potassium-rojo-tui {} hierarchy-v2",
            env!("CARGO_PKG_VERSION")
        );
        return;
    }
    if raw_args.first().is_some_and(|a| a == "--inspect-bytecode") {
        if raw_args.len() < 2 {
            eprintln!("--inspect-bytecode requires <bytecode-file> [--json]");
            std::process::exit(2);
        }
        let target = std::path::Path::new(&raw_args[1]);
        let as_json = raw_args.iter().skip(2).any(|a| a == "--json");
        let with_cfg = raw_args.iter().skip(2).any(|a| a == "--cfg");
        let bytes = match std::fs::read(target) {
            Ok(b) => b,
            Err(err) => {
                eprintln!("Could not read {}: {err}", target.display());
                std::process::exit(1);
            }
        };
        if with_cfg {
            match rbxl_script_extractor::bytecode::normalize_bytecode(&bytes).and_then(
                |(norm, container)| {
                    let chunk = rbxl_script_extractor::bytecode::parse_chunk(&norm)?;
                    let key = rbxl_script_extractor::bytecode::detect_decode_key(&chunk, true);
                    let cfgs: Vec<_> = chunk
                        .protos
                        .iter()
                        .take(32)
                        .map(|p| rbxl_script_extractor::bytecode::build_proto_cfg(p, key, 64))
                        .collect();
                    let report =
                        rbxl_script_extractor::bytecode::analyze_chunk(&chunk, container, key);
                    Ok((report, cfgs))
                },
            ) {
                Ok((report, cfgs)) => {
                    if as_json {
                        let combined = serde_json::json!({ "report": report, "cfgs": cfgs });
                        println!(
                            "{}",
                            serde_json::to_string_pretty(&combined).unwrap_or_else(|_| "{}".into())
                        );
                    } else {
                        print!(
                            "{}",
                            rbxl_script_extractor::bytecode::format_report_text(&report)
                        );
                        println!("\nStructured HLIL & Control-Flow Graph:");
                        for cfg in &cfgs {
                            print!(
                                "{}",
                                rbxl_script_extractor::bytecode::render_hlil_comments(cfg, 24)
                            );
                            print!(
                                "{}",
                                rbxl_script_extractor::bytecode::format_cfg_comments(cfg, 16)
                            );
                        }
                    }
                    return;
                }
                Err(err) => {
                    eprintln!("Bytecode CFG inspection failed: {err}");
                    std::process::exit(1);
                }
            }
        }
        match rbxl_script_extractor::bytecode::inspect_bytecode_bytes(&bytes) {
            Ok(report) => {
                if as_json {
                    println!(
                        "{}",
                        serde_json::to_string_pretty(&report).unwrap_or_else(|_| "{}".into())
                    );
                } else {
                    print!(
                        "{}",
                        rbxl_script_extractor::bytecode::format_report_text(&report)
                    );
                }
                return;
            }
            Err(err) => {
                eprintln!("Bytecode inspection failed: {err}");
                std::process::exit(1);
            }
        }
    }
    if raw_args.first().is_some_and(|a| a == "--polish") {
        if raw_args.len() < 2 {
            eprintln!(
                "--polish requires <file-or-workspace> [--in-place | --out <dir>] [--annotate-types] [--json]"
            );
            std::process::exit(2);
        }
        let target = std::path::PathBuf::from(&raw_args[1]);
        let mut in_place = false;
        let mut as_json = false;
        let mut annotate_types = false;
        let mut out_dir: Option<std::path::PathBuf> = None;
        let mut idx = 2usize;
        while idx < raw_args.len() {
            let flag = raw_args[idx].to_string_lossy();
            match flag.as_ref() {
                "--in-place" => {
                    in_place = true;
                    idx += 1;
                }
                "--json" => {
                    as_json = true;
                    idx += 1;
                }
                "--annotate-types" => {
                    annotate_types = true;
                    idx += 1;
                }
                "--out" => {
                    if idx + 1 >= raw_args.len() {
                        eprintln!("Missing value for --out");
                        std::process::exit(2);
                    }
                    out_dir = Some(std::path::PathBuf::from(&raw_args[idx + 1]));
                    idx += 2;
                }
                other => {
                    eprintln!("Unknown --polish flag: {other}");
                    std::process::exit(2);
                }
            }
        }
        match rbxl_script_extractor::decompile_polish::polish_path_with_options(
            &target,
            out_dir.as_deref(),
            in_place,
            annotate_types,
        ) {
            Ok(summary) => {
                if as_json {
                    println!(
                        "{}",
                        serde_json::to_string_pretty(&summary).unwrap_or_else(|_| "{}".into())
                    );
                } else {
                    let mode = if in_place {
                        "in-place"
                    } else if out_dir.is_some() {
                        "out-dir"
                    } else {
                        "dry-run audit"
                    };
                    println!(
                        "Polish ({mode}): scanned={} files, modified={}, renamed={} vars, decoded_literals={}, obfuscated_files={}, avg_readability={:.1}/100",
                        summary.files_scanned,
                        summary.files_modified,
                        summary.total_renames,
                        summary.total_decoded_string_chars + summary.total_decoded_obf_literals,
                        summary.obfuscated_files,
                        summary.average_readability_score
                    );
                    if !summary.provenance_counts.is_empty() {
                        let prov: Vec<String> = summary
                            .provenance_counts
                            .iter()
                            .map(|(k, v)| format!("{k}={v}"))
                            .collect();
                        println!("Provenance: {}", prov.join(", "));
                    }
                    for entry in summary.top_renamed_files.iter().take(10) {
                        println!(
                            "  - {} (renames={}, string.char={}, score={}/100, {})",
                            entry.path,
                            entry.renames,
                            entry.decoded_string_chars,
                            entry.readability_score,
                            entry.provenance
                        );
                    }
                }
                return;
            }
            Err(err) => {
                eprintln!("{err}");
                std::process::exit(1);
            }
        }
    }
    if raw_args.first().is_some_and(|a| a == "--diff") {
        if raw_args.len() < 3 {
            eprintln!("--diff requires <old-workspace> <new-workspace> [--compact | --md]");
            std::process::exit(2);
        }
        let mut extra = vec![std::ffi::OsString::from("diff"), raw_args[1].clone()];
        for flag in raw_args.iter().skip(3) {
            extra.push(flag.clone());
        }
        match reference::run_query_or_mcp("query", std::path::Path::new(&raw_args[2]), &extra) {
            Ok(code) => std::process::exit(code),
            Err(err) => {
                eprintln!("{err}");
                std::process::exit(1);
            }
        }
    }
    if raw_args.first().is_some_and(|a| a == "--reindex") {
        if raw_args.len() < 2 {
            eprintln!(
                "--reindex requires <converted-workspace> [--spy-log <path>] [--previous <path>] [--watch <path>]"
            );
            std::process::exit(2);
        }
        let workspace = std::path::PathBuf::from(&raw_args[1]);
        let mut opts = reference::Options::default();
        let mut idx = 2usize;
        while idx < raw_args.len() {
            let flag = raw_args[idx].to_string_lossy();
            if idx + 1 >= raw_args.len() {
                eprintln!("Missing value for {flag}");
                std::process::exit(2);
            }
            let val = std::path::PathBuf::from(&raw_args[idx + 1]);
            match flag.as_ref() {
                "--spy-log" => opts.spy_log = Some(val),
                "--previous" => opts.previous = Some(val),
                "--watch" => opts.watch = Some(val),
                other => {
                    eprintln!("Unknown --reindex flag: {other}");
                    std::process::exit(2);
                }
            }
            idx += 2;
        }
        match reference::run_reindex(&workspace, &opts) {
            Ok(outcome) => {
                println!("{}", outcome.status());
                return;
            }
            Err(err) => {
                eprintln!("{err}");
                std::process::exit(1);
            }
        }
    }
    if raw_args.first().is_some_and(|a| a == "--query") {
        if raw_args.len() < 3 {
            eprintln!(
                "--query requires <converted-workspace> and a subcommand (overview|clusters|graph|path|impact|remote|callers|trace|symbol|table|mechanic|flows|statebus|classes|dossier|health|search|slice)"
            );
            std::process::exit(2);
        }
        match reference::run_query_or_mcp(
            "query",
            std::path::Path::new(&raw_args[1]),
            &raw_args[2..],
        ) {
            Ok(code) => std::process::exit(code),
            Err(err) => {
                eprintln!("{err}");
                std::process::exit(1);
            }
        }
    }
    if raw_args.first().is_some_and(|a| a == "--mcp") {
        if raw_args.len() != 2 {
            eprintln!("--mcp requires <converted-workspace>");
            std::process::exit(2);
        }
        match reference::run_query_or_mcp("mcp", std::path::Path::new(&raw_args[1]), &[]) {
            Ok(code) => std::process::exit(code),
            Err(err) => {
                eprintln!("{err}");
                std::process::exit(1);
            }
        }
    }
    if raw_args
        .first()
        .is_some_and(|a| a == "--setup-mcp" || a == "--register-mcp")
    {
        if raw_args.len() != 2 {
            eprintln!("--setup-mcp requires <converted-workspace>");
            std::process::exit(2);
        }
        match mcp_setup::provision_workspace_mcp(std::path::Path::new(&raw_args[1]), None) {
            Ok(report) => {
                println!(
                    "Provisioned MCP for all AI agents in {} (exe: {}): {}",
                    report.workspace_path,
                    report.exe_path,
                    report.written_files.join(", ")
                );
                let snippet = serde_json::json!({
                    "mcpServers": {
                        "roblox-game-ref": {
                            "command": report.exe_path,
                            "args": ["--mcp", report.workspace_path],
                        }
                    }
                });
                if let Ok(pretty) = serde_json::to_string_pretty(&snippet) {
                    println!(
                        "\nReady-to-paste MCP snippet (also saved in mcp-snippet.json):\n{pretty}"
                    );
                }
                return;
            }
            Err(err) => {
                eprintln!("{err}");
                std::process::exit(1);
            }
        }
    }
    if raw_args.first().is_some_and(|a| a == "--install-mcp") {
        if raw_args.len() < 2 || raw_args.len() > 3 {
            eprintln!("--install-mcp requires <parent-folder> [<export-subfolder>]");
            std::process::exit(2);
        }
        let parent = std::path::Path::new(&raw_args[1]);
        let sub_arg = raw_args.get(2).map(|a| a.to_string_lossy().into_owned());
        match mcp_setup::install_parent_mcp(parent, sub_arg.as_deref(), None) {
            Ok(report) => {
                let parent_str = mcp_setup::normalize_portable_path(parent);
                println!(
                    "Installed MCP client config in {parent_str} (server roblox-game-ref -> {}): {}",
                    report.workspace_path,
                    report.written_files.join(", ")
                );
                if report.written_files.is_empty() {
                    println!(
                        "No files written: existing config files were not valid JSON objects."
                    );
                }
                let snippet = serde_json::json!({
                    "mcpServers": {
                        "roblox-game-ref": {
                            "command": report.exe_path,
                            "args": ["--mcp", report.workspace_path],
                        }
                    }
                });
                if let Ok(pretty) = serde_json::to_string_pretty(&snippet) {
                    println!("\nEquivalent MCP snippet:\n{pretty}");
                }
                return;
            }
            Err(err) => {
                eprintln!("{err}");
                std::process::exit(1);
            }
        }
    }
    if raw_args.first().is_some_and(|a| a == "--update-tovek") {
        let check_only = raw_args.iter().any(|a| a == "--check");
        let app_dir = std::env::current_exe()
            .ok()
            .and_then(|p| p.parent().map(std::path::Path::to_path_buf));
        let cancel = rbxl_script_extractor::control::CancelToken::default();
        match rbxl_script_extractor::tovek::update_tovek(
            app_dir.as_deref(),
            None,
            check_only,
            !check_only,
            &cancel,
        ) {
            Ok(outcome) => {
                println!("{}", outcome.message);
                if outcome.status == "error" {
                    std::process::exit(1);
                }
            }
            Err(err) => {
                eprintln!("{err}");
                std::process::exit(1);
            }
        }
        return;
    }

    let mut tovek_enabled = true;
    let mut tovek_auto_update = true;
    let mut polish_enabled = true;
    let mut annotate_types = false;
    let mut args = Vec::new();
    for arg in raw_args {
        if arg == "--no-tovek" {
            tovek_enabled = false;
        } else if arg == "--no-tovek-update" {
            tovek_auto_update = false;
        } else if arg == "--polish" {
            polish_enabled = true;
        } else if arg == "--no-polish" {
            polish_enabled = false;
        } else if arg == "--annotate-types" {
            annotate_types = true;
        } else {
            args.push(arg);
        }
    }

    if args
        .first()
        .is_some_and(|a| a == "--convert" || a == "--convert-native")
    {
        if !(3..=4).contains(&args.len()) {
            eprintln!("--convert requires an AHL/Roblox/export path and an empty output folder");
            std::process::exit(1);
        }
        let name = args
            .get(3)
            .map(|v| v.to_string_lossy().into_owned())
            .unwrap_or_else(|| "Potassium Import".to_owned());
        convert::run_cli_convert(
            std::path::Path::new(&args[1]),
            std::path::Path::new(&args[2]),
            &name,
            tovek_enabled,
            tovek_auto_update,
            polish_enabled,
            annotate_types,
        );
    }

    if args.first().is_some_and(|a| a == "--inspect") {
        if args.len() != 2 {
            eprintln!("--inspect requires a file or export folder");
            std::process::exit(1);
        }
        match rbxl_script_extractor::inspect(std::path::Path::new(&args[1])) {
            Ok(s) => println!("{s}"),
            Err(e) => {
                eprintln!("{e}");
                std::process::exit(1);
            }
        }
        return;
    }

    if let Err(error) = state::main_loop() {
        eprintln!("Could not start Potassium Rojo TUI: {error}");
        eprintln!("Run it from Windows Terminal or a Windows Console window.");
        eprintln!("Press Enter to close.");
        let _ = std::io::stdin().read_line(&mut String::new());
        std::process::exit(1);
    }
}
