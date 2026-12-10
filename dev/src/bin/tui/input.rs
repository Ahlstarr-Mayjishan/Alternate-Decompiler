//! Keyboard and mouse input handlers for the Potassium Rojo TUI.

use super::browser::logical_drives;
use super::console::Key;
use super::state::{App, Layout, Panel};
use super::view::{move_cursor, moved_index};
use super::workers::is_input;
use std::{os::windows::process::CommandExt, process::Command};

impl App {
    pub(crate) fn handle_drive_picker(&mut self, key: Key, width: usize, height: usize) {
        let current = self.drive_picker.unwrap_or(0);
        let selected =
            match key {
                Key::Escape => {
                    self.drive_picker = None;
                    self.last_pointer = None;
                    self.dirty = true;
                    return;
                }
                Key::Up => moved_index(current, self.drives.len(), -1),
                Key::Down => moved_index(current, self.drives.len(), 1),
                Key::Home => 0,
                Key::End => self.drives.len().saturating_sub(1),
                Key::Enter => {
                    if let Some(path) = self.drives.get(current).cloned() {
                        self.drive_picker = None;
                        self.navigate_drive(path);
                    }
                    return;
                }
                Key::MouseClick { x, y, .. } => {
                    let (left, top, box_width, _, start, visible) =
                        self.drive_picker_layout(width, height);
                    if (left + 1..left + box_width.saturating_sub(1)).contains(&x)
                        && let Some(row) = y.checked_sub(top + 1)
                        && row < visible
                        && let Some(path) = self.drives.get(start + row).cloned()
                    {
                        self.drive_picker = None;
                        self.navigate_drive(path);
                    }
                    return;
                }
                Key::Character(ch) if ch.is_ascii_alphabetic() => {
                    if let Some(index) = self.drives.iter().position(|path| {
                        path.to_string_lossy().starts_with(ch.to_ascii_uppercase())
                    }) {
                        self.drive_picker = Some(index);
                        self.dirty = true;
                    }
                    return;
                }
                // Hover and wheel never commit or move an underlying browser.
                _ => return,
            };
        self.drive_picker = Some(selected);
        self.dirty |= selected != current;
    }

    pub(crate) fn handle_key(&mut self, key: Key, width: usize, height: usize) {
        if self.drive_picker.is_some() {
            self.handle_drive_picker(key, width, height);
            return;
        }
        let before = (
            self.panel,
            self.source_index,
            self.destination_index,
            self.sidebar_index,
            self.source_offset,
            self.destination_offset,
        );
        if let Key::MouseMove { x, y } = key {
            if self.last_pointer == Some((x, y)) {
                return;
            }
            self.last_pointer = Some((x, y));
        }
        if self.confirm_open {
            match key {
                Key::Escape | Key::Character('n') | Key::Character('N') => {
                    self.confirm_open = false;
                    self.dirty = true;
                }
                Key::Enter | Key::Character('y') | Key::Character('Y') => {
                    self.confirm_open = false;
                    self.run_requested = true;
                    self.dirty = true;
                }
                Key::MouseClick { x, y, .. } => {
                    let box_width = width.saturating_sub(4).clamp(20, 76);
                    let left = width.saturating_sub(box_width) / 2;
                    let top = height.saturating_sub(7) / 2;
                    if y == top + 5 && (left + 3..left + 14).contains(&x) {
                        self.confirm_open = false;
                        self.run_requested = true;
                        self.dirty = true;
                    } else if y == top + 5
                        && (left + 17..left + 27).contains(&x)
                        && x < left + box_width - 1
                    {
                        self.confirm_open = false;
                        self.dirty = true;
                    }
                }
                _ => {}
            }
            return;
        }

        if self.details_open {
            let content_width = width.saturating_sub(6).clamp(14, 84);
            let visible = height.saturating_sub(7).max(1);
            let maximum = self
                .details_lines(content_width)
                .len()
                .saturating_sub(visible);
            match key {
                Key::Escape | Key::Character('i') | Key::Character('I') => {
                    self.details_open = false
                }
                Key::Up => self.details_scroll = self.details_scroll.saturating_sub(1),
                Key::Down => self.details_scroll = self.details_scroll.saturating_add(1),
                Key::PageUp => self.details_scroll = self.details_scroll.saturating_sub(visible),
                Key::PageDown => self.details_scroll = self.details_scroll.saturating_add(visible),
                Key::Home => self.details_scroll = 0,
                Key::End => self.details_scroll = maximum,
                Key::MouseWheel { delta, .. } => {
                    self.details_scroll =
                        (self.details_scroll as isize - (delta / 120) * 3).max(0) as usize;
                }
                _ => {}
            }
            self.details_scroll = self.details_scroll.min(maximum);
            self.dirty = true;
            return;
        }

        match key {
            Key::Character('i') | Key::Character('I') => {
                self.details_open = true;
                self.details_scroll = 0;
                self.dirty = true;
            }
            Key::Character('t') | Key::Character('T') => {
                self.tovek_enabled = !self.tovek_enabled;
                self.config.tovek_enabled = Some(self.tovek_enabled);
                self.status = if self.tovek_enabled {
                    "Offline Tovek decompiler enabled (press T to toggle, U to update).".to_owned()
                } else {
                    "Offline Tovek decompiler disabled for faster hierarchy-only conversion."
                        .to_owned()
                };
                self.request_persist();
                self.dirty = true;
            }
            Key::Character('u') | Key::Character('U') => {
                self.start_tovek_update();
            }
            Key::Character('v') | Key::Character('V') => {
                self.toggle_live();
            }
            Key::Escape => {
                if self.loading_since.is_some() {
                    if let Some(cancel) = &self.export_cancel {
                        cancel.cancel();
                    }
                    self.status = "Cancelling safely; removing unfinished output...".to_owned();
                    self.dirty = true;
                } else {
                    self.should_quit = true;
                }
            }
            Key::Character('q') | Key::Character('Q') => {
                if let Some(cancel) = &self.export_cancel {
                    cancel.cancel();
                }
                if let Some(cancel) = &self.tovek_update_cancel {
                    cancel.cancel();
                }
                self.should_quit = true;
            }
            Key::Character('l') | Key::Character('L') => {
                self.status = match &self.last_log {
                    Some(path) => match Command::new("notepad.exe")
                        .arg(path)
                        .creation_flags(0x08000000)
                        .spawn()
                    {
                        Ok(_) => format!("Full export log: {}", path.display()),
                        Err(error) => {
                            format!("Cannot open log: {error}. Read {}", path.display())
                        }
                    },
                    None => "No export log yet. Confirm an export to create one.".to_owned(),
                };
                self.dirty = true;
            }
            Key::Tab => self.next_panel(width, height),
            Key::Right | Key::Enter => {
                self.activate();
                self.dirty = true;
            }
            Key::Left | Key::Backspace => {
                self.go_parent();
                self.dirty = true;
            }
            Key::Up => self.move_selection(-1, Layout::new(width, height).visible_entries),
            Key::Down => self.move_selection(1, Layout::new(width, height).visible_entries),
            Key::Home => {
                self.move_selection(-isize::MAX / 2, Layout::new(width, height).visible_entries)
            }
            Key::End => {
                self.move_selection(isize::MAX / 2, Layout::new(width, height).visible_entries)
            }
            Key::PageUp => self.move_selection(
                -(Layout::new(width, height).visible_entries as isize),
                Layout::new(width, height).visible_entries,
            ),
            Key::PageDown => self.move_selection(
                Layout::new(width, height).visible_entries as isize,
                Layout::new(width, height).visible_entries,
            ),
            Key::Character('s') | Key::Character('S') if self.panel == Panel::Destination => {
                self.config.output_dir = Some(self.destination_dir.clone());
                self.config.output_is_parent = true;
                self.last_output = None;
                self.reference_details.clear();
                self.status = format!(
                    "Will create dedicated output folder at: {}",
                    self.planned_output().unwrap().display()
                );
                self.request_persist();
                self.dirty = true;
            }
            Key::Character('c') | Key::Character('C') => {
                self.open_confirmation();
                self.dirty = true;
            }
            Key::Character('r') | Key::Character('R') => {
                self.drives = logical_drives();
                self.sidebar_index = self.sidebar_index.min(2 + self.drives.len());
                self.request_entries(true);
                if let Some(path) = self.config.manifest_path.clone() {
                    self.load_preview(path);
                }
            }
            Key::Character('d') | Key::Character('D') => self.open_drive_picker(self.panel),
            Key::Character('1') => self.open_drive_picker(Panel::Source),
            Key::Character('2') => self.open_drive_picker(Panel::Destination),
            Key::MouseMove { x, y } => {
                self.hover(x, y, width, height);
            }
            Key::MouseWheel { x, y, delta } => self.mouse_wheel(x, y, delta, width, height),
            Key::MouseClick { x, y, double } => {
                if let Some(panel) = Layout::new(width, height).drive_button_at(x, y, self.panel) {
                    self.open_drive_picker(panel);
                    return;
                }
                let hit_item = self.hover(x, y, width, height);
                let input_file = self.panel == Panel::Source
                    && self
                        .selected_source_entry()
                        .is_some_and(|entry| !entry.is_dir);
                if hit_item && (self.panel == Panel::Sidebar || double || input_file) {
                    self.activate();
                    self.dirty = true;
                }
            }
            Key::Character(_) => {}
            Key::Resize => {
                self.last_pointer = None;
                self.clamp_viewports(Layout::new(width, height).visible_entries);
                self.dirty = true;
            }
            Key::FocusLost => {
                self.last_pointer = None;
                self.wheel_remainder = [0; 2];
            }
            Key::Other => {}
        }
        self.dirty |= before
            != (
                self.panel,
                self.source_index,
                self.destination_index,
                self.sidebar_index,
                self.source_offset,
                self.destination_offset,
            );
    }

    pub(crate) fn hover(&mut self, x: usize, y: usize, width: usize, height: usize) -> bool {
        let layout = Layout::new(width, height);
        let Some(panel) = layout.panel_at(x, y, self.panel) else {
            return false;
        };
        if panel == Panel::Sidebar && self.panel != Panel::Sidebar {
            self.browser_panel = self.panel;
        }
        self.panel = panel;
        if panel != Panel::Sidebar {
            self.browser_panel = panel;
        }
        let index = match panel {
            Panel::Sidebar => layout.sidebar_index(y, self.drives.len(), self.sidebar_index),
            Panel::Source => layout.entry_index(y, self.source_offset, self.source_entries.len()),
            Panel::Destination => {
                layout.entry_index(y, self.destination_offset, self.destination_entries.len())
            }
        };
        let Some(index) = index else {
            return false;
        };
        match panel {
            Panel::Sidebar => self.sidebar_index = index,
            Panel::Source => self.source_index = index,
            Panel::Destination => self.destination_index = index,
        }
        true
    }

    pub(crate) fn mouse_wheel(
        &mut self,
        x: usize,
        y: usize,
        delta: isize,
        width: usize,
        height: usize,
    ) {
        let layout = Layout::new(width, height);
        let Some(panel) = layout.panel_at(x, y, self.panel) else {
            return;
        };
        if panel == Panel::Sidebar {
            return;
        }
        // Some hosts emit MOUSE_MOVED with unchanged coordinates after a wheel event.
        // It must not reselect an item and pull the viewport back toward the cursor.
        self.last_pointer = Some((x, y));
        let slot = usize::from(panel == Panel::Destination);
        self.wheel_remainder[slot] += delta;
        let notches = self.wheel_remainder[slot] / 120;
        self.wheel_remainder[slot] %= 120;
        let (offset, len) = if panel == Panel::Source {
            (&mut self.source_offset, self.source_entries.len())
        } else {
            (&mut self.destination_offset, self.destination_entries.len())
        };
        let maximum = len.saturating_sub(layout.visible_entries);
        *offset = (*offset as isize - notches * 3).clamp(0, maximum as isize) as usize;
    }

    pub(crate) fn next_panel(&mut self, width: usize, height: usize) {
        if self.panel != Panel::Sidebar {
            self.browser_panel = self.panel;
        }
        if Layout::new(width, height).sidebar_width == 0 {
            self.panel = match self.panel {
                Panel::Source => Panel::Destination,
                Panel::Destination | Panel::Sidebar => Panel::Source,
            };
            self.browser_panel = self.panel;
            return;
        }
        self.panel = match self.panel {
            Panel::Sidebar => Panel::Source,
            Panel::Source => Panel::Destination,
            Panel::Destination => Panel::Sidebar,
        };
        if self.panel != Panel::Sidebar {
            self.browser_panel = self.panel;
        }
    }

    pub(crate) fn move_selection(&mut self, delta: isize, visible: usize) {
        match self.panel {
            Panel::Sidebar => {
                self.sidebar_index = moved_index(self.sidebar_index, 3 + self.drives.len(), delta);
            }
            Panel::Source => move_cursor(
                &mut self.source_index,
                &mut self.source_offset,
                self.source_entries.len(),
                visible,
                delta,
            ),
            Panel::Destination => move_cursor(
                &mut self.destination_index,
                &mut self.destination_offset,
                self.destination_entries.len(),
                visible,
                delta,
            ),
        }
    }

    pub(crate) fn go_parent(&mut self) {
        if self.panel != Panel::Sidebar {
            let slot = usize::from(self.panel == Panel::Destination);
            let directory = if slot == 1 {
                &mut self.destination_dir
            } else {
                &mut self.source_dir
            };
            if self.shortcut_returns[slot]
                .last()
                .is_some_and(|(target, _)| target == directory)
            {
                *directory = self.shortcut_returns[slot].pop().unwrap().1;
                self.refresh_entries();
                return;
            }
        }
        match self.panel {
            Panel::Sidebar => return,
            Panel::Source => {
                if let Some(parent) = self.source_dir.parent() {
                    self.source_dir = parent.to_path_buf();
                    self.source_index = 0;
                } else {
                    self.handle_key(Key::Character('d'), 160, 40);
                }
            }
            Panel::Destination => {
                if let Some(parent) = self.destination_dir.parent() {
                    self.destination_dir = parent.to_path_buf();
                    self.destination_index = 0;
                } else {
                    self.handle_key(Key::Character('d'), 160, 40);
                }
            }
        }
        self.refresh_entries();
    }

    pub(crate) fn activate(&mut self) {
        match self.panel {
            Panel::Sidebar => {
                if self.sidebar_index >= 3 {
                    if let Some(path) = self.drives.get(self.sidebar_index - 3).cloned() {
                        self.navigate_drive(path);
                    }
                    return;
                }
                match self.sidebar_index {
                    0 => self.source_dir = self.workspace.clone(),
                    1 => {
                        if let Some(path) = self.config.manifest_path.as_ref()
                            && let Some(parent) = path.parent()
                        {
                            self.source_dir = parent.to_path_buf();
                        }
                    }
                    _ => {
                        if let Some((path, _)) = self.output_selection() {
                            self.destination_dir = path;
                        }
                    }
                }
                self.source_index = 0;
                self.destination_index = 0;
                self.refresh_entries();
            }
            Panel::Source => {
                let Some(entry) = self.selected_source_entry().cloned() else {
                    return;
                };
                if entry.label == ".." {
                    self.go_parent();
                } else if entry.is_dir {
                    self.enter_directory(entry);
                } else if is_input(&entry.path) {
                    self.config.manifest_path = Some(entry.path.clone());
                    self.load_preview(entry.path);
                    self.request_persist();
                } else {
                    self.status = if entry
                        .path
                        .extension()
                        .is_some_and(|ext| ext.eq_ignore_ascii_case("lnk"))
                    {
                        "Shortcut does not point to an accessible folder or contains arguments. Skipped."
                    } else {
                        "Displayed for browsing only; select .ahl, a Roblox file, or manifest.json to convert."
                    }
                    .to_owned();
                }
            }
            Panel::Destination => {
                let Some(entry) = self.selected_destination_entry().cloned() else {
                    return;
                };
                if entry.label == ".." {
                    self.go_parent();
                } else if entry.is_dir {
                    self.enter_directory(entry);
                }
            }
        }
    }
}
