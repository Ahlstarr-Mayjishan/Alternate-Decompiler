//! Pure TUI panel rendering helpers (100% English UI copy).

use super::browser::Entry;
use super::renderer::{display_width, fit};
use super::workers::is_input;
use std::path::{Path, PathBuf};

#[derive(Default, Debug, Clone, PartialEq, Eq)]
pub(crate) struct ExportStats {
    pub(crate) scripts: usize,
    pub(crate) local_scripts: usize,
    pub(crate) module_scripts: usize,
    pub(crate) remote_events: usize,
    pub(crate) remote_functions: usize,
    pub(crate) unreliable_events: usize,
}

impl ExportStats {
    pub(crate) fn from_manifest(value: &serde_json::Value) -> Option<Self> {
        let mut stats = Self::default();
        let version = value
            .get("schemaVersion")
            .and_then(|v| v.as_u64())
            .unwrap_or(1);
        let records: Vec<&serde_json::Value> = match version {
            2 => value.get("nodes")?.as_array()?.iter().collect(),
            1 => value
                .get("scripts")?
                .as_array()?
                .iter()
                .chain(
                    value
                        .get("remotes")
                        .and_then(|v| v.as_array())
                        .into_iter()
                        .flatten(),
                )
                .collect(),
            _ => return None,
        };
        for node in records {
            match node.get("className")?.as_str()? {
                "Script" => stats.scripts += 1,
                "LocalScript" => stats.local_scripts += 1,
                "ModuleScript" => stats.module_scripts += 1,
                "RemoteEvent" => stats.remote_events += 1,
                "RemoteFunction" => stats.remote_functions += 1,
                "UnreliableRemoteEvent" => stats.unreliable_events += 1,
                _ => {}
            }
        }
        Some(stats)
    }

    pub(crate) fn all_scripts(&self) -> usize {
        self.scripts + self.local_scripts + self.module_scripts
    }

    pub(crate) fn all_remotes(&self) -> usize {
        self.remote_events + self.remote_functions + self.unreliable_events
    }

    pub(crate) fn compact(&self) -> String {
        format!(
            "Remote {} · Script {} · Local {} · Module {} · All scripts {}",
            self.all_remotes(),
            self.scripts,
            self.local_scripts,
            self.module_scripts,
            self.all_scripts()
        )
    }

    pub(crate) fn lines(&self) -> Vec<String> {
        vec![
            format!("All scripts      {}", self.all_scripts()),
            format!("Script           {}", self.scripts),
            format!("LocalScript      {}", self.local_scripts),
            format!("ModuleScript     {}", self.module_scripts),
            String::new(),
            format!("All remotes      {}", self.all_remotes()),
            format!("RemoteEvent      {}", self.remote_events),
            format!("RemoteFunction   {}", self.remote_functions),
            format!("UnreliableRemoteEvent {}", self.unreliable_events),
        ]
    }
}

pub(crate) fn moved_index(current: usize, length: usize, delta: isize) -> usize {
    if length == 0 {
        return 0;
    }
    (current as isize)
        .saturating_add(delta)
        .clamp(0, length as isize - 1) as usize
}

pub(crate) fn move_cursor(
    index: &mut usize,
    offset: &mut usize,
    len: usize,
    visible: usize,
    delta: isize,
) {
    if len == 0 {
        *index = 0;
        *offset = 0;
        return;
    }
    let visible = visible.max(1);
    // Resume keyboard navigation in the viewport after mouse scrolling.
    *index = (*index).clamp(*offset, (*offset + visible - 1).min(len - 1));
    *index = moved_index(*index, len, delta);
    if *index < *offset {
        *offset = *index;
    }
    if *index >= *offset + visible {
        *offset = *index + 1 - visible;
    }
}

pub(crate) fn frame_panel(
    title: &str,
    content: &[String],
    height: usize,
    width: usize,
    focused: bool,
) -> Vec<String> {
    let width = width.max(1);
    let inner = width.saturating_sub(2);
    let title_color = if focused { "\x1b[1;96m" } else { "\x1b[1;97m" };
    let mut rows = vec![format!(
        "┌{}┐",
        fit(&paint(&format!(" {title} "), title_color), inner)
    )];
    for row in content.iter().take(height.saturating_sub(2)) {
        rows.push(format!("│{}│", fit(row, inner)));
    }
    while rows.len() < height.saturating_sub(1) {
        rows.push(format!("│{}│", " ".repeat(inner)));
    }
    rows.truncate(height.saturating_sub(1));
    rows.push(format!("└{}┘", "─".repeat(inner)));
    rows
}

pub(crate) fn nav_panel(
    selected: usize,
    focused: bool,
    height: usize,
    width: usize,
    has_manifest: bool,
    has_target: bool,
    drives: &[PathBuf],
) -> Vec<String> {
    let items = ["Workspace", "Last source", "Export target"];
    let mut content = vec![paint("LOCATIONS", "\x1b[90m")];
    for (index, label) in items.iter().enumerate() {
        let marker = if (index == 1 && !has_manifest) || (index == 2 && !has_target) {
            "· "
        } else {
            "▸ "
        };
        let row = format!(
            "{}{}{}",
            if selected == index && focused {
                "› "
            } else {
                "  "
            },
            marker,
            label
        );
        content.push(if selected == index && focused {
            paint(&row, "\x1b[30;46m")
        } else {
            row
        });
    }
    content.push(String::new());
    content.push(paint("DRIVES · D", "\x1b[90m"));
    for (index, path) in drives
        .iter()
        .enumerate()
        .skip(sidebar_drive_start(selected, height))
    {
        let active = focused && selected == index + 3;
        let row = format!("{}▣ {}", if active { "› " } else { "  " }, path.display());
        content.push(if active {
            paint(&row, "\x1b[30;46m")
        } else {
            row
        });
    }
    frame_panel("PLACES", &content, height, width, focused)
}

pub(crate) fn sidebar_drive_start(selected: usize, height: usize) -> usize {
    selected
        .saturating_sub(3)
        .saturating_sub(height.saturating_sub(8).saturating_sub(1))
}

pub(crate) fn manifest_summary(value: &serde_json::Value) -> (Vec<String>, Option<ExportStats>) {
    let Some(stats) = ExportStats::from_manifest(value) else {
        return (vec!["Unsupported or malformed manifest".to_owned()], None);
    };
    let mut lines = stats.lines();
    lines.push(String::new());
    lines.push(format!(
        "Schema           v{}",
        value
            .get("schemaVersion")
            .and_then(|v| v.as_u64())
            .unwrap_or(1)
    ));
    lines.push(format!(
        "Nodes            {}",
        value
            .get("nodes")
            .and_then(|v| v.as_array())
            .map_or(0, Vec::len)
    ));
    lines.push(format!(
        "Failed sources   {}",
        value
            .pointer("/stats/failed")
            .and_then(|v| v.as_u64())
            .unwrap_or(0)
    ));
    lines.push(format!(
        "Place            {}",
        value
            .get("placeId")
            .map_or("—".to_owned(), ToString::to_string)
    ));
    (lines, Some(stats))
}

pub(crate) fn detail_panel(
    manifest: Option<&Path>,
    selected: Option<&Entry>,
    info: &[String],
    height: usize,
    width: usize,
) -> Vec<String> {
    let mut content = Vec::new();
    if let Some(entry) = selected {
        content.push(paint("BROWSER ITEM", "\x1b[90m"));
        content.push(entry.label.trim_end_matches('/').to_owned());
        content.push(if entry.is_dir {
            "Folder".to_owned()
        } else {
            "Input file".to_owned()
        });
        content.push(String::new());
        content.push(paint("LOCATION", "\x1b[90m"));
        content.extend(wrap_text(
            &entry.path.display().to_string(),
            width.saturating_sub(4),
        ));
        if !entry.is_dir {
            content.push(String::new());
            content.push("Enter to load details".to_owned());
        }
    } else {
        content.push("Choose an item from either browser.".to_owned());
    }
    if let Some(path) = manifest
        && selected.is_none_or(|entry| entry.path == path)
    {
        content.push(String::new());
        content.push(paint("INPUT", "\x1b[90m"));
        content.extend(info.iter().cloned());
    }
    frame_panel("PREVIEW", &content, height, width, false)
}

pub(crate) fn job_panel(
    status: &str,
    loading: Option<std::time::Instant>,
    height: usize,
    width: usize,
) -> Vec<String> {
    let mut content = Vec::new();
    if let Some(started) = loading {
        content.push(format!("Running · {}s", started.elapsed().as_secs()));
        content.push(loading_bar(
            width.saturating_sub(4),
            started.elapsed().as_millis() as usize,
        ));
    }
    content.extend(wrap_text(status, width.saturating_sub(4)));
    frame_panel("PROCESSES", &content, height, width, false)
}

pub(crate) fn compact_overview_panel(
    stats: Option<&ExportStats>,
    info: &[String],
    height: usize,
    width: usize,
) -> Vec<String> {
    let content = if let Some(stats) = stats {
        vec![
            format!("Script {}", stats.scripts),
            format!("LocalScript {}", stats.local_scripts),
            format!("ModuleScript {}", stats.module_scripts),
            format!("RemoteEvent {}", stats.remote_events),
            format!("RemoteFunction {}", stats.remote_functions),
            format!("UnreliableRemoteEvent {}", stats.unreliable_events),
        ]
    } else if info.is_empty() {
        vec!["Open an export to load counts.".to_owned()]
    } else {
        info.iter()
            .flat_map(|line| wrap_text(line, width.saturating_sub(4)))
            .collect()
    };
    frame_panel("EXPORT OVERVIEW", &content, height, width, false)
}

pub(crate) fn manifest_panel(
    path: Option<&Path>,
    info: &[String],
    height: usize,
    width: usize,
    title: &str,
) -> Vec<String> {
    let mut content = Vec::new();
    if let Some(path) = path {
        content.push(path.file_name().map_or_else(
            || "manifest.json".to_owned(),
            |n| n.to_string_lossy().into_owned(),
        ));
        content.extend(info.iter().cloned());
    } else {
        content.push("Open an AHL / Roblox file".to_owned());
        content.push("or manifest.json to load counts.".to_owned());
    }
    frame_panel(title, &content, height, width, false)
}

pub(crate) fn metadata_panel(selected: Option<&Entry>, height: usize, width: usize) -> Vec<String> {
    let mut content = Vec::new();
    if let Some(entry) = selected {
        let name = entry.path.file_name().map_or_else(
            || entry.label.clone(),
            |name| name.to_string_lossy().into_owned(),
        );
        content.push(format!("FileName  {name}"));
        content.push(format!(
            "Type      {}",
            if entry.is_dir { "Folder" } else { "Input file" }
        ));
        if let Some(bytes) = entry.bytes {
            content.push(format!("FileSize  {bytes} bytes"));
        }
        content.push("Location".to_owned());
        if let Some(shortcut) = &entry.shortcut {
            content.push(format!("Shortcut: {}", shortcut.display()));
            content.push("Target folder:".to_owned());
        }
        content.extend(wrap_text(
            &entry.path.display().to_string(),
            width.saturating_sub(4),
        ));
    } else {
        content.push("Select an item to inspect its metadata.".to_owned());
    }
    frame_panel("METADATA", &content, height, width, false)
}

pub(crate) fn target_panel(
    directory: &Path,
    selected: Option<&Path>,
    empty: Option<bool>,
    height: usize,
    width: usize,
    planned: Option<&Path>,
    parent_mode: bool,
) -> Vec<String> {
    let mut content = vec![if selected.is_none() && planned.is_some() {
        "Auto · beside input file".to_owned()
    } else if selected == Some(directory) {
        "Saved export target".to_owned()
    } else {
        "Press S to save this folder".to_owned()
    }];
    if selected.is_some() || planned.is_none() {
        content.extend(wrap_text(
            &directory.display().to_string(),
            width.saturating_sub(4),
        ));
    }
    if parent_mode {
        content.push("Create dedicated output folder:".to_owned());
        if let Some(path) = planned {
            content.extend(wrap_text(
                &path.display().to_string(),
                width.saturating_sub(4),
            ));
        }
    } else if let Some(empty) = empty {
        content.push(if empty {
            "Empty · ready".to_owned()
        } else {
            "Contains files".to_owned()
        });
    }
    frame_panel("OUTPUT PATH", &content, height, width, false)
}

pub(crate) fn wrap_text(value: &str, width: usize) -> Vec<String> {
    let width = width.max(8);
    let mut rows = Vec::new();
    for line in value.lines() {
        let mut row = String::new();
        let mut columns = 0;
        for grapheme in unicode_segmentation::UnicodeSegmentation::graphemes(line, true) {
            let cells = unicode_width::UnicodeWidthStr::width(grapheme);
            if columns + cells > width && !row.is_empty() {
                rows.push(std::mem::take(&mut row));
                columns = 0;
            }
            row.push_str(grapheme);
            columns += cells;
        }
        rows.push(row);
    }
    rows
}

pub(crate) fn lower_panel_widths(width: usize, three_panels: bool) -> [usize; 3] {
    let available = width.saturating_sub(1);
    if !three_panels {
        return [available, 0, 0];
    }
    let content = available.saturating_sub(4);
    let third = content / 3;
    [third, third, content.saturating_sub(third * 2)]
}

pub(crate) fn pane_lines(
    title: &str,
    directory: &Path,
    entries: &[Entry],
    cursor: (usize, usize),
    height: usize,
    focused: bool,
    width: usize,
) -> Vec<String> {
    let (selected, start) = cursor;
    let width = width.max(1);
    let title_color = if focused { "\x1b[1;96m" } else { "\x1b[1;97m" };
    let mut lines = Vec::with_capacity(height);
    lines.push(format!(
        "┌{}┐",
        fit(
            &format!(" {} ", paint(title, title_color)),
            width.saturating_sub(if width >= 12 { 7 } else { 2 })
        ) + if width >= 12 { " [D] " } else { "" }
    ));
    lines.push(format!(
        "│{}│",
        fit(
            &paint(&directory.display().to_string(), "\x1b[90m"),
            width.saturating_sub(2)
        )
    ));
    let visible = height.saturating_sub(3);
    if entries.is_empty() {
        let empty_label = if title.contains("Loading") {
            "  Reading folder…"
        } else if title.contains("Error") {
            "  Could not read folder; R retries"
        } else {
            "  (empty folder)"
        };
        lines.push(format!(
            "│{}│",
            fit(&paint(empty_label, "\x1b[90m"), width.saturating_sub(2))
        ));
    }
    for (offset, entry) in entries.iter().skip(start).take(visible).enumerate() {
        let index = start + offset;
        let active = index == selected && focused;
        let prefix = if active { "› " } else { "  " };
        let marker = if entry.is_dir { "📁 " } else { "· " };
        let label = format!("{prefix}{marker}{}", entry.label);
        let content = if active {
            paint(&label, "\x1b[30;46m")
        } else if entry.is_dir {
            paint(&label, "\x1b[94m")
        } else if is_input(&entry.path) {
            paint(&label, "\x1b[97m")
        } else {
            paint(&label, "\x1b[90m")
        };
        lines.push(format!("│{}│", fit(&content, width.saturating_sub(2))));
    }
    while lines.len() < height.saturating_sub(1) {
        lines.push(format!("│{}│", " ".repeat(width.saturating_sub(2))));
    }
    lines.truncate(height.saturating_sub(1));
    let range = if title.contains("Loading") {
        " Reading… ".to_owned()
    } else if title.contains("Error") {
        " Unavailable ".to_owned()
    } else if entries.is_empty() {
        " 0 items ".to_owned()
    } else {
        format!(
            " {}–{} / {} ",
            start + 1,
            (start + visible).min(entries.len()),
            entries.len()
        )
    };
    let range_width = display_columns(&range);
    let bottom = if range_width < width.saturating_sub(2) {
        format!("{}{}", range, "─".repeat(width - 2 - range_width))
    } else {
        fit(&range, width.saturating_sub(2))
    };
    lines.push(format!("└{}┘", bottom));
    lines
}

pub(crate) fn paint(text: &str, color: &str) -> String {
    format!("{color}{text}\x1b[0m")
}

pub(crate) fn display_columns(text: &str) -> usize {
    display_width(text)
}

pub(crate) fn loading_bar(width: usize, elapsed_ms: usize) -> String {
    let width = width.max(8);
    let marker = 5.min(width);
    let travel = width - marker;
    let phase = elapsed_ms / 70 % (travel * 2).max(1);
    let start = if phase <= travel {
        phase
    } else {
        travel * 2 - phase
    };
    let mut cells = vec!["─"; width];
    for cell in cells.iter_mut().skip(start).take(marker) {
        *cell = "━";
    }
    paint(&cells.concat(), "\x1b[1;96m")
}
