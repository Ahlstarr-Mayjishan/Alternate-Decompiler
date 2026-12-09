//! Core TUI application state, layout geometry, rendering, and event loop.

#[cfg(test)]
use super::browser::persist_config;
use super::browser::{
    BackgroundReader, DirectoryBrowser, DirectoryListing, Entry, logical_drives, output_folder_name,
};
use super::console::Terminal;
use super::convert::{ExportParams, spawn_export, spawn_tovek_update};
use super::reference;
use super::renderer::{ScreenBuffer, display_width, fit};
use super::view::{
    ExportStats, compact_overview_panel, detail_panel, frame_panel, job_panel, lower_panel_widths,
    manifest_panel, metadata_panel, nav_panel, paint, pane_lines, sidebar_drive_start,
    target_panel, wrap_text,
};
use super::workers::{
    JobUpdate, PreviewRequest, PreviewUpdate, SettingsRequest, SettingsUpdate, is_input,
    preview_reader, settings_reader,
};
use rbxl_script_extractor::control::CancelToken;
use rbxl_script_extractor::tovek::{FallbackDecompiler, UpdateOutcome};
use serde::{Deserialize, Serialize};
use std::{
    env, fs, io,
    path::{Path, PathBuf},
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
        mpsc::{self, Receiver},
    },
    time::{Duration, Instant},
};

#[derive(Debug, Default, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct SavedConfig {
    pub(crate) manifest_path: Option<PathBuf>,
    pub(crate) output_dir: Option<PathBuf>,
    #[serde(default)]
    pub(crate) output_is_parent: bool,
    pub(crate) source_browser_dir: Option<PathBuf>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(crate) reference_previous: Option<PathBuf>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(crate) reference_watch: Option<PathBuf>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(crate) tovek_path: Option<PathBuf>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(crate) tovek_args: Option<Vec<String>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(crate) tovek_enabled: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(crate) tovek_auto_update: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(crate) tovek_style: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(crate) tovek_assume_standard_libraries: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(crate) tovek_cache_dir: Option<PathBuf>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub(crate) fallback_decompilers: Vec<FallbackDecompiler>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Panel {
    Sidebar,
    Source,
    Destination,
}

#[derive(Clone, Copy)]
pub(crate) struct Layout {
    pub(crate) width: usize,
    pub(crate) height: usize,
    pub(crate) body_top: usize,
    pub(crate) body_height: usize,
    pub(crate) upper_height: usize,
    pub(crate) lower_height: usize,
    pub(crate) single_browser: bool,
    pub(crate) three_lower_panels: bool,
    pub(crate) sidebar_width: usize,
    pub(crate) manifest_width: usize,
    pub(crate) detail_width: usize,
    pub(crate) browser_width: usize,
    pub(crate) source_x: usize,
    pub(crate) destination_x: usize,
    pub(crate) list_top: usize,
    pub(crate) visible_entries: usize,
}

impl Layout {
    pub(crate) fn new(width: usize, height: usize) -> Self {
        let width = width.max(1);
        let height = height.max(1);
        let single_browser = width < 54;
        let content_width = width.saturating_sub(1);
        let sidebar_width = if width >= 104 {
            (width / 10).clamp(17, 22)
        } else {
            0
        };
        let four_top_columns = width >= 220;
        let detail_width = if !four_top_columns && width >= 142 {
            (width / 4).clamp(30, 42)
        } else {
            0
        };
        let browser_width = if single_browser {
            content_width.max(1)
        } else if four_top_columns {
            content_width
                .saturating_sub(sidebar_width + 8)
                .checked_div(4)
                .unwrap_or(0)
                .max(1)
        } else {
            let gaps = if detail_width > 0 { 6 } else { 4 };
            content_width.saturating_sub(sidebar_width + detail_width + gaps) / 2
        };
        let manifest_width = if four_top_columns { browser_width } else { 0 };
        let detail_width = if four_top_columns {
            browser_width
        } else {
            detail_width
        };
        let source_x = if sidebar_width > 0 {
            sidebar_width + 2
        } else {
            0
        };
        let destination_x = source_x + browser_width + 2;
        let body_top = 3;
        let footer_top = height.saturating_sub(3);
        let body_height = footer_top.saturating_sub(body_top);
        let can_show_lower = body_height >= 12;
        let upper_height = if can_show_lower {
            let lower_reserve = if width >= 96 && body_height >= 15 {
                9
            } else {
                6
            };
            (body_height * 3 / 4)
                .max(6)
                .min(body_height.saturating_sub(lower_reserve))
        } else {
            body_height
        };
        let lower_height = if can_show_lower {
            body_height.saturating_sub(upper_height + 1)
        } else {
            0
        };
        Self {
            width,
            height,
            body_top,
            body_height,
            upper_height,
            lower_height,
            single_browser,
            three_lower_panels: width >= 96,
            sidebar_width,
            manifest_width,
            detail_width,
            browser_width,
            source_x,
            destination_x,
            list_top: body_top + 2,
            visible_entries: upper_height.saturating_sub(3),
        }
    }

    pub(crate) fn panel_at(self, x: usize, y: usize, focused: Panel) -> Option<Panel> {
        if self.sidebar_width > 0
            && x < self.sidebar_width
            && (self.body_top..self.body_top + self.upper_height).contains(&y)
        {
            return Some(Panel::Sidebar);
        }
        if !(self.body_top..self.body_top + self.upper_height).contains(&y) {
            return None;
        }
        if self.single_browser {
            return (x < self.width).then_some(if focused == Panel::Destination {
                Panel::Destination
            } else {
                Panel::Source
            });
        }
        if (self.source_x..self.source_x + self.browser_width).contains(&x) {
            Some(Panel::Source)
        } else if (self.destination_x..self.destination_x + self.browser_width).contains(&x) {
            Some(Panel::Destination)
        } else {
            None
        }
    }

    pub(crate) fn entry_index(self, y: usize, start: usize, len: usize) -> Option<usize> {
        let row = y.checked_sub(self.list_top)?;
        if row >= self.visible_entries {
            return None;
        }
        let index = start + row;
        (index < len).then_some(index)
    }

    pub(crate) fn drive_button_at(self, x: usize, y: usize, focused: Panel) -> Option<Panel> {
        if y != self.body_top || self.browser_width < 12 {
            return None;
        }
        let panel = self.panel_at(x, y, focused)?;
        let left = match panel {
            Panel::Source => self.source_x,
            Panel::Destination if self.single_browser => 0,
            Panel::Destination => self.destination_x,
            Panel::Sidebar => return None,
        };
        (left + self.browser_width - 6..left + self.browser_width - 1)
            .contains(&x)
            .then_some(panel)
    }

    pub(crate) fn sidebar_index(
        self,
        y: usize,
        drive_count: usize,
        selected: usize,
    ) -> Option<usize> {
        if y >= self.body_top + self.upper_height.saturating_sub(1) {
            return None;
        }
        let row = y.checked_sub(self.body_top + 2)?;
        let start = sidebar_drive_start(selected, self.upper_height);
        if row < 3 {
            Some(row)
        } else if row >= 5 && start + row - 5 < drive_count {
            Some(3 + start + row - 5)
        } else {
            None
        }
    }
}

pub(crate) struct App {
    pub(crate) workspace: PathBuf,
    pub(crate) config_path: PathBuf,
    pub(crate) config: SavedConfig,
    pub(crate) source_dir: PathBuf,
    pub(crate) destination_dir: PathBuf,
    pub(crate) source_entries: Arc<[Entry]>,
    pub(crate) destination_entries: Arc<[Entry]>,
    pub(crate) source_index: usize,
    pub(crate) destination_index: usize,
    pub(crate) source_offset: usize,
    pub(crate) destination_offset: usize,
    pub(crate) wheel_remainder: [isize; 2],
    pub(crate) last_pointer: Option<(usize, usize)>,
    pub(crate) destination_empty: Option<bool>,
    pub(crate) listed_source: Option<PathBuf>,
    pub(crate) listed_destination: Option<PathBuf>,
    pub(crate) browsers: [DirectoryBrowser; 2],
    pub(crate) settings_worker: BackgroundReader<SettingsRequest, SettingsUpdate>,
    pub(crate) settings_generation: u64,
    pub(crate) settings_pending: bool,
    pub(crate) export_updates: Option<Receiver<JobUpdate>>,
    pub(crate) export_cancel: Option<CancelToken>,
    pub(crate) tovek_update_rx: Option<Receiver<Result<UpdateOutcome, String>>>,
    pub(crate) tovek_update_cancel: Option<CancelToken>,
    pub(crate) tovek_enabled: bool,
    pub(crate) tovek_auto_update: bool,
    pub(crate) last_log: Option<PathBuf>,
    pub(crate) preview_worker: BackgroundReader<PreviewRequest, PreviewUpdate>,
    pub(crate) preview_pending: bool,
    pub(crate) preview_generation: u64,
    pub(crate) preview_cancel: Option<Arc<AtomicBool>>,
    pub(crate) dirty: bool,
    pub(crate) sidebar_index: usize,
    pub(crate) browser_panel: Panel,
    pub(crate) drives: Vec<PathBuf>,
    pub(crate) drive_picker: Option<usize>,
    pub(crate) last_output: Option<PathBuf>,
    pub(crate) reference_details: Vec<String>,
    pub(crate) shortcut_returns: [Vec<(PathBuf, PathBuf)>; 2],
    pub(crate) manifest_info: Vec<String>,
    pub(crate) stats: Option<ExportStats>,
    pub(crate) panel: Panel,
    pub(crate) confirm_open: bool,
    pub(crate) details_open: bool,
    pub(crate) details_scroll: usize,
    pub(crate) status: String,
    pub(crate) loading_since: Option<Instant>,
    pub(crate) should_quit: bool,
    pub(crate) run_requested: bool,
}

impl Drop for App {
    fn drop(&mut self) {
        if let Some(cancel) = &self.export_cancel {
            cancel.cancel();
        }
        if let Some(cancel) = &self.tovek_update_cancel {
            cancel.cancel();
        }
        if let Some(cancel) = &self.preview_cancel {
            cancel.store(true, Ordering::Release);
        }
        rbxl_script_extractor::control::wait_for_workers(Duration::from_secs(2));
    }
}

impl App {
    pub(crate) fn output_selection(&self) -> Option<(PathBuf, bool)> {
        if let Some(path) = &self.config.output_dir {
            Some((path.clone(), self.config.output_is_parent))
        } else {
            self.config.manifest_path.as_ref().map(|input| {
                (
                    input
                        .parent()
                        .filter(|p| !p.as_os_str().is_empty())
                        .unwrap_or(&self.workspace)
                        .to_path_buf(),
                    true,
                )
            })
        }
    }

    pub(crate) fn planned_output(&self) -> Option<PathBuf> {
        self.output_selection().map(|(parent, parent_mode)| {
            if parent_mode {
                parent.join(output_folder_name(self.config.manifest_path.as_deref()))
            } else {
                parent
            }
        })
    }

    pub(crate) fn navigate_drive(&mut self, path: PathBuf) {
        // Retain the browser last used before entering the shared sidebar.
        if self.browser_panel == Panel::Destination {
            self.destination_dir = path;
        } else {
            self.source_dir = path;
        }
        self.shortcut_returns[usize::from(self.browser_panel == Panel::Destination)].clear();
        self.panel = self.browser_panel;
        self.last_pointer = None;
        self.wheel_remainder = [0; 2];
        self.refresh_entries();
        self.dirty = true;
    }

    pub(crate) fn open_drive_picker(&mut self, panel: Panel) {
        let panel = if panel == Panel::Sidebar {
            self.browser_panel
        } else {
            panel
        };
        self.browser_panel = panel;
        self.panel = panel;
        self.drives = logical_drives();
        let path = if panel == Panel::Destination {
            &self.destination_dir
        } else {
            &self.source_dir
        };
        self.drive_picker = Some(
            self.drives
                .iter()
                .position(|root| path.starts_with(root))
                .unwrap_or(0),
        );
        self.last_pointer = None;
        self.dirty = true;
    }

    pub(crate) fn enter_directory(&mut self, entry: Entry) {
        let slot = usize::from(self.panel == Panel::Destination);
        let current = if slot == 1 {
            &mut self.destination_dir
        } else {
            &mut self.source_dir
        };
        if entry.shortcut.is_some() && *current != entry.path {
            let history = &mut self.shortcut_returns[slot];
            if history.len() == 64 {
                history.remove(0);
            }
            history.push((entry.path.clone(), current.clone()));
        }
        *current = entry.path;
        self.refresh_entries();
    }

    pub(crate) fn drive_picker_layout(
        &self,
        width: usize,
        height: usize,
    ) -> (usize, usize, usize, usize, usize, usize) {
        let box_width = width.saturating_sub(4).clamp(16, 48);
        let box_height = (self.drives.len() + 3)
            .max(4)
            .min(height.saturating_sub(2).max(4));
        let visible = box_height.saturating_sub(3);
        let selected = self.drive_picker.unwrap_or(0);
        let start = selected.saturating_sub(visible.saturating_sub(1));
        (
            width.saturating_sub(box_width) / 2,
            height.saturating_sub(box_height) / 2,
            box_width,
            box_height,
            start,
            visible,
        )
    }

    pub(crate) fn new() -> io::Result<Self> {
        let local_app_data = env::var_os("LOCALAPPDATA")
            .map(PathBuf::from)
            .ok_or_else(|| io::Error::new(io::ErrorKind::NotFound, "LOCALAPPDATA is not set"))?;
        let raw_args: Vec<_> = env::args_os().skip(1).collect();
        let mut tovek_enabled_flag: Option<bool> = None;
        let mut tovek_auto_update_flag: Option<bool> = None;
        let mut args = Vec::new();
        for arg in raw_args {
            if arg == "--no-tovek" {
                tovek_enabled_flag = Some(false);
            } else if arg == "--no-tovek-update" {
                tovek_auto_update_flag = Some(false);
            } else {
                args.push(arg);
            }
        }
        let workspace = if args.len() == 2 && args[0] == "--workspace" {
            PathBuf::from(&args[1])
        } else if args.len() == 2 && args[0] == "--input" {
            PathBuf::from(&args[1])
                .canonicalize()?
                .parent()
                .ok_or_else(|| io::Error::other("Input has no folder"))?
                .to_path_buf()
        } else if args.len() == 1 && is_input(&PathBuf::from(&args[0])) {
            PathBuf::from(&args[0])
                .canonicalize()?
                .parent()
                .ok_or_else(|| io::Error::other("Input has no folder"))?
                .to_path_buf()
        } else if args.is_empty() {
            let potassium = local_app_data.join("Potassium").join("workspace");
            if potassium.is_dir() {
                potassium
            } else {
                env::current_dir()?
            }
        } else {
            return Err(io::Error::other(
                "Usage: potassium-rojo-tui [--no-tovek] [--no-tovek-update] [--workspace <folder> | --input <file> | <file>]",
            ));
        };
        if !workspace.is_dir() {
            return Err(io::Error::new(
                io::ErrorKind::NotFound,
                format!("Potassium workspace was not found: {}", workspace.display()),
            ));
        }
        let config_path = workspace.join("potassium-rojo-tui.json");
        let mut config = fs::read(&config_path)
            .ok()
            .and_then(|bytes| serde_json::from_slice::<SavedConfig>(&bytes).ok())
            .unwrap_or_default();
        if args.len() == 2 && args[0] == "--input" {
            config.manifest_path = Some(PathBuf::from(&args[1]).canonicalize()?);
        } else if args.len() == 1 {
            config.manifest_path = Some(PathBuf::from(&args[0]).canonicalize()?);
        }
        let manifest_info = vec!["Choose a source file to load counts".to_owned()];
        let stats = None;

        let source_dir = config
            .source_browser_dir
            .as_ref()
            .filter(|path| path.is_dir())
            .cloned()
            .or_else(|| {
                config
                    .manifest_path
                    .as_ref()
                    .filter(|path| path.is_file())
                    .and_then(|path| path.parent().map(Path::to_path_buf))
            })
            .unwrap_or_else(|| workspace.clone());

        let destination_dir = config
            .output_dir
            .as_ref()
            .filter(|path| path.is_dir())
            .cloned()
            .unwrap_or_else(|| workspace.clone());

        let tovek_enabled = tovek_enabled_flag.or(config.tovek_enabled).unwrap_or(true);
        let tovek_auto_update = tovek_auto_update_flag
            .or(config.tovek_auto_update)
            .unwrap_or(true);

        let mut app = Self {
            workspace,
            config_path,
            config,
            source_dir,
            destination_dir,
            source_entries: Arc::from([]),
            destination_entries: Arc::from([]),
            source_index: 0,
            destination_index: 0,
            source_offset: 0,
            destination_offset: 0,
            wheel_remainder: [0; 2],
            last_pointer: None,
            destination_empty: None,
            listed_source: None,
            listed_destination: None,
            browsers: [DirectoryBrowser::new(true), DirectoryBrowser::new(false)],
            settings_worker: settings_reader(),
            settings_generation: 0,
            settings_pending: false,
            export_updates: None,
            export_cancel: None,
            tovek_update_rx: None,
            tovek_update_cancel: None,
            tovek_enabled,
            tovek_auto_update,
            last_log: None,
            preview_worker: preview_reader(),
            preview_pending: false,
            preview_generation: 0,
            preview_cancel: None,
            dirty: true,
            sidebar_index: 0,
            browser_panel: Panel::Source,
            drives: logical_drives(),
            drive_picker: None,
            last_output: None,
            reference_details: Vec::new(),
            shortcut_returns: Default::default(),
            manifest_info,
            stats,
            panel: Panel::Source,
            confirm_open: false,
            details_open: false,
            details_scroll: 0,
            status: "Press D for drives · Select a source, then S for output and C to export."
                .to_owned(),
            loading_since: None,
            should_quit: false,
            run_requested: false,
        };
        app.refresh_entries();
        if let Some(path) = app.config.manifest_path.clone() {
            app.load_preview(path);
        }
        Ok(app)
    }

    pub(crate) fn refresh_entries(&mut self) {
        self.request_entries(false);
    }

    pub(crate) fn request_entries(&mut self, force: bool) {
        if self.listed_source.as_ref() != Some(&self.source_dir) {
            self.source_entries = Arc::from([]);
            self.source_index = 0;
            self.source_offset = 0;
            self.listed_source = Some(self.source_dir.clone());
            if let Some(listing) = self.browsers[0].request(self.source_dir.clone(), force) {
                self.apply_listing(0, listing);
            }
        } else if force {
            self.browsers[0].request(self.source_dir.clone(), true);
        }
        if self.listed_destination.as_ref() != Some(&self.destination_dir) {
            self.destination_entries = Arc::from([]);
            self.destination_empty = None;
            self.destination_index = 0;
            self.destination_offset = 0;
            self.listed_destination = Some(self.destination_dir.clone());
            if let Some(listing) = self.browsers[1].request(self.destination_dir.clone(), force) {
                self.apply_listing(1, listing);
            }
        } else if force {
            self.destination_empty = None;
            self.browsers[1].request(self.destination_dir.clone(), true);
        }
        self.wheel_remainder = [0; 2];
        self.dirty = true;
    }

    pub(crate) fn apply_listing(&mut self, slot: usize, listing: DirectoryListing) {
        if slot == 0 {
            let selected = self.selected_source_entry().map(|entry| entry.path.clone());
            self.source_entries = listing.entries;
            self.source_index = selected
                .and_then(|path| {
                    self.source_entries
                        .iter()
                        .position(|entry| entry.path == path)
                })
                .unwrap_or(self.source_index)
                .min(self.source_entries.len().saturating_sub(1));
        } else {
            let selected = self
                .selected_destination_entry()
                .map(|entry| entry.path.clone());
            self.destination_entries = listing.entries;
            self.destination_empty = Some(listing.empty);
            self.destination_index = selected
                .and_then(|path| {
                    self.destination_entries
                        .iter()
                        .position(|entry| entry.path == path)
                })
                .unwrap_or(self.destination_index)
                .min(self.destination_entries.len().saturating_sub(1));
        }
        self.dirty = true;
    }

    pub(crate) fn poll_browser(&mut self) {
        for slot in 0..2 {
            if let Some(result) = self.browsers[slot].poll() {
                match result {
                    Ok(listing) => self.apply_listing(slot, listing),
                    Err(message) => {
                        if self.loading_since.is_none() {
                            let path = if slot == 0 {
                                &self.source_dir
                            } else {
                                &self.destination_dir
                            };
                            self.status = format!(
                                "Could not read {}: {message}. Press R to retry.",
                                path.display()
                            );
                        }
                        self.dirty = true;
                    }
                }
            }
        }
    }

    pub(crate) fn browser_label(&self, panel: Panel) -> &'static str {
        let slot = usize::from(panel == Panel::Destination);
        match (
            panel,
            self.browsers[slot].pending(),
            self.browsers[slot].error(),
        ) {
            (Panel::Destination, true, _) => "DESTINATION · Loading…",
            (Panel::Destination, false, Some(_)) => "DESTINATION · Error",
            (Panel::Destination, _, _) => "DESTINATION",
            (_, true, _) => "SOURCE · Loading…",
            (_, false, Some(_)) => "SOURCE · Error",
            _ => "SOURCE",
        }
    }

    #[cfg(test)]
    pub(crate) fn persist(&mut self) -> io::Result<()> {
        self.config.source_browser_dir = Some(self.source_dir.clone());
        let bytes = serde_json::to_vec_pretty(&self.config).map_err(io::Error::other)?;
        persist_config(&self.config_path, &bytes)
    }

    pub(crate) fn request_persist(&mut self) {
        self.config.source_browser_dir = Some(self.source_dir.clone());
        let bytes = match serde_json::to_vec_pretty(&self.config) {
            Ok(bytes) => bytes,
            Err(error) => {
                self.status = format!(
                    "Selection kept for this session; settings could not be prepared: {error}"
                );
                self.dirty = true;
                return;
            }
        };
        self.settings_generation = self.settings_generation.wrapping_add(1);
        self.settings_pending = self.settings_worker.request(SettingsRequest {
            path: self.config_path.clone(),
            bytes,
            generation: self.settings_generation,
        });
        if !self.settings_pending {
            self.status =
                "Selection kept for this session; settings writer stopped unexpectedly".to_owned();
            self.dirty = true;
        }
    }

    pub(crate) fn poll_settings(&mut self) {
        let update = match self.settings_worker.poll() {
            Ok(update) => update,
            Err(mpsc::TryRecvError::Empty) => return,
            Err(mpsc::TryRecvError::Disconnected) if !self.settings_pending => return,
            Err(mpsc::TryRecvError::Disconnected) => {
                self.settings_pending = false;
                self.status =
                    "Selection kept for this session; settings writer stopped unexpectedly"
                        .to_owned();
                self.dirty = true;
                return;
            }
        };
        if update.generation != self.settings_generation {
            return;
        }
        self.settings_pending = false;
        if let Err(message) = update.result {
            self.status =
                format!("Selection kept for this session; settings could not be saved: {message}");
            self.dirty = true;
        }
    }

    pub(crate) fn selected_source_entry(&self) -> Option<&Entry> {
        self.source_entries.get(self.source_index)
    }

    pub(crate) fn focused_entry(&self) -> Option<&Entry> {
        match self.panel {
            Panel::Destination => self.selected_destination_entry(),
            _ => self.selected_source_entry(),
        }
    }

    pub(crate) fn selected_destination_entry(&self) -> Option<&Entry> {
        self.destination_entries.get(self.destination_index)
    }

    pub(crate) fn clamp_viewports(&mut self, visible: usize) {
        self.source_offset = self
            .source_offset
            .min(self.source_entries.len().saturating_sub(visible));
        self.destination_offset = self
            .destination_offset
            .min(self.destination_entries.len().saturating_sub(visible));
    }

    pub(crate) fn load_preview(&mut self, path: PathBuf) {
        self.last_output = None;
        self.reference_details.clear();
        self.stats = None;
        self.manifest_info = vec!["Reading source in the background...".to_owned()];
        self.status = "Reading source; browsing remains available".to_owned();
        if let Some(cancel) = self.preview_cancel.take() {
            cancel.store(true, Ordering::Relaxed);
        }
        let cancel = Arc::new(AtomicBool::new(false));
        self.preview_cancel = Some(cancel.clone());
        self.preview_generation = self.preview_generation.wrapping_add(1);
        self.preview_pending = self.preview_worker.request(PreviewRequest {
            path,
            cancel,
            generation: self.preview_generation,
        });
        if !self.preview_pending {
            self.status = "Source reader stopped unexpectedly".to_owned();
        }
        self.dirty = true;
    }

    pub(crate) fn poll_preview(&mut self) {
        let update = match self.preview_worker.poll() {
            Ok(update) => update,
            Err(mpsc::TryRecvError::Empty) => return,
            Err(mpsc::TryRecvError::Disconnected) if !self.preview_pending => return,
            Err(mpsc::TryRecvError::Disconnected) => {
                self.preview_pending = false;
                self.status = "Source reader stopped unexpectedly".to_owned();
                self.dirty = true;
                return;
            }
        };
        if self.config.manifest_path.as_ref() != Some(&update.path)
            || update.generation != self.preview_generation
        {
            return;
        }
        self.preview_pending = false;
        match update.result {
            Ok((lines, stats)) => {
                self.manifest_info = lines;
                self.stats = stats;
                if self.status == "Reading source; browsing remains available" {
                    self.status = if self.config.output_dir.is_none() {
                        "Source ready. Press C to export beside the input file, or S to pick another folder."
                    } else {
                        "Source ready. D drives · S output folder · C export to dedicated folder."
                    }
                    .to_owned();
                }
            }
            Err(message) => {
                self.manifest_info = vec![format!("Invalid input: {message}")];
                self.stats = None;
                if self.status == "Reading source; browsing remains available" {
                    self.status = format!("Invalid input: {message}");
                }
            }
        }
        self.dirty = true;
    }

    pub(crate) fn open_confirmation(&mut self) {
        if self.loading_since.is_some() {
            return;
        }
        if self.config.manifest_path.is_none() {
            self.status = "Select .ahl, a Roblox file or manifest.json first.".to_owned();
        } else {
            // Old configs named the exact output. Upgrade a known nonempty
            // folder to parent mode instead of asking the converter to overwrite it.
            if !self.config.output_is_parent
                && self.config.output_dir.as_ref() == Some(&self.destination_dir)
                && self.destination_empty == Some(false)
            {
                self.config.output_is_parent = true;
                self.request_persist();
            }
            self.confirm_open = true;
        }
    }

    pub(crate) fn start_export(&mut self) {
        let Some(manifest) = self.config.manifest_path.clone() else {
            return;
        };
        let Some((destination, output_is_parent)) = self.output_selection() else {
            return;
        };
        if self.loading_since.is_some() {
            return;
        }
        self.loading_since = Some(Instant::now());
        self.status = "Preparing export · Esc cancels safely".to_owned();
        self.reference_details.clear();
        self.dirty = true;
        let reference_options = reference::Options {
            previous: self.config.reference_previous.as_ref().map(|path| {
                if path.is_absolute() {
                    path.clone()
                } else {
                    self.workspace.join(path)
                }
            }),
            watch: self.config.reference_watch.as_ref().map(|path| {
                if path.is_absolute() {
                    path.clone()
                } else {
                    self.workspace.join(path)
                }
            }),
        };
        let (receive, cancel) = spawn_export(ExportParams {
            manifest,
            destination,
            output_is_parent,
            workspace: self.workspace.clone(),
            reference_options,
            tovek_enabled: self.tovek_enabled,
            tovek_auto_update: self.tovek_auto_update,
        });
        self.export_updates = Some(receive);
        self.export_cancel = Some(cancel);
    }

    pub(crate) fn start_tovek_update(&mut self) {
        if self.loading_since.is_some() || self.tovek_update_rx.is_some() {
            return;
        }
        let app_dir = env::current_exe()
            .ok()
            .and_then(|p| p.parent().map(Path::to_path_buf))
            .unwrap_or_else(|| self.workspace.clone());
        self.status = "Checking GitHub for latest Tovek release (SHA-256 verified)...".to_owned();
        self.dirty = true;
        let (rx, cancel) = spawn_tovek_update(app_dir);
        self.tovek_update_rx = Some(rx);
        self.tovek_update_cancel = Some(cancel);
    }

    pub(crate) fn poll_tovek_update(&mut self) {
        let Some(rx) = &self.tovek_update_rx else {
            return;
        };
        match rx.try_recv() {
            Ok(Ok(outcome)) => {
                self.status = outcome.message;
                self.tovek_update_rx = None;
                self.tovek_update_cancel = None;
                self.dirty = true;
            }
            Ok(Err(err)) => {
                self.status = format!("Tovek update failed: {err}");
                self.tovek_update_rx = None;
                self.tovek_update_cancel = None;
                self.dirty = true;
            }
            Err(mpsc::TryRecvError::Empty) => {}
            Err(mpsc::TryRecvError::Disconnected) => {
                self.tovek_update_rx = None;
                self.tovek_update_cancel = None;
                self.dirty = true;
            }
        }
    }

    pub(crate) fn poll_export(&mut self) {
        let mut updates = Vec::new();
        let mut disconnected = false;
        if let Some(receiver) = &self.export_updates {
            loop {
                match receiver.try_recv() {
                    Ok(update) => updates.push(update),
                    Err(mpsc::TryRecvError::Empty) => break,
                    Err(mpsc::TryRecvError::Disconnected) => {
                        disconnected = true;
                        break;
                    }
                }
            }
        }
        for update in updates {
            self.dirty = true;
            match update {
                JobUpdate::Stage(stage) => {
                    if !self
                        .export_cancel
                        .as_ref()
                        .is_some_and(|cancel| cancel.is_cancelled())
                    {
                        self.status = stage;
                    }
                }
                JobUpdate::Log(path) => self.last_log = Some(path),
                JobUpdate::Destination(path) => self.last_output = Some(path),
                JobUpdate::Reference(details) => self.reference_details = details,
                JobUpdate::Finished(result) => {
                    self.status = match result {
                        Ok(message) => message,
                        Err(message)
                            if self
                                .export_cancel
                                .as_ref()
                                .is_some_and(|cancel| cancel.is_cancelled()) =>
                        {
                            message
                        }
                        Err(message) => format!("Export failed: {message}"),
                    };
                    self.loading_since = None;
                    self.export_updates = None;
                    self.export_cancel = None;
                    self.listed_destination = None;
                    self.refresh_entries();
                }
            }
        }
        if disconnected && self.export_updates.is_some() {
            self.export_updates = None;
            if let Some(cancel) = self.export_cancel.take() {
                cancel.cancel();
            }
            self.loading_since = None;
            self.status =
                "Export worker stopped unexpectedly. Check the output folder before retrying."
                    .to_owned();
            self.dirty = true;
        }
    }

    pub(crate) fn draw_with_terminal(
        &self,
        terminal: &Terminal,
        screen: &mut ScreenBuffer,
    ) -> io::Result<()> {
        let (width, height) = terminal.dimensions();
        screen.present_to(self.render_rows(width, height), width, height, |data| {
            terminal.write_frame(data)
        })?;
        Ok(())
    }

    pub(crate) fn render_rows(&self, width: usize, height: usize) -> Vec<String> {
        let width = width.max(1);
        let height = height.max(1);
        if width < 24 || height < 10 {
            let mut rows = vec![String::new(); height];
            rows[0] = fit("POTASSIUM → ROJO", width.saturating_sub(1));
            if height > 1 {
                rows[1] = fit(
                    "Resize terminal to at least 24 × 10",
                    width.saturating_sub(1),
                );
            }
            if height > 2 {
                rows[2] = fit(&self.status, width.saturating_sub(1));
            }
            return rows;
        }
        let layout = Layout::new(width, height);
        let width = layout.width;
        let height = layout.height;
        let sidebar_width = layout.sidebar_width;
        let manifest_width = layout.manifest_width;
        let detail_width = layout.detail_width;
        let browser_width = layout.browser_width;
        let body_top = layout.body_top;
        let footer_top = height.saturating_sub(3);
        let body_height = layout.body_height;
        let upper_height = layout.upper_height;
        let lower_height = layout.lower_height;
        let mut rows = vec![String::new(); height];
        let tovek_badge = if self.tovek_enabled {
            "TOVEK ON"
        } else {
            "TOVEK OFF"
        };
        rows[0] = format!(
            "  {}  {}{}",
            paint("POTASSIUM", "\x1b[1;96m"),
            paint("/ ROJO", "\x1b[1;97m"),
            paint(
                &format!(
                    "  v{} · WORKSPACE EXPORT · {tovek_badge}",
                    env!("CARGO_PKG_VERSION")
                ),
                "\x1b[90m"
            )
        );
        rows[1] = if let Some(path) = self.config.manifest_path.as_ref() {
            format!(
                "  Input: {}",
                path.file_name()
                    .unwrap_or(path.as_os_str())
                    .to_string_lossy()
            )
        } else {
            format!("  Workspace: {}", self.workspace.display())
        };
        rows[2] = if let Some(stats) = &self.stats {
            paint(
                &format!("  Selected export · {}", stats.compact()),
                "\x1b[96m",
            )
        } else {
            paint(
                "  EXPORT OVERVIEW · open an AHL / Roblox file or manifest to load counts",
                "\x1b[90m",
            )
        };

        let source = (!layout.single_browser).then(|| {
            pane_lines(
                self.browser_label(Panel::Source),
                &self.source_dir,
                &self.source_entries,
                (self.source_index, self.source_offset),
                upper_height,
                self.drive_picker.is_none() && self.panel == Panel::Source,
                browser_width,
            )
        });
        let destination = (!layout.single_browser).then(|| {
            pane_lines(
                self.browser_label(Panel::Destination),
                &self.destination_dir,
                &self.destination_entries,
                (self.destination_index, self.destination_offset),
                upper_height,
                self.drive_picker.is_none() && self.panel == Panel::Destination,
                browser_width,
            )
        });
        let compact_panel = layout.single_browser.then(|| match self.panel {
            Panel::Destination => pane_lines(
                self.browser_label(Panel::Destination),
                &self.destination_dir,
                &self.destination_entries,
                (self.destination_index, self.destination_offset),
                upper_height,
                self.drive_picker.is_none(),
                browser_width,
            ),
            Panel::Sidebar | Panel::Source => pane_lines(
                self.browser_label(Panel::Source),
                &self.source_dir,
                &self.source_entries,
                (self.source_index, self.source_offset),
                upper_height,
                self.drive_picker.is_none(),
                browser_width,
            ),
        });
        let nav = nav_panel(
            self.sidebar_index,
            self.drive_picker.is_none() && self.panel == Panel::Sidebar,
            upper_height,
            sidebar_width.max(17),
            self.config.manifest_path.is_some(),
            self.output_selection().is_some(),
            &self.drives,
        );
        let manifest_preview = (manifest_width > 0).then(|| {
            manifest_panel(
                self.config.manifest_path.as_deref(),
                &self.manifest_info,
                upper_height,
                manifest_width,
                "EXPORT OVERVIEW",
            )
        });
        let details = if manifest_width == 0 {
            manifest_panel(
                self.config.manifest_path.as_deref(),
                &self.manifest_info,
                upper_height,
                detail_width.max(1),
                "EXPORT OVERVIEW",
            )
        } else {
            detail_panel(
                self.config.manifest_path.as_deref(),
                self.focused_entry(),
                &self.manifest_info,
                upper_height,
                detail_width.max(1),
            )
        };
        let lower_columns = lower_panel_widths(width, layout.three_lower_panels);
        let job = job_panel(
            &self.status,
            self.loading_since,
            lower_height,
            lower_columns[0],
        );
        let metadata = (lower_columns[1] > 0).then(|| {
            if detail_width == 0 {
                compact_overview_panel(
                    self.stats.as_ref(),
                    &self.manifest_info,
                    lower_height,
                    lower_columns[1],
                )
            } else {
                metadata_panel(self.focused_entry(), lower_height, lower_columns[1])
            }
        });
        let target = (lower_columns[2] > 0).then(|| {
            target_panel(
                &self.destination_dir,
                self.config.output_dir.as_deref(),
                self.destination_empty,
                lower_height,
                lower_columns[2],
                self.last_output
                    .as_deref()
                    .or(self.planned_output().as_deref()),
                self.output_selection()
                    .is_some_and(|(_, parent_mode)| parent_mode),
            )
        });
        for offset in 0..body_height {
            if offset < upper_height {
                let mut parts = Vec::new();
                if sidebar_width > 0 {
                    parts.push(nav.get(offset).cloned().unwrap_or_default());
                }
                if let Some(compact_panel) = &compact_panel {
                    parts.push(compact_panel.get(offset).cloned().unwrap_or_default());
                } else {
                    parts.push(
                        source
                            .as_ref()
                            .and_then(|pane| pane.get(offset))
                            .cloned()
                            .unwrap_or_default(),
                    );
                    parts.push(
                        destination
                            .as_ref()
                            .and_then(|pane| pane.get(offset))
                            .cloned()
                            .unwrap_or_default(),
                    );
                    if let Some(manifest_preview) = &manifest_preview {
                        parts.push(manifest_preview.get(offset).cloned().unwrap_or_default());
                    }
                    if detail_width > 0 {
                        parts.push(details.get(offset).cloned().unwrap_or_default());
                    }
                }
                rows[body_top + offset] = parts.join("  ");
            } else if lower_height > 0 && offset == upper_height {
                rows[body_top + offset] = String::new();
            } else if lower_height > 0 {
                let line = offset - upper_height - 1;
                if layout.three_lower_panels {
                    let mut parts = vec![job.get(line).cloned().unwrap_or_default()];
                    parts.push(
                        metadata
                            .as_ref()
                            .and_then(|panel| panel.get(line))
                            .cloned()
                            .unwrap_or_default(),
                    );
                    parts.push(
                        target
                            .as_ref()
                            .and_then(|panel| panel.get(line))
                            .cloned()
                            .unwrap_or_default(),
                    );
                    rows[body_top + offset] = parts.join("  ");
                } else {
                    rows[body_top + offset] = job.get(line).cloned().unwrap_or_default();
                }
            }
        }
        rows[footer_top] = paint(&"─".repeat(width.saturating_sub(2)), "\x1b[90m");
        if let Some(started) = self.loading_since {
            let elapsed = started.elapsed();
            rows[footer_top + 1] = format!(
                "  {} {} · {}s",
                paint("●", "\x1b[1;96m"),
                fit(&self.status, width.saturating_sub(18)),
                elapsed.as_secs()
            );
        } else {
            rows[footer_top + 1] = format!(
                "  {} {}",
                paint("●", "\x1b[1;96m"),
                fit(&self.status, width.saturating_sub(5))
            );
        }
        rows[footer_top + 2] = if self.loading_since.is_some() {
            "  Esc cancel safely   I details   L full log   Hover / wheel browse".to_owned()
        } else if width < 142 {
            "  1 src drive  2 out drive  D drives  Tab pane  S output  C export  T tovek  I details"
                .to_owned()
        } else {
            "  1 src drive  2 out drive  D drives  Tab pane  Enter open  ← back  S output  C export  T tovek  U update  I details  L log  R refresh  Q quit"
                .to_owned()
        };

        if self.details_open {
            let box_width = width.saturating_sub(4).clamp(16, 86);
            let box_height = height.saturating_sub(4).max(3);
            let content = self.details_lines(box_width.saturating_sub(2));
            let visible = box_height.saturating_sub(3);
            let scroll = self
                .details_scroll
                .min(content.len().saturating_sub(visible));
            let shown = content
                .into_iter()
                .skip(scroll)
                .take(visible)
                .collect::<Vec<_>>();
            let mut modal = frame_panel(
                "INPUT / OUTPUT / DETAILS",
                &shown,
                box_height,
                box_width,
                self.drive_picker.is_none(),
            );
            modal[box_height - 2] = format!(
                "│{}│",
                fit(
                    "↑↓ / wheel scroll · I / Esc close",
                    box_width.saturating_sub(2)
                )
            );
            let left = width.saturating_sub(box_width) / 2;
            let top = height.saturating_sub(box_height) / 2;
            for (index, line) in modal
                .into_iter()
                .enumerate()
                .take(height.saturating_sub(top))
            {
                rows[top + index] = format!(
                    "{}{}{}",
                    " ".repeat(left),
                    paint(&line, "\x1b[48;5;236m"),
                    " ".repeat(width.saturating_sub(left + box_width))
                );
            }
        }

        if self.confirm_open {
            let box_width = width.saturating_sub(4).clamp(20, 76);
            let left = width.saturating_sub(box_width) / 2;
            let confirmation = self.confirmation_lines(box_width);
            let top = height.saturating_sub(confirmation.len()) / 2;
            for (offset, line) in confirmation
                .into_iter()
                .enumerate()
                .take(height.saturating_sub(top))
            {
                let line = fit(&line, box_width);
                let right = width.saturating_sub(left + box_width);
                rows[top + offset] = format!(
                    "{}{}{}",
                    " ".repeat(left),
                    paint(&line, "\x1b[48;5;236m"),
                    " ".repeat(right)
                );
            }
        }

        if let Some(selected) = self.drive_picker {
            let (left, top, box_width, box_height, start, visible) =
                self.drive_picker_layout(width, height);
            let content: Vec<_> = self
                .drives
                .iter()
                .enumerate()
                .skip(start)
                .take(visible)
                .map(|(index, path)| {
                    let row = format!(
                        "{} {}",
                        if index == selected { "›" } else { " " },
                        path.display()
                    );
                    if index == selected {
                        paint(&row, "\x1b[30;46m")
                    } else {
                        row
                    }
                })
                .collect();
            let mut modal = frame_panel(
                if self.browser_panel == Panel::Destination {
                    "DRIVES · OUTPUT"
                } else {
                    "DRIVES · SOURCE"
                },
                &content,
                box_height,
                box_width,
                true,
            );
            modal[box_height - 2] = format!(
                "│{}│",
                fit(
                    "↑↓ select · Enter open · Esc cancel",
                    box_width.saturating_sub(2)
                )
            );
            for (offset, line) in modal
                .into_iter()
                .enumerate()
                .take(height.saturating_sub(top))
            {
                rows[top + offset] = format!(
                    "{}{}{}",
                    " ".repeat(left),
                    line,
                    " ".repeat(width.saturating_sub(left + box_width))
                );
            }
        }

        rows
    }

    pub(crate) fn details_lines(&self, width: usize) -> Vec<String> {
        let mut content = vec![
            format!(
                "Input: {}",
                self.config
                    .manifest_path
                    .as_ref()
                    .map(|path| path.display().to_string())
                    .unwrap_or_else(|| "not selected".to_owned())
            ),
            format!(
                "Output: {}",
                self.config
                    .output_dir
                    .as_ref()
                    .map(|path| path.display().to_string())
                    .unwrap_or_else(|| "Auto · beside input file".to_owned())
            ),
            format!(
                "Tovek offline decompiler: {} (auto-update: {}; T toggle, U update)",
                if self.tovek_enabled { "ON" } else { "OFF" },
                if self.tovek_auto_update { "ON" } else { "OFF" }
            ),
            String::new(),
            format!("Status: {}", self.status),
        ];
        if let Some(path) = self.last_output.as_ref().or(self.planned_output().as_ref()) {
            content.insert(0, format!("Output folder: {}", path.display()));
        }
        if let Some(path) = &self.last_log {
            content.push(format!("Export log: {}", path.display()));
        }
        content.extend(self.reference_details.iter().cloned());
        for (index, browser) in self.browsers.iter().enumerate() {
            if let Some(error) = browser.error() {
                content.push(format!(
                    "{} folder: {error}",
                    if index == 0 { "Source" } else { "Destination" }
                ));
            }
        }
        content.push(String::new());
        content.extend(self.manifest_info.iter().cloned());
        content
            .into_iter()
            .flat_map(|line| wrap_text(&line, width))
            .collect()
    }

    pub(crate) fn confirmation_lines(&self, box_width: usize) -> Vec<String> {
        let manifest = self
            .config
            .manifest_path
            .as_ref()
            .map(|path| path.display().to_string())
            .unwrap_or_default();
        let output = self
            .planned_output()
            .as_ref()
            .map(|path| {
                let full = path.display().to_string();
                if display_width(&full) > box_width.saturating_sub(14) {
                    format!(
                        "…\\{}",
                        path.file_name()
                            .unwrap_or(path.as_os_str())
                            .to_string_lossy()
                    )
                } else {
                    full
                }
            })
            .unwrap_or_default();
        vec![
            "┌".to_owned() + &"─".repeat(box_width.saturating_sub(2)) + "┐",
            format!(
                "│{}│",
                fit(
                    "  Confirm Potassium → Rojo export",
                    box_width.saturating_sub(2)
                )
            ),
            format!(
                "│{}│",
                fit(
                    &format!("  Input:   {}", manifest),
                    box_width.saturating_sub(2)
                )
            ),
            format!(
                "│{}│",
                fit(
                    &format!("  Output:  {}", output),
                    box_width.saturating_sub(2)
                )
            ),
            format!(
                "│{}│",
                fit(
                    if self.config.output_dir.is_none() {
                        "  Auto-creates folder beside input; adds number on conflict. S picks another."
                    } else if self.config.output_is_parent {
                        "  Creates a dedicated subfolder; adds number on conflict. Preserves existing files."
                    } else {
                        "  Destination must be empty; existing files are preserved."
                    },
                    box_width.saturating_sub(2)
                )
            ),
            format!(
                "│{}│",
                fit(
                    "  [ CONFIRM ]   [ Cancel ]     Press Y/Enter or N/Esc",
                    box_width.saturating_sub(2)
                )
            ),
            "└".to_owned() + &"─".repeat(box_width.saturating_sub(2)) + "┘",
        ]
    }
}

pub(crate) fn main_loop() -> io::Result<()> {
    let _shutdown = rbxl_script_extractor::control::ShutdownGuard::install()?;
    let mut app = App::new()?;
    let mut terminal = Terminal::enter()?;
    let mut screen = ScreenBuffer::default();
    // Windows waits can round upward to the host timer tick. An 8 ms budget
    // avoids turning a nominal 16 ms wait into roughly 31 ms input latency.
    let frame_interval = Duration::from_millis(8);
    let mut last_frame = Instant::now() - frame_interval;
    let mut last_animation = Instant::now();
    while !app.should_quit {
        app.poll_export();
        app.poll_tovek_update();
        app.poll_preview();
        app.poll_browser();
        app.poll_settings();
        if app.loading_since.is_some() && last_animation.elapsed() >= Duration::from_millis(85) {
            app.dirty = true;
            last_animation = Instant::now();
        }
        let (width, height) = terminal.dimensions();
        if app.dirty && last_frame.elapsed() >= frame_interval {
            app.clamp_viewports(Layout::new(width, height).visible_entries);
            app.draw_with_terminal(&terminal, &mut screen)?;
            app.dirty = false;
            last_frame = Instant::now();
        }
        let timeout = if app.dirty {
            frame_interval
                .saturating_sub(last_frame.elapsed())
                .as_millis()
                .max(1) as u32
        } else if app.loading_since.is_some()
            || app.tovek_update_rx.is_some()
            || app.preview_pending
            || app.settings_pending
            || app.browsers.iter().any(DirectoryBrowser::pending)
        {
            16
        } else {
            u32::MAX
        };
        let events = terminal.read_events(timeout)?;
        // The terminal can resize while waiting. Interpret every mouse record
        // using the same current viewport that converted its coordinates.
        let (event_width, event_height) = if events.is_empty() {
            (width, height)
        } else {
            terminal.event_dimensions
        };
        for event in events {
            app.handle_key(event, event_width, event_height);
            if app.run_requested || app.should_quit {
                break;
            }
        }
        if app.run_requested {
            app.run_requested = false;
            app.start_export();
            // Present immediately after confirmation, before the worker can finish.
            app.draw_with_terminal(&terminal, &mut screen)?;
            app.dirty = false;
            last_frame = Instant::now();
        }
    }
    // Q may arrive immediately after S/Enter. Drain the last autosave while
    // preserving its atomic replacement; ordinary navigation never waits.
    if app.settings_pending {
        let deadline = Instant::now() + Duration::from_secs(2);
        app.status = "Saving settings before exit…".to_owned();
        app.dirty = true;
        while app.settings_pending && Instant::now() < deadline {
            app.poll_settings();
            if app.dirty {
                app.draw_with_terminal(&terminal, &mut screen)?;
                app.dirty = false;
            }
            let _ = terminal.read_events(10)?;
        }
        if app.settings_pending || app.status.contains("settings could not be saved") {
            let message = if app.settings_pending {
                "Settings save did not finish within 2 seconds; the latest selection may not have been saved.".to_owned()
            } else {
                app.status.clone()
            };
            drop(terminal);
            eprintln!("{message}");
        }
    }
    Ok(())
}
