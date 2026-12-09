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
#[path = "tui/reference.rs"]
mod reference;

#[cfg(windows)]
mod app {
    use super::browser::{
        BackgroundReader, DirectoryBrowser, DirectoryListing, Entry, available_output,
        logical_drives, output_folder_name, persist_config,
    };
    use super::renderer::{ScreenBuffer, fit};
    #[cfg(test)]
    use super::renderer::{display_width, strip_ansi};
    use serde::{Deserialize, Serialize};
    use std::{
        env,
        ffi::c_void,
        fs,
        io::{self, Write},
        os::windows::process::CommandExt,
        path::{Path, PathBuf},
        process::Command,
        sync::mpsc::{self, Receiver},
    };

    const STD_INPUT_HANDLE: i32 = -10;
    const STD_OUTPUT_HANDLE: i32 = -11;
    const ENABLE_WINDOW_INPUT: u32 = 0x0008;
    const ENABLE_LINE_INPUT: u32 = 0x0002;
    const ENABLE_ECHO_INPUT: u32 = 0x0004;
    const ENABLE_MOUSE_INPUT: u32 = 0x0010;
    const ENABLE_QUICK_EDIT_MODE: u32 = 0x0040;
    const ENABLE_EXTENDED_FLAGS: u32 = 0x0080;
    const ENABLE_VIRTUAL_TERMINAL_PROCESSING: u32 = 0x0004;
    const KEY_EVENT: u16 = 0x0001;
    const MOUSE_EVENT: u16 = 0x0002;
    const WINDOW_BUFFER_SIZE_EVENT: u16 = 0x0004;
    const FOCUS_EVENT: u16 = 0x0010;
    const MOUSE_MOVED: u32 = 0x0001;
    const DOUBLE_CLICK: u32 = 0x0002;
    const MOUSE_WHEELED: u32 = 0x0004;
    const LEFT_BUTTON_PRESSED: u32 = 0x0001;
    const VK_UP: u16 = 0x26;
    const VK_DOWN: u16 = 0x28;
    const VK_LEFT: u16 = 0x25;
    const VK_RIGHT: u16 = 0x27;
    const VK_RETURN: u16 = 0x0d;
    const VK_BACK: u16 = 0x08;
    const VK_TAB: u16 = 0x09;
    const VK_ESCAPE: u16 = 0x1b;
    const VK_HOME: u16 = 0x24;
    const VK_END: u16 = 0x23;
    const VK_PRIOR: u16 = 0x21;
    const VK_NEXT: u16 = 0x22;

    #[repr(C)]
    #[derive(Default, Clone, Copy)]
    struct Coord {
        x: i16,
        y: i16,
    }

    #[repr(C)]
    #[derive(Default, Clone, Copy)]
    struct SmallRect {
        left: i16,
        top: i16,
        right: i16,
        bottom: i16,
    }

    #[repr(C)]
    #[derive(Default, Clone, Copy)]
    struct ConsoleScreenBufferInfo {
        size: Coord,
        cursor_position: Coord,
        attributes: u16,
        window: SmallRect,
        maximum_window_size: Coord,
    }

    #[repr(C)]
    #[derive(Clone, Copy, Default)]
    struct KeyEventRecord {
        key_down: i32,
        repeat_count: u16,
        virtual_key_code: u16,
        virtual_scan_code: u16,
        unicode_char: u16,
        control_key_state: u32,
    }

    #[repr(C)]
    #[derive(Clone, Copy, Default)]
    struct MouseEventRecord {
        position: Coord,
        button_state: u32,
        control_key_state: u32,
        event_flags: u32,
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    union InputEvent {
        key: KeyEventRecord,
        mouse: MouseEventRecord,
        padding: [u32; 4],
    }

    impl Default for InputEvent {
        fn default() -> Self {
            Self { padding: [0; 4] }
        }
    }

    #[repr(C)]
    #[derive(Clone, Copy, Default)]
    struct InputRecord {
        event_type: u16,
        event: InputEvent,
    }

    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn GetStdHandle(which: i32) -> *mut c_void;
        fn GetConsoleMode(handle: *mut c_void, mode: *mut u32) -> i32;
        fn SetConsoleMode(handle: *mut c_void, mode: u32) -> i32;
        fn GetConsoleScreenBufferInfo(
            handle: *mut c_void,
            info: *mut ConsoleScreenBufferInfo,
        ) -> i32;
        fn GetNumberOfConsoleInputEvents(input: *mut c_void, count: *mut u32) -> i32;
        fn WaitForSingleObject(handle: *mut c_void, milliseconds: u32) -> u32;
        fn WriteConsoleW(
            output: *mut c_void,
            text: *const u16,
            length: u32,
            written: *mut u32,
            reserved: *mut c_void,
        ) -> i32;
        fn ReadConsoleInputW(
            input: *mut c_void,
            buffer: *mut InputRecord,
            length: u32,
            number_read: *mut u32,
        ) -> i32;
    }

    #[derive(Debug, Clone, Copy, PartialEq, Eq)]
    enum Key {
        Up,
        Down,
        Home,
        End,
        PageUp,
        PageDown,
        Left,
        Right,
        Enter,
        Backspace,
        Tab,
        Escape,
        Character(char),
        MouseMove { x: usize, y: usize },
        MouseWheel { x: usize, y: usize, delta: isize },
        MouseClick { x: usize, y: usize, double: bool },
        Resize,
        FocusLost,
        Other,
    }

    struct Terminal {
        input: *mut c_void,
        output: *mut c_void,
        old_input_mode: u32,
        old_output_mode: u32,
        held_key: Option<u16>,
        event_dimensions: (usize, usize),
    }

    impl Terminal {
        fn enter() -> io::Result<Self> {
            let input = unsafe { GetStdHandle(STD_INPUT_HANDLE) };
            let output = unsafe { GetStdHandle(STD_OUTPUT_HANDLE) };
            let mut old_input_mode = 0;
            let mut old_output_mode = 0;
            if unsafe { GetConsoleMode(input, &mut old_input_mode) } == 0
                || unsafe { GetConsoleMode(output, &mut old_output_mode) } == 0
            {
                return Err(io::Error::last_os_error());
            }
            let input_mode = (old_input_mode
                & !(ENABLE_LINE_INPUT | ENABLE_ECHO_INPUT | ENABLE_QUICK_EDIT_MODE))
                | ENABLE_MOUSE_INPUT
                | ENABLE_WINDOW_INPUT
                | ENABLE_EXTENDED_FLAGS;
            let output_mode = old_output_mode | ENABLE_VIRTUAL_TERMINAL_PROCESSING;
            if unsafe { SetConsoleMode(input, input_mode) } == 0 {
                return Err(io::Error::last_os_error());
            }
            if unsafe { SetConsoleMode(output, output_mode) } == 0 {
                let error = io::Error::last_os_error();
                unsafe { SetConsoleMode(input, old_input_mode) };
                return Err(error);
            }
            print!("\x1b[?1049h\x1b[?25l\x1b[2J\x1b[H");
            io::stdout().flush()?;
            Ok(Self {
                input,
                output,
                old_input_mode,
                old_output_mode,
                held_key: None,
                event_dimensions: (120, 34),
            })
        }

        fn write_frame(&self, text: &str) -> io::Result<()> {
            let text: Vec<u16> = text.encode_utf16().collect();
            let mut offset = 0;
            while offset < text.len() {
                let mut written = 0;
                if unsafe {
                    WriteConsoleW(
                        self.output,
                        text[offset..].as_ptr(),
                        (text.len() - offset) as u32,
                        &mut written,
                        std::ptr::null_mut(),
                    )
                } == 0
                {
                    return Err(io::Error::last_os_error());
                }
                if written == 0 {
                    return Err(io::Error::new(
                        io::ErrorKind::WriteZero,
                        "console frame was not written",
                    ));
                }
                offset += written as usize;
            }
            Ok(())
        }

        fn read_events(&mut self, timeout: u32) -> io::Result<Vec<Key>> {
            match unsafe { WaitForSingleObject(self.input, timeout) } {
                258 => return Ok(Vec::new()),
                0 => {}
                _ => return Err(io::Error::last_os_error()),
            }
            let mut count = 0;
            if unsafe { GetNumberOfConsoleInputEvents(self.input, &mut count) } == 0 {
                return Err(io::Error::last_os_error());
            }
            if count == 0 {
                return Ok(Vec::new());
            }
            let mut records = vec![InputRecord::default(); (count as usize).min(256)];
            let mut read = 0;
            if unsafe {
                ReadConsoleInputW(
                    self.input,
                    records.as_mut_ptr(),
                    records.len() as u32,
                    &mut read,
                )
            } == 0
            {
                return Err(io::Error::last_os_error());
            }
            let mut viewport = ConsoleScreenBufferInfo::default();
            let window = (unsafe { GetConsoleScreenBufferInfo(self.output, &mut viewport) } != 0)
                .then_some(viewport.window);
            if let Some(window) = window {
                self.event_dimensions = (
                    (window.right - window.left + 1).max(1) as usize,
                    (window.bottom - window.top + 1).max(1) as usize,
                );
            }
            let mut keys = Vec::new();
            for record in records.into_iter().take(read as usize) {
                match record.event_type {
                    KEY_EVENT => {
                        let event = unsafe { record.event.key };
                        let code = event.virtual_key_code;
                        if event.key_down == 0 {
                            if self.held_key == Some(code) {
                                self.held_key = None;
                            }
                            continue;
                        }
                        if !accept_key_repeat(self.held_key, code) {
                            continue;
                        }
                        self.held_key = Some(code);
                        let key = match code {
                            VK_UP => Key::Up,
                            VK_DOWN => Key::Down,
                            VK_HOME => Key::Home,
                            VK_END => Key::End,
                            VK_PRIOR => Key::PageUp,
                            VK_NEXT => Key::PageDown,
                            VK_LEFT => Key::Left,
                            VK_RIGHT => Key::Right,
                            VK_RETURN => Key::Enter,
                            VK_BACK => Key::Backspace,
                            VK_TAB => Key::Tab,
                            VK_ESCAPE => Key::Escape,
                            _ if event.unicode_char > 0 && event.unicode_char <= 0x7f => {
                                Key::Character(event.unicode_char as u8 as char)
                            }
                            _ => Key::Other,
                        };
                        let repeat = if matches!(key, Key::Up | Key::Down) {
                            event.repeat_count.clamp(1, 128)
                        } else {
                            1
                        };
                        keys.extend(std::iter::repeat_n(key, repeat as usize));
                    }
                    MOUSE_EVENT => {
                        let event = unsafe { record.event.mouse };
                        let Some((x, y)) =
                            window.and_then(|window| viewport_position(event.position, window))
                        else {
                            continue;
                        };
                        let key = if event.event_flags & MOUSE_WHEELED != 0 {
                            // Keep high-resolution wheel deltas; accumulate per pane in App.
                            Key::MouseWheel {
                                x,
                                y,
                                delta: ((event.button_state >> 16) as u16 as i16) as isize,
                            }
                        } else if event.event_flags & MOUSE_MOVED != 0 {
                            Key::MouseMove { x, y }
                        } else if event.button_state & LEFT_BUTTON_PRESSED != 0 {
                            Key::MouseClick {
                                x,
                                y,
                                double: event.event_flags & DOUBLE_CLICK != 0,
                            }
                        } else {
                            continue;
                        };
                        push_coalesced(&mut keys, key);
                    }
                    WINDOW_BUFFER_SIZE_EVENT => push_coalesced(&mut keys, Key::Resize),
                    FOCUS_EVENT if unsafe { record.event.padding[0] } == 0 => {
                        self.held_key = None;
                        push_coalesced(&mut keys, Key::FocusLost);
                    }
                    _ => {}
                }
            }
            Ok(keys)
        }

        fn dimensions(&self) -> (usize, usize) {
            let mut info = ConsoleScreenBufferInfo::default();
            if unsafe { GetConsoleScreenBufferInfo(self.output, &mut info) } != 0 {
                let width = (info.window.right - info.window.left + 1).max(1) as usize;
                let height = (info.window.bottom - info.window.top + 1).max(1) as usize;
                return (width, height);
            }
            (120, 34)
        }
    }

    impl Drop for Terminal {
        fn drop(&mut self) {
            print!("\x1b[?2026l\x1b[?7h\x1b[0m\x1b[?25h\x1b[?1049l");
            let _ = io::stdout().flush();
            unsafe {
                SetConsoleMode(self.input, self.old_input_mode);
                SetConsoleMode(self.output, self.old_output_mode);
            }
        }
    }

    #[derive(Debug, Default, Serialize, Deserialize)]
    #[serde(rename_all = "camelCase")]
    struct SavedConfig {
        manifest_path: Option<PathBuf>,
        output_dir: Option<PathBuf>,
        #[serde(default)]
        output_is_parent: bool,
        source_browser_dir: Option<PathBuf>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        reference_previous: Option<PathBuf>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        reference_watch: Option<PathBuf>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        tovek_path: Option<PathBuf>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        tovek_args: Option<Vec<String>>,
    }

    #[derive(Debug, Clone, Copy, PartialEq, Eq)]
    enum Panel {
        Sidebar,
        Source,
        Destination,
    }

    #[derive(Clone, Copy)]
    struct Layout {
        width: usize,
        height: usize,
        body_top: usize,
        body_height: usize,
        upper_height: usize,
        lower_height: usize,
        single_browser: bool,
        three_lower_panels: bool,
        sidebar_width: usize,
        manifest_width: usize,
        detail_width: usize,
        browser_width: usize,
        source_x: usize,
        destination_x: usize,
        list_top: usize,
        visible_entries: usize,
    }

    impl Layout {
        fn new(width: usize, height: usize) -> Self {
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

        fn panel_at(self, x: usize, y: usize, focused: Panel) -> Option<Panel> {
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

        fn entry_index(self, y: usize, start: usize, len: usize) -> Option<usize> {
            let row = y.checked_sub(self.list_top)?;
            if row >= self.visible_entries {
                return None;
            }
            let index = start + row;
            (index < len).then_some(index)
        }

        fn drive_button_at(self, x: usize, y: usize, focused: Panel) -> Option<Panel> {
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

        fn sidebar_index(self, y: usize, drive_count: usize, selected: usize) -> Option<usize> {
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

    #[derive(Default, Debug, Clone, PartialEq, Eq)]
    struct ExportStats {
        scripts: usize,
        local_scripts: usize,
        module_scripts: usize,
        remote_events: usize,
        remote_functions: usize,
        unreliable_events: usize,
    }

    impl ExportStats {
        fn from_manifest(value: &serde_json::Value) -> Option<Self> {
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
        fn all_scripts(&self) -> usize {
            self.scripts + self.local_scripts + self.module_scripts
        }
        fn all_remotes(&self) -> usize {
            self.remote_events + self.remote_functions + self.unreliable_events
        }
        fn compact(&self) -> String {
            format!(
                "Remote {} · Script {} · Local {} · Module {} · All scripts {}",
                self.all_remotes(),
                self.scripts,
                self.local_scripts,
                self.module_scripts,
                self.all_scripts()
            )
        }
        fn lines(&self) -> Vec<String> {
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

    enum JobUpdate {
        Stage(&'static str),
        Log(PathBuf),
        Destination(PathBuf),
        Reference(Vec<String>),
        Finished(Result<String, String>),
    }

    struct PreviewUpdate {
        path: PathBuf,
        generation: u64,
        result: Result<(Vec<String>, Option<ExportStats>), String>,
    }
    struct PreviewRequest {
        path: PathBuf,
        cancel: std::sync::Arc<std::sync::atomic::AtomicBool>,
        generation: u64,
    }
    struct SettingsRequest {
        path: PathBuf,
        bytes: Vec<u8>,
        generation: u64,
    }
    struct SettingsUpdate {
        generation: u64,
        result: Result<(), String>,
    }
    struct App {
        workspace: PathBuf,
        config_path: PathBuf,
        config: SavedConfig,
        source_dir: PathBuf,
        destination_dir: PathBuf,
        source_entries: std::sync::Arc<[Entry]>,
        destination_entries: std::sync::Arc<[Entry]>,
        source_index: usize,
        destination_index: usize,
        source_offset: usize,
        destination_offset: usize,
        wheel_remainder: [isize; 2],
        last_pointer: Option<(usize, usize)>,
        destination_empty: Option<bool>,
        listed_source: Option<PathBuf>,
        listed_destination: Option<PathBuf>,
        browsers: [DirectoryBrowser; 2],
        settings_worker: BackgroundReader<SettingsRequest, SettingsUpdate>,
        settings_generation: u64,
        settings_pending: bool,
        export_updates: Option<Receiver<JobUpdate>>,
        export_cancel: Option<rbxl_script_extractor::control::CancelToken>,
        last_log: Option<PathBuf>,
        preview_worker: BackgroundReader<PreviewRequest, PreviewUpdate>,
        preview_pending: bool,
        preview_generation: u64,
        preview_cancel: Option<std::sync::Arc<std::sync::atomic::AtomicBool>>,
        dirty: bool,
        sidebar_index: usize,
        browser_panel: Panel,
        drives: Vec<PathBuf>,
        drive_picker: Option<usize>,
        last_output: Option<PathBuf>,
        reference_details: Vec<String>,
        shortcut_returns: [Vec<(PathBuf, PathBuf)>; 2],
        manifest_info: Vec<String>,
        stats: Option<ExportStats>,
        panel: Panel,
        confirm_open: bool,
        details_open: bool,
        details_scroll: usize,
        status: String,
        loading_since: Option<std::time::Instant>,
        should_quit: bool,
        run_requested: bool,
    }

    impl Drop for App {
        fn drop(&mut self) {
            if let Some(cancel) = &self.export_cancel {
                cancel.cancel();
            }
            if let Some(cancel) = &self.preview_cancel {
                cancel.store(true, std::sync::atomic::Ordering::Release);
            }
            rbxl_script_extractor::control::wait_for_workers(std::time::Duration::from_secs(2));
        }
    }

    impl App {
        fn output_selection(&self) -> Option<(PathBuf, bool)> {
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

        fn planned_output(&self) -> Option<PathBuf> {
            self.output_selection().map(|(parent, parent_mode)| {
                if parent_mode {
                    parent.join(output_folder_name(self.config.manifest_path.as_deref()))
                } else {
                    parent
                }
            })
        }

        fn navigate_drive(&mut self, path: PathBuf) {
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

        fn open_drive_picker(&mut self, panel: Panel) {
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

        fn enter_directory(&mut self, entry: Entry) {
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

        fn drive_picker_layout(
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

        fn handle_drive_picker(&mut self, key: Key, width: usize, height: usize) {
            let current = self.drive_picker.unwrap_or(0);
            let selected = match key {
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

        fn new() -> io::Result<Self> {
            let local_app_data =
                env::var_os("LOCALAPPDATA")
                    .map(PathBuf::from)
                    .ok_or_else(|| {
                        io::Error::new(io::ErrorKind::NotFound, "LOCALAPPDATA is not set")
                    })?;
            let args: Vec<_> = env::args_os().skip(1).collect();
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
                    "Usage: potassium-rojo-tui [--workspace <folder> | --input <file> | <file>]",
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

            let mut app = Self {
                workspace,
                config_path,
                config,
                source_dir,
                destination_dir,
                source_entries: std::sync::Arc::from([]),
                destination_entries: std::sync::Arc::from([]),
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
                status: "D chọn ổ đĩa · Chọn nguồn, rồi S chọn nơi chứa kết quả và C xuất."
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

        fn refresh_entries(&mut self) {
            self.request_entries(false);
        }

        fn request_entries(&mut self, force: bool) {
            if self.listed_source.as_ref() != Some(&self.source_dir) {
                self.source_entries = std::sync::Arc::from([]);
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
                self.destination_entries = std::sync::Arc::from([]);
                self.destination_empty = None;
                self.destination_index = 0;
                self.destination_offset = 0;
                self.listed_destination = Some(self.destination_dir.clone());
                if let Some(listing) = self.browsers[1].request(self.destination_dir.clone(), force)
                {
                    self.apply_listing(1, listing);
                }
            } else if force {
                self.destination_empty = None;
                self.browsers[1].request(self.destination_dir.clone(), true);
            }
            self.wheel_remainder = [0; 2];
            self.dirty = true;
        }

        fn apply_listing(&mut self, slot: usize, listing: DirectoryListing) {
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

        fn poll_browser(&mut self) {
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

        fn browser_label(&self, panel: Panel) -> &'static str {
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
        fn persist(&mut self) -> io::Result<()> {
            self.config.source_browser_dir = Some(self.source_dir.clone());
            let bytes = serde_json::to_vec_pretty(&self.config).map_err(io::Error::other)?;
            persist_config(&self.config_path, &bytes)
        }

        fn request_persist(&mut self) {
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
                    "Selection kept for this session; settings writer stopped unexpectedly"
                        .to_owned();
                self.dirty = true;
            }
        }

        fn poll_settings(&mut self) {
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
                self.status = format!(
                    "Selection kept for this session; settings could not be saved: {message}"
                );
                self.dirty = true;
            }
        }

        fn selected_source_entry(&self) -> Option<&Entry> {
            self.source_entries.get(self.source_index)
        }

        fn focused_entry(&self) -> Option<&Entry> {
            match self.panel {
                Panel::Destination => self.selected_destination_entry(),
                _ => self.selected_source_entry(),
            }
        }

        fn selected_destination_entry(&self) -> Option<&Entry> {
            self.destination_entries.get(self.destination_index)
        }

        fn handle_key(&mut self, key: Key, width: usize, height: usize) {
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
                    Key::PageUp => {
                        self.details_scroll = self.details_scroll.saturating_sub(visible)
                    }
                    Key::PageDown => {
                        self.details_scroll = self.details_scroll.saturating_add(visible)
                    }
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
                        "Sẽ tạo thư mục riêng tại: {}",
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
                    if let Some(panel) =
                        Layout::new(width, height).drive_button_at(x, y, self.panel)
                    {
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

        fn hover(&mut self, x: usize, y: usize, width: usize, height: usize) -> bool {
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
                Panel::Source => {
                    layout.entry_index(y, self.source_offset, self.source_entries.len())
                }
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

        fn mouse_wheel(&mut self, x: usize, y: usize, delta: isize, width: usize, height: usize) {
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

        fn clamp_viewports(&mut self, visible: usize) {
            self.source_offset = self
                .source_offset
                .min(self.source_entries.len().saturating_sub(visible));
            self.destination_offset = self
                .destination_offset
                .min(self.destination_entries.len().saturating_sub(visible));
        }

        fn next_panel(&mut self, width: usize, height: usize) {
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

        fn move_selection(&mut self, delta: isize, visible: usize) {
            match self.panel {
                Panel::Sidebar => {
                    self.sidebar_index =
                        moved_index(self.sidebar_index, 3 + self.drives.len(), delta);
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

        fn go_parent(&mut self) {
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

        fn activate(&mut self) {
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
                        self.status = if entry.path.extension().is_some_and(|ext| ext.eq_ignore_ascii_case("lnk")) {
                            "Shortcut không trỏ tới thư mục truy cập được, hoặc có tham số chạy. Không mở shortcut này."
                        } else { "File này được hiển thị để duyệt; hãy chọn .ahl, file Roblox hoặc manifest.json để chuyển đổi." }.to_owned();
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

        fn load_preview(&mut self, path: PathBuf) {
            self.last_output = None;
            self.reference_details.clear();
            self.stats = None;
            self.manifest_info = vec!["Reading source in the background...".to_owned()];
            self.status = "Reading source; browsing remains available".to_owned();
            if let Some(cancel) = self.preview_cancel.take() {
                cancel.store(true, std::sync::atomic::Ordering::Relaxed);
            }
            let cancel = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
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
        fn poll_preview(&mut self) {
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
                            "Nguồn đã sẵn sàng. C xuất vào thư mục riêng cạnh file; S để chọn nơi khác."
                        } else { "Nguồn đã sẵn sàng. D đổi ổ · S chọn nơi lưu · C xuất vào thư mục riêng." }.to_owned();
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
        fn open_confirmation(&mut self) {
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

        fn start_export(&mut self) {
            let Some(manifest) = self.config.manifest_path.clone() else {
                return;
            };
            let Some((destination, output_is_parent)) = self.output_selection() else {
                return;
            };
            let output_name = output_folder_name(Some(&manifest));
            if self.loading_since.is_some() {
                return;
            }
            self.loading_since = Some(std::time::Instant::now());
            self.status = "Preparing export · Esc cancels safely".to_owned();
            self.reference_details.clear();
            self.dirty = true;
            let converter = find_converter();
            let log_base = env::current_exe()
                .ok()
                .and_then(|p| p.parent().map(Path::to_path_buf))
                .unwrap_or_else(|| self.workspace.clone());
            let reference_options = super::reference::Options {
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
            let (send, receive) = mpsc::channel();
            self.export_updates = Some(receive);
            let cancel = rbxl_script_extractor::control::CancelToken::default();
            self.export_cancel = Some(cancel.clone());
            std::thread::spawn(move || {
                let _worker = rbxl_script_extractor::control::WorkerGuard::enter();
                let destination = if output_is_parent {
                    match available_output(&destination, &output_name) {
                        Ok(path) => path,
                        Err(error) => {
                            let _ = send.send(JobUpdate::Finished(Err(error.to_string())));
                            return;
                        }
                    }
                } else {
                    destination
                };
                let _ = send.send(JobUpdate::Destination(destination.clone()));
                let mut log = match rbxl_script_extractor::diagnostics::TaskLog::create(
                    &log_base,
                    &manifest,
                    &destination,
                ) {
                    Ok(log) => log,
                    Err(error) => {
                        let _ = send.send(JobUpdate::Finished(Err(format!("Cannot create diagnostics log: {error}. Check write permissions and free space."))));
                        return;
                    }
                };
                let _ = send.send(JobUpdate::Log(log.path.clone()));
                let log_directory = log.directory.clone();
                let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| -> Result<String, String> {
                    cancel.check().map_err(|e| e.to_string())?;
                    let _ = log.record("Validating input and destination");
                    let _ = send.send(JobUpdate::Stage("Validating input and sources"));
                    let native = rbxl_script_extractor::native_export::is_native_export(&manifest);
                    if !is_input(&manifest)
                        || !(manifest.is_file() || native)
                        || !destination.parent().is_some_and(Path::is_dir)
                    {
                        return Err("Selected source or destination is no longer valid. Select it again and retry.".to_owned());
                    }
                    let project_name = destination.file_name().map(|n| n.to_string_lossy().into_owned()).filter(|n| !n.is_empty()).unwrap_or_else(|| "Potassium Studio Import".to_owned());
                    if native {
                        let _ = log.record("Converting Potassium native export (jsonl + optional Tovek)");
                        let _ = send.send(JobUpdate::Stage("Native export · Tovek fill · hierarchy"));
                        return rbxl_script_extractor::convert_result_with_cancel_and_app(
                            &manifest,
                            &destination,
                            &project_name,
                            &cancel,
                            Some(&log_base),
                        )
                        .map_err(|e| e.to_string());
                    }
                    if rbxl_script_extractor::import::supported(&manifest) {
                        return rbxl_script_extractor::import::convert_with_cancel(
                            &manifest,
                            &destination,
                            &project_name,
                            &cancel,
                            |stage| {
                                let _ = log.record(stage);
                                let _ = send.send(JobUpdate::Stage(stage));
                            },
                        )
                        .map_err(|e| e.to_string());
                    }
                    let summary = rbxl_script_extractor::inspect_with_cancel(&manifest, &cancel).map_err(|e| format!("Invalid export: {e}"))?;
                    if !summary.starts_with("Legacy v1:") {
                        let _ = log.record("Writing hierarchy workspace directly");
                        let _ = send.send(JobUpdate::Stage("Writing script and remote workspace"));
                        return rbxl_script_extractor::convert_result_with_cancel_and_app(&manifest, &destination, &project_name, &cancel, Some(&log_base)).map_err(|e| e.to_string());
                    }
                    let converter =
                        converter.ok_or("Place the matching manifest_to_rojo.exe beside this app for legacy v1 input.")?;
                    let _ = log.record("Checking legacy converter version");
                    let version = rbxl_script_extractor::process::run(Command::new(&converter).arg("--version"), &cancel, std::time::Duration::from_secs(10), &log_directory, "version").map_err(|e| e.to_string())?;
                    let expected =
                        format!("potassium-rojo {} hierarchy-v2", env!("CARGO_PKG_VERSION"));
                    if !version.status.success()
                        || String::from_utf8_lossy(&version.stdout).trim() != expected
                    {
                        return Err(format!(
                            "Matching converter {} hierarchy-v2 required beside this app. Reinstall both executables from the same release.",
                            env!("CARGO_PKG_VERSION")
                        ));
                    }
                    let transaction = rbxl_script_extractor::OutputTransaction::new(&destination).map_err(|e| e.to_string())?;
                    let child_output = transaction.path().join("project");
                    let _ = log.record("Building legacy project inside owned staging; streams: converter.stdout.log, converter.stderr.log");
                    send.send(JobUpdate::Stage("Building the Rojo project"))
                        .ok();
                    let output = rbxl_script_extractor::process::run(Command::new(&converter).arg(&manifest).arg(&child_output).arg(project_name), &cancel, std::time::Duration::from_secs(300), &log_directory, "converter").map_err(|e| e.to_string())?;
                    if !output.status.success() {
                        let details = String::from_utf8_lossy(&output.stderr);
                        let _ = log.record(&format!("Legacy converter exit status: {}\n{details}", output.status));
                        return Err(details.lines().rev().find(|line| !line.trim().is_empty()).unwrap_or("Converter failed; open its full error log with L.").to_owned());
                    }
                    // A zero exit code alone is insufficient evidence of a complete export.
                    let _: serde_json::Value = serde_json::from_slice(&fs::read(child_output.join("default.project.json")).map_err(|e| format!("Converter did not create a complete project: {e}"))?).map_err(|e| e.to_string())?;
                    let _: serde_json::Value = serde_json::from_slice(&fs::read(child_output.join("studio-import-manifest.json")).map_err(|e| format!("Converter did not create its import manifest: {e}"))?).map_err(|e| e.to_string())?;
                    let _ = log.record("Publishing completed workspace");
                    transaction.publish_subdir("project", &cancel).map_err(|e| e.to_string())?;
                    Ok(String::from_utf8_lossy(&output.stdout).lines().rev().find(|line| !line.trim().is_empty()).unwrap_or("Created legacy workspace.").to_owned())
                })).unwrap_or_else(|_| Err("Export worker encountered an unexpected error. Unfinished staging was removed; retry or open the log with L.".to_owned()));
                let result = if result.is_ok() {
                    let _ = log.record("Workspace published. Building source links in a supervised background task.");
                    let _ = send.send(JobUpdate::Stage("Mapping script links · Esc cancels"));
                    let analysis = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                        super::reference::analyze(&destination, &log_base, &log_directory, &reference_options, &cancel)
                    })).unwrap_or_else(|_| Err("Background source-link worker stopped unexpectedly; the converted workspace is preserved.".to_owned()));
                    match analysis {
                        Ok(outcome) => {
                            let _ = send.send(JobUpdate::Reference(outcome.details(&destination)));
                            Ok(outcome.status())
                        }
                        Err(error) => {
                            let _ = log.record(&format!("LINK ANALYSIS INCOMPLETE: {error}"));
                            let _ = send.send(JobUpdate::Reference(vec![
                                format!("Source links incomplete: {error}"),
                                "Converted files are preserved. L opens the complete log."
                                    .to_owned(),
                            ]));
                            Ok(super::reference::incomplete(cancel.is_cancelled()))
                        }
                    }
                } else if cancel.is_cancelled() {
                    Err("Cancelled safely. Output was not published; press C to retry. L opens the log.".to_owned())
                } else {
                    result
                };
                let _ = log.record(&match &result {
                    Ok(message) => format!("COMPLETED: {message}"),
                    Err(message) => format!("FAILED: {message}"),
                });
                let _ = send.send(JobUpdate::Finished(result));
            });
        }

        fn poll_export(&mut self) {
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
                            self.status = stage.to_owned();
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

        fn draw_with_terminal(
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

        fn render_rows(&self, width: usize, height: usize) -> Vec<String> {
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
            rows[0] = format!(
                "  {}  {}{}",
                paint("POTASSIUM", "\x1b[1;96m"),
                paint("/ ROJO", "\x1b[1;97m"),
                paint(
                    concat!("  v", env!("CARGO_PKG_VERSION"), " · WORKSPACE EXPORT"),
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
                "  1 ổ nguồn  2 ổ đích  D đổi ổ  Tab cột  S nơi lưu  C xuất  I chi tiết".to_owned()
            } else {
                "  1 ổ nguồn  2 ổ đích  D đổi ổ  Tab cột  Enter mở  ← quay lại  S nơi lưu  C xuất  I chi tiết  L log  R làm mới  Q thoát".to_owned()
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
                        "Ổ ĐĨA · NƠI LƯU"
                    } else {
                        "Ổ ĐĨA · NGUỒN"
                    },
                    &content,
                    box_height,
                    box_width,
                    true,
                );
                modal[box_height - 2] = format!(
                    "│{}│",
                    fit("↑↓ chọn · Enter mở · Esc hủy", box_width.saturating_sub(2))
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

        fn details_lines(&self, width: usize) -> Vec<String> {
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
                        .unwrap_or_else(|| "Tự động · cạnh file đầu vào".to_owned())
                ),
                String::new(),
                format!("Status: {}", self.status),
            ];
            if let Some(path) = self.last_output.as_ref().or(self.planned_output().as_ref()) {
                content.insert(0, format!("Thư mục kết quả: {}", path.display()));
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

        fn confirmation_lines(&self, box_width: usize) -> Vec<String> {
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
                    if super::renderer::display_width(&full) > box_width.saturating_sub(14) {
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
                            "  Tự tạo thư mục cạnh file; trùng tên thêm số. S chọn nơi khác."
                        } else if self.config.output_is_parent {
                            "  Tạo thư mục riêng; trùng tên sẽ thêm số. Giữ nguyên dữ liệu cũ."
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

    fn main_loop() -> io::Result<()> {
        let _shutdown = rbxl_script_extractor::control::ShutdownGuard::install()?;
        let mut app = App::new()?;
        let mut terminal = Terminal::enter()?;
        let mut screen = ScreenBuffer::default();
        // Windows waits can round upward to the host timer tick. An 8 ms budget
        // avoids turning a nominal 16 ms wait into roughly 31 ms input latency.
        let frame_interval = std::time::Duration::from_millis(8);
        let mut last_frame = std::time::Instant::now() - frame_interval;
        let mut last_animation = std::time::Instant::now();
        while !app.should_quit {
            app.poll_export();
            app.poll_preview();
            app.poll_browser();
            app.poll_settings();
            if app.loading_since.is_some()
                && last_animation.elapsed() >= std::time::Duration::from_millis(85)
            {
                app.dirty = true;
                last_animation = std::time::Instant::now();
            }
            let (width, height) = terminal.dimensions();
            if app.dirty && last_frame.elapsed() >= frame_interval {
                app.clamp_viewports(Layout::new(width, height).visible_entries);
                app.draw_with_terminal(&terminal, &mut screen)?;
                app.dirty = false;
                last_frame = std::time::Instant::now();
            }
            let timeout = if app.dirty {
                frame_interval
                    .saturating_sub(last_frame.elapsed())
                    .as_millis()
                    .max(1) as u32
            } else if app.loading_since.is_some()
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
                last_frame = std::time::Instant::now();
            }
        }
        // Q may arrive immediately after S/Enter. Drain the last autosave while
        // preserving its atomic replacement; ordinary navigation never waits.
        if app.settings_pending {
            let deadline = std::time::Instant::now() + std::time::Duration::from_secs(2);
            app.status = "Saving settings before exit…".to_owned();
            app.dirty = true;
            while app.settings_pending && std::time::Instant::now() < deadline {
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

    pub fn run() -> io::Result<()> {
        main_loop()
    }

    fn settings_reader() -> BackgroundReader<SettingsRequest, SettingsUpdate> {
        BackgroundReader::new(|request: SettingsRequest| {
            let _operation = rbxl_script_extractor::control::WorkerGuard::enter();
            SettingsUpdate {
                generation: request.generation,
                result: persist_config(&request.path, &request.bytes).map_err(|e| e.to_string()),
            }
        })
    }

    fn preview_reader() -> BackgroundReader<PreviewRequest, PreviewUpdate> {
        BackgroundReader::new(|request: PreviewRequest| {
            let _operation = rbxl_script_extractor::control::WorkerGuard::enter();
            let cancel = rbxl_script_extractor::control::CancelToken::from_flag(request.cancel);
            let result = (|| -> Result<_, String> {
                cancel.check().map_err(|e| e.to_string())?;
                if rbxl_script_extractor::import::supported(&request.path) {
                    let imported =
                        rbxl_script_extractor::import::read_with_cancel(&request.path, &cancel)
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
                        rbxl_script_extractor::inspect_manifest_with_cancel(&request.path, &cancel)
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

    fn is_input(path: &Path) -> bool {
        path.file_name().is_some_and(|n| {
            matches!(
                n.to_string_lossy().as_ref(),
                "manifest.json" | "manifest.partial.jsonl" | "summary.json"
            )
        }) || rbxl_script_extractor::native_export::is_native_export(path)
            || rbxl_script_extractor::import::supported(path)
    }
    fn viewport_position(position: Coord, window: SmallRect) -> Option<(usize, usize)> {
        if position.x < window.left
            || position.x > window.right
            || position.y < window.top
            || position.y > window.bottom
        {
            return None;
        }
        Some((
            (position.x - window.left) as usize,
            (position.y - window.top) as usize,
        ))
    }

    fn moved_index(current: usize, length: usize, delta: isize) -> usize {
        if length == 0 {
            return 0;
        }
        (current as isize)
            .saturating_add(delta)
            .clamp(0, length as isize - 1) as usize
    }

    fn accept_key_repeat(held_key: Option<u16>, key: u16) -> bool {
        held_key != Some(key) || matches!(key, VK_UP | VK_DOWN)
    }

    fn push_coalesced(events: &mut Vec<Key>, key: Key) {
        match (events.last_mut(), key) {
            (Some(last @ Key::MouseMove { .. }), Key::MouseMove { .. }) => *last = key,
            (
                Some(Key::MouseWheel {
                    x: old_x,
                    y: old_y,
                    delta: old_delta,
                }),
                Key::MouseWheel { x, y, delta },
            ) if *old_x == x && *old_y == y && old_delta.signum() == delta.signum() => {
                *old_delta += delta
            }
            (Some(Key::Resize), Key::Resize) => {}
            _ => events.push(key),
        }
    }

    fn move_cursor(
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

    fn frame_panel(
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

    fn nav_panel(
        selected: usize,
        focused: bool,
        height: usize,
        width: usize,
        has_manifest: bool,
        has_target: bool,
        drives: &[PathBuf],
    ) -> Vec<String> {
        let items = ["Workspace", "Last source", "Export target"];
        let mut content = vec![paint("LOCATIONS", "\x1b[90m").to_owned()];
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
        content.push(paint("Ổ ĐĨA · D", "\x1b[90m").to_owned());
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

    fn sidebar_drive_start(selected: usize, height: usize) -> usize {
        selected
            .saturating_sub(3)
            .saturating_sub(height.saturating_sub(8).saturating_sub(1))
    }

    fn manifest_summary(value: &serde_json::Value) -> (Vec<String>, Option<ExportStats>) {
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

    fn detail_panel(
        manifest: Option<&Path>,
        selected: Option<&Entry>,
        info: &[String],
        height: usize,
        width: usize,
    ) -> Vec<String> {
        let mut content = Vec::new();
        if let Some(entry) = selected {
            content.push(paint("BROWSER ITEM", "\x1b[90m").to_owned());
            content.push(entry.label.trim_end_matches('/').to_owned());
            content.push(if entry.is_dir {
                "Folder".to_owned()
            } else {
                "Input file".to_owned()
            });
            content.push(String::new());
            content.push(paint("LOCATION", "\x1b[90m").to_owned());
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
            content.push(paint("INPUT", "\x1b[90m").to_owned());
            content.extend(info.iter().cloned());
        }
        frame_panel("PREVIEW", &content, height, width, false)
    }

    fn job_panel(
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

    fn compact_overview_panel(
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

    fn manifest_panel(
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

    fn metadata_panel(selected: Option<&Entry>, height: usize, width: usize) -> Vec<String> {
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
                content.push("Đích thư mục:".to_owned());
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

    fn target_panel(
        directory: &Path,
        selected: Option<&Path>,
        empty: Option<bool>,
        height: usize,
        width: usize,
        planned: Option<&Path>,
        parent_mode: bool,
    ) -> Vec<String> {
        let mut content = vec![if selected.is_none() && planned.is_some() {
            "Tự động · cạnh file đầu vào".to_owned()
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
            content.push("Tạo thư mục kết quả riêng:".to_owned());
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

    fn wrap_text(value: &str, width: usize) -> Vec<String> {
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

    fn lower_panel_widths(width: usize, three_panels: bool) -> [usize; 3] {
        let available = width.saturating_sub(1);
        if !three_panels {
            return [available, 0, 0];
        }
        let content = available.saturating_sub(4);
        let third = content / 3;
        [third, third, content.saturating_sub(third * 2)]
    }

    fn pane_lines(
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
            ) + if width >= 12 { " [Ổ] " } else { "" }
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

    fn find_converter() -> Option<PathBuf> {
        let executable = env::current_exe().ok()?;
        let parent = executable.parent()?;
        let path = parent.join("manifest_to_rojo.exe");
        path.is_file().then_some(path)
    }

    fn paint(text: &str, color: &str) -> String {
        format!("{color}{text}\x1b[0m")
    }

    fn display_columns(text: &str) -> usize {
        super::renderer::display_width(text)
    }

    fn loading_bar(width: usize, elapsed_ms: usize) -> String {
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

    #[cfg(test)]
    mod tests {
        use super::*;

        fn test_app() -> App {
            let entries = |prefix: &str| {
                (0..12)
                    .map(|index| Entry {
                        path: PathBuf::from(format!("{prefix}{index}")),
                        label: format!("{prefix}{index}/"),
                        is_dir: true,
                        bytes: None,
                        shortcut: None,
                    })
                    .collect()
            };
            App {
                workspace: PathBuf::from("workspace"),
                config_path: PathBuf::from("config.json"),
                config: SavedConfig::default(),
                source_dir: PathBuf::from("source"),
                destination_dir: PathBuf::from("destination"),
                source_entries: entries("source"),
                destination_entries: entries("destination"),
                source_index: 5,
                destination_index: 8,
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
                last_log: None,
                preview_worker: preview_reader(),
                preview_pending: false,
                preview_generation: 0,
                preview_cancel: None,
                dirty: true,
                sidebar_index: 0,
                manifest_info: Vec::new(),
                browser_panel: Panel::Source,
                drives: vec![PathBuf::from(r"C:\"), PathBuf::from(r"D:\")],
                drive_picker: None,
                last_output: None,
                reference_details: Vec::new(),
                shortcut_returns: Default::default(),
                stats: None,
                panel: Panel::Source,
                confirm_open: false,
                details_open: false,
                details_scroll: 0,
                status: String::new(),
                loading_since: None,
                should_quit: false,
                run_requested: false,
            }
        }

        #[test]
        fn drive_picker_targets_the_active_browser_and_escape_changes_nothing() {
            let mut app = test_app();
            let source = app.source_dir.clone();
            let output = app.config.output_dir.clone();
            app.panel = Panel::Destination;
            app.handle_key(Key::Character('d'), 50, 18);
            assert!(
                app.drive_picker.is_some(),
                "small terminals need the drive picker too"
            );
            app.drives = vec![PathBuf::from(r"C:\"), PathBuf::from(r"D:\")];
            app.drive_picker = Some(1);
            app.handle_key(
                Key::MouseWheel {
                    x: 2,
                    y: 7,
                    delta: -120,
                },
                50,
                18,
            );
            assert_eq!(app.drive_picker, Some(1));
            app.handle_key(Key::Enter, 50, 18);
            assert_eq!(app.destination_dir, PathBuf::from(r"D:\"));
            assert_eq!(app.source_dir, source);
            assert_eq!(
                app.config.output_dir, output,
                "drive navigation must not confirm an export target"
            );
            app.handle_key(Key::Character('d'), 50, 18);
            app.handle_key(Key::Escape, 50, 18);
            assert_eq!(app.destination_dir, PathBuf::from(r"D:\"));
            assert!(!app.should_quit);
        }

        #[test]
        fn each_browser_has_an_explicit_drive_button_and_target_shortcut() {
            let mut app = test_app();
            let layout = Layout::new(160, 40);
            for panel in [Panel::Source, Panel::Destination] {
                app.panel = if panel == Panel::Source {
                    Panel::Destination
                } else {
                    Panel::Source
                };
                let left = if panel == Panel::Source {
                    layout.source_x
                } else {
                    layout.destination_x
                };
                let x = left + layout.browser_width - 4;
                app.handle_key(
                    Key::MouseClick {
                        x,
                        y: layout.body_top,
                        double: false,
                    },
                    160,
                    40,
                );
                assert_eq!(app.browser_panel, panel);
                assert!(app.drive_picker.is_some());
                app.handle_key(Key::Escape, 160, 40);
            }
            app.handle_key(Key::Character('1'), 50, 18);
            assert_eq!(app.browser_panel, Panel::Source);
            app.handle_key(Key::Escape, 50, 18);
            app.handle_key(Key::Character('2'), 50, 18);
            assert_eq!(app.browser_panel, Panel::Destination);
            app.handle_key(Key::Escape, 50, 18);
            app.panel = Panel::Source;
            app.next_panel(160, 40);
            assert_eq!(
                app.browser_panel,
                Panel::Destination,
                "Tab must update the newly focused browser"
            );
        }

        #[test]
        fn folder_shortcut_back_returns_to_its_origin_in_both_columns() {
            let mut app = test_app();
            for panel in [Panel::Source, Panel::Destination] {
                app.panel = panel;
                let old = if panel == Panel::Source {
                    app.source_dir.clone()
                } else {
                    app.destination_dir.clone()
                };
                let target = PathBuf::from(r"C:\ShortcutTarget");
                app.enter_directory(Entry {
                    path: target.clone(),
                    label: "alias ↗/".to_owned(),
                    is_dir: true,
                    bytes: None,
                    shortcut: Some(old.join("alias.lnk")),
                });
                assert_eq!(
                    if panel == Panel::Source {
                        &app.source_dir
                    } else {
                        &app.destination_dir
                    },
                    &target
                );
                app.go_parent();
                assert_eq!(
                    if panel == Panel::Source {
                        &app.source_dir
                    } else {
                        &app.destination_dir
                    },
                    &old
                );
            }
        }

        #[test]
        fn unsupported_files_are_visible_but_do_not_replace_selected_input() {
            let mut app = test_app();
            let original = PathBuf::from("input.ahl");
            app.config.manifest_path = Some(original.clone());
            app.source_entries = std::sync::Arc::from([Entry {
                path: PathBuf::from("application.exe"),
                label: "application.exe".to_owned(),
                is_dir: false,
                bytes: Some(42),
                shortcut: None,
            }]);
            app.source_index = 0;
            app.activate();
            assert_eq!(app.config.manifest_path, Some(original));
            assert!(!app.preview_pending);
            assert!(app.status.contains("hiển thị"));
        }

        #[test]
        fn sidebar_drive_hit_uses_last_browser_and_ignores_its_section_headings() {
            let mut app = test_app();
            app.panel = Panel::Destination;
            let layout = Layout::new(160, 40);
            assert!(!app.hover(2, layout.body_top + 6, 160, 40));
            assert_eq!(app.browser_panel, Panel::Destination);
            assert!(app.hover(2, layout.body_top + 8, 160, 40));
            assert_eq!(app.sidebar_index, 4);
            app.activate();
            assert_eq!(app.destination_dir, PathBuf::from(r"D:\"));
            assert_eq!(app.source_dir, PathBuf::from("source"));
            assert_eq!(
                layout.sidebar_index(layout.body_top + layout.upper_height - 1, 26, 28),
                None
            );
        }

        #[test]
        fn drive_modal_keeps_exactly_one_active_row_and_fits_resized_windows() {
            let mut app = test_app();
            app.drives = (b'A'..=b'Z')
                .map(|ch| PathBuf::from(format!("{}:\\", ch as char)))
                .collect();
            for selected in [0, 12, 25] {
                app.drive_picker = Some(selected);
                for width in [24, 50, 80, 160, 240] {
                    for height in [10, 18, 40] {
                        let rows = app.render_rows(width, height);
                        assert_eq!(rows.len(), height);
                        let active = rows
                            .iter()
                            .filter(|row| row.contains("\x1b[30;46m"))
                            .count();
                        assert_eq!(active, 1, "modal must hide the browser's active selection");
                        let mut screen = ScreenBuffer::default();
                        screen.present_to(rows, width, height, |_| Ok(())).unwrap();
                    }
                }
            }
        }

        #[test]
        fn selecting_a_parent_previews_child_and_migrates_nonempty_legacy_target() {
            let mut app = test_app();
            app.config.manifest_path = Some(PathBuf::from(r"C:\export\Nightbound.ahl"));
            app.config.output_dir = Some(app.destination_dir.clone());
            app.destination_empty = Some(false);
            app.open_confirmation();
            assert!(app.confirm_open);
            assert!(app.config.output_is_parent);
            assert_eq!(
                app.planned_output(),
                Some(app.destination_dir.join("Nightbound-rojo"))
            );
            let old: SavedConfig = serde_json::from_str(r#"{"outputDir":"D:\\previous"}"#).unwrap();
            assert!(
                !old.output_is_parent,
                "old exact-output settings remain readable"
            );
        }

        #[test]
        fn missing_output_defaults_beside_input_without_persisting_an_implicit_choice() {
            let mut app = test_app();
            let input = PathBuf::from(r"D:\My Exports\Đêm tối.ahl");
            app.config.manifest_path = Some(input);
            app.destination_dir = PathBuf::from(r"C:\unrelated-browser");
            assert_eq!(
                app.planned_output(),
                Some(PathBuf::from(r"D:\My Exports\Đêm tối-rojo"))
            );
            app.open_confirmation();
            assert!(app.confirm_open);
            assert!(app.config.output_dir.is_none());
            assert!(!app.settings_pending);
            let confirmation = app.confirmation_lines(76).join("\n");
            assert!(confirmation.contains("Đêm tối-rojo"));
            assert!(confirmation.contains("Tự tạo"));
            app.config.output_dir = Some(PathBuf::from(r"C:\chosen"));
            app.config.output_is_parent = true;
            assert_eq!(
                app.planned_output(),
                Some(PathBuf::from(r"C:\chosen\Đêm tối-rojo"))
            );
        }

        #[test]
        fn selection_stays_inside_list_bounds() {
            assert_eq!(moved_index(0, 3, -1), 0);
            assert_eq!(moved_index(2, 3, 1), 2);
            assert_eq!(moved_index(1, 3, 1), 2);
            assert_eq!(moved_index(0, 0, 1), 0);
        }

        #[test]
        fn layout_uses_actual_terminal_size_and_collapses_narrow_browsers() {
            let layout = Layout::new(50, 18);
            assert_eq!(layout.width, 50);
            assert_eq!(layout.height, 18);
            assert!(layout.single_browser);
            assert_eq!(layout.browser_width, 49);
            assert_eq!(layout.lower_height, 5);
        }

        #[test]
        fn removing_the_inner_rule_gives_each_pane_one_more_row() {
            let layout = Layout::new(160, 40);
            assert_eq!(layout.list_top, layout.body_top + 2);
            assert_eq!(layout.visible_entries, layout.upper_height - 3);
            assert_eq!(layout.visible_entries, 22);
        }

        #[test]
        fn wide_layout_matches_sidebar_four_columns_and_full_width_lower_row() {
            let layout = Layout::new(240, 40);
            assert_eq!(layout.sidebar_width, 22);
            assert_eq!(layout.browser_width, 52);
            assert_eq!(layout.manifest_width, layout.browser_width);
            assert_eq!(layout.detail_width, layout.browser_width);
            assert_eq!(
                layout.upper_height + layout.lower_height + 1,
                layout.body_height
            );
            assert!(layout.three_lower_panels);

            let lower = lower_panel_widths(layout.width, layout.three_lower_panels);
            assert_eq!(lower.iter().sum::<usize>() + 4, layout.width - 1);
            assert_eq!(lower, [78, 78, 79]);

            let lower_y = layout.body_top + layout.upper_height;
            assert_eq!(layout.panel_at(1, lower_y, Panel::Source), None);
        }

        #[test]
        fn narrow_layout_keeps_one_full_width_lower_panel() {
            let lower = lower_panel_widths(80, false);
            assert_eq!(lower, [79, 0, 0]);
        }

        #[test]
        fn navigation_uses_os_repeat_and_actions_do_not_repeat() {
            assert!(accept_key_repeat(None, VK_UP));
            assert!(accept_key_repeat(Some(VK_UP), VK_UP));
            assert!(!accept_key_repeat(Some(VK_RETURN), VK_RETURN));
        }

        #[test]
        fn mouse_coordinates_respect_the_current_viewport_origin_and_edges() {
            let window = SmallRect {
                left: 10,
                top: 20,
                right: 169,
                bottom: 59,
            };
            assert_eq!(
                viewport_position(Coord { x: 10, y: 20 }, window),
                Some((0, 0))
            );
            assert_eq!(
                viewport_position(Coord { x: 169, y: 59 }, window),
                Some((159, 39))
            );
            for position in [
                Coord { x: 9, y: 20 },
                Coord { x: 170, y: 20 },
                Coord { x: 10, y: 19 },
                Coord { x: 10, y: 60 },
            ] {
                assert_eq!(viewport_position(position, window), None);
            }
        }

        #[test]
        fn wheel_scrolls_only_the_pane_under_the_pointer() {
            let mut app = test_app();
            let layout = Layout::new(160, 18);
            app.handle_key(
                Key::MouseWheel {
                    x: layout.source_x + 1,
                    y: layout.list_top,
                    delta: -120,
                },
                160,
                18,
            );
            assert_eq!(app.panel, Panel::Source);
            assert_eq!(app.source_offset, 3);
            assert_eq!(app.source_index, 5);
            assert_eq!(app.destination_offset, 0);
            app.handle_key(
                Key::MouseWheel {
                    x: layout.destination_x + 1,
                    y: layout.list_top,
                    delta: -120,
                },
                160,
                18,
            );
            assert_eq!(app.panel, Panel::Source);
            assert_eq!(app.destination_offset, 3);
            assert_eq!(app.destination_index, 8);
            assert_eq!(app.source_offset, 3);
        }

        #[test]
        fn hover_focuses_and_selects_the_row_under_the_pointer() {
            let mut app = test_app();
            let layout = Layout::new(160, 40);
            app.hover(layout.destination_x + 1, layout.list_top + 2, 160, 40);
            assert_eq!(app.panel, Panel::Destination);
            assert_eq!(app.destination_index, 2);
            assert_eq!(app.source_index, 5);
        }

        #[test]
        fn hover_keeps_the_chosen_export_and_single_click_confirms_an_input_file() {
            let mut app = test_app();
            let source = PathBuf::from("source/manifest.json");
            app.config_path = std::env::temp_dir()
                .join(format!(
                    "potassium-absent-click-parent-{}",
                    std::process::id()
                ))
                .join("settings.json");
            app.source_entries = std::sync::Arc::from([Entry {
                path: source.clone(),
                label: "manifest.json".to_owned(),
                is_dir: false,
                bytes: None,
                shortcut: None,
            }]);
            app.source_index = 0;
            let layout = Layout::new(160, 40);
            let (x, y) = (layout.source_x + 1, layout.list_top);
            app.handle_key(Key::MouseMove { x, y }, 160, 40);
            assert!(app.config.manifest_path.is_none());
            assert!(!app.preview_pending);
            app.handle_key(
                Key::MouseClick {
                    x,
                    y,
                    double: false,
                },
                160,
                40,
            );
            assert_eq!(app.config.manifest_path, Some(source));
            assert!(app.preview_pending);
            assert!(app.settings_pending);
        }

        #[test]
        fn only_the_focused_pane_shows_an_active_selection_marker() {
            let entries = vec![Entry {
                path: PathBuf::from("folder"),
                label: "folder/".to_owned(),
                is_dir: true,
                bytes: None,
                shortcut: None,
            }];
            let inactive = pane_lines(
                "SOURCE",
                Path::new("workspace"),
                &entries,
                (0, 0),
                8,
                false,
                30,
            );
            let active = pane_lines(
                "SOURCE",
                Path::new("workspace"),
                &entries,
                (0, 0),
                8,
                true,
                30,
            );
            assert!(!strip_ansi(&inactive[2]).contains('›'));
            assert!(strip_ansi(&active[2]).contains('›'));
            assert!(strip_ansi(&active[2]).contains("📁 folder/"));
        }

        #[test]
        fn config_round_trips_windows_paths() {
            let config = SavedConfig {
                tovek_path: None,
                tovek_args: None,
                manifest_path: Some(PathBuf::from(r"C:\Potassium\workspace\place\manifest.json")),
                output_dir: Some(PathBuf::from(r"D:\Scripting\output")),
                output_is_parent: false,
                source_browser_dir: Some(PathBuf::from(r"C:\Potassium\workspace\place")),
                reference_previous: None,
                reference_watch: None,
            };
            let encoded = serde_json::to_vec(&config).unwrap();
            let decoded: SavedConfig = serde_json::from_slice(&encoded).unwrap();
            assert_eq!(decoded.manifest_path, config.manifest_path);
            assert_eq!(decoded.output_dir, config.output_dir);
        }

        #[test]
        fn fit_removes_ansi_before_clipping() {
            let clipped = fit("\x1b[31mabcdef\x1b[0m", 4);
            assert_eq!(strip_ansi(&clipped), "abc…");
        }

        #[test]
        fn fit_counts_folder_emoji_as_two_terminal_cells() {
            let fitted = fit("📁 Folder", 12);
            assert_eq!(display_width(&strip_ansi(&fitted)), 12);
        }

        #[test]
        fn stationary_pointer_does_not_pull_back_scrolled_viewport() {
            let mut app = test_app();
            let layout = Layout::new(160, 18);
            let (x, y) = (layout.source_x + 1, layout.list_top + 1);
            app.handle_key(Key::MouseMove { x, y }, 160, 18);
            let selected = app.source_index;
            for _ in 0..100 {
                app.handle_key(Key::MouseWheel { x, y, delta: -120 }, 160, 18);
                app.handle_key(Key::MouseMove { x, y }, 160, 18);
            }
            assert_eq!(
                app.source_offset,
                app.source_entries.len() - layout.visible_entries
            );
            assert_eq!(app.source_index, selected);
            let offset = app.source_offset;
            app.handle_key(Key::MouseMove { x, y: y + 1 }, 160, 18);
            assert_eq!(app.source_offset, offset);
            assert_eq!(app.source_index, offset + 2);
            app.dirty = false;
            app.handle_key(Key::MouseMove { x, y: y + 1 }, 160, 18);
            assert!(!app.dirty);
        }

        #[test]
        fn fractional_wheel_accumulates_independently_for_each_pane() {
            let mut app = test_app();
            let layout = Layout::new(160, 18);
            app.mouse_wheel(layout.source_x + 1, layout.list_top, -60, 160, 18);
            app.mouse_wheel(layout.destination_x + 1, layout.list_top, -60, 160, 18);
            assert_eq!((app.source_offset, app.destination_offset), (0, 0));
            app.mouse_wheel(layout.source_x + 1, layout.list_top, -60, 160, 18);
            assert_eq!((app.source_offset, app.destination_offset), (3, 0));
        }

        #[test]
        fn coalescing_preserves_clicks_and_wheel_direction_changes() {
            let mut keys = Vec::new();
            push_coalesced(&mut keys, Key::MouseMove { x: 1, y: 2 });
            push_coalesced(&mut keys, Key::MouseMove { x: 3, y: 4 });
            let click = Key::MouseClick {
                x: 3,
                y: 4,
                double: false,
            };
            push_coalesced(&mut keys, click);
            push_coalesced(
                &mut keys,
                Key::MouseWheel {
                    x: 3,
                    y: 4,
                    delta: -120,
                },
            );
            push_coalesced(
                &mut keys,
                Key::MouseWheel {
                    x: 3,
                    y: 4,
                    delta: -240,
                },
            );
            push_coalesced(
                &mut keys,
                Key::MouseWheel {
                    x: 3,
                    y: 4,
                    delta: 120,
                },
            );
            assert_eq!(
                keys,
                vec![
                    Key::MouseMove { x: 3, y: 4 },
                    click,
                    Key::MouseWheel {
                        x: 3,
                        y: 4,
                        delta: -360
                    },
                    Key::MouseWheel {
                        x: 3,
                        y: 4,
                        delta: 120
                    }
                ]
            );
        }

        #[test]
        fn rapid_navigation_has_at_most_one_highlight_across_all_panes() {
            let mut app = test_app();
            let layout = Layout::new(160, 18);
            for i in 0..600 {
                match i % 4 {
                    0 => app.handle_key(Key::Down, 160, 18),
                    1 => app.handle_key(
                        Key::MouseMove {
                            x: layout.destination_x + 1,
                            y: layout.list_top + 1,
                        },
                        160,
                        18,
                    ),
                    2 => app.handle_key(
                        Key::MouseWheel {
                            x: layout.source_x + 1,
                            y: layout.list_top,
                            delta: -120,
                        },
                        160,
                        18,
                    ),
                    _ => app.handle_key(Key::Tab, 160, 18),
                }
                let rows = app.render_rows(160, 18);
                assert!(
                    rows.iter()
                        .filter(|row| row.contains("\x1b[30;46m"))
                        .count()
                        <= 1
                );
            }
        }

        #[test]
        fn ten_thousand_mixed_mouse_resize_and_focus_events_remain_consistent() {
            let mut app = test_app();
            let entries = |prefix: &str| {
                (0..10_000)
                    .map(|i| Entry {
                        path: PathBuf::from(format!("{prefix}/{i}")),
                        label: format!("folder{i}/"),
                        is_dir: true,
                        bytes: None,
                        shortcut: None,
                    })
                    .collect()
            };
            app.source_entries = entries("source");
            app.destination_entries = entries("destination");
            let sizes = [
                (240, 40),
                (160, 18),
                (50, 18),
                (104, 10),
                (80, 40),
                (220, 32),
            ];
            let mut screen = ScreenBuffer::default();
            for i in 0..10_000 {
                let (width, height) = sizes[(i / 97) % sizes.len()];
                let layout = Layout::new(width, height);
                let x = if i % 2 == 0 {
                    layout.source_x + 1
                } else {
                    layout.destination_x + 1
                };
                let y = layout.list_top + i % layout.visible_entries.max(1);
                let event = match i % 11 {
                    0 => Key::MouseWheel { x, y, delta: -360 },
                    1 => Key::MouseMove { x, y },
                    2 => Key::MouseClick {
                        x,
                        y,
                        double: false,
                    },
                    3 => Key::Tab,
                    4 => Key::MouseWheel { x, y, delta: 60 },
                    5 => Key::Resize,
                    6 => Key::FocusLost,
                    7 => Key::Down,
                    8 => Key::PageUp,
                    9 => Key::MouseWheel { x, y, delta: 120 },
                    _ => Key::Home,
                };
                let selected = (app.source_index, app.destination_index);
                app.handle_key(event, width, height);
                if matches!(event, Key::MouseWheel { .. } | Key::Resize | Key::FocusLost) {
                    assert_eq!(
                        (app.source_index, app.destination_index),
                        selected,
                        "viewport/focus event changed committed row at event {i}"
                    );
                }
                app.clamp_viewports(layout.visible_entries);
                assert!(app.source_index < app.source_entries.len());
                assert!(app.destination_index < app.destination_entries.len());
                assert!(
                    app.source_offset
                        <= app
                            .source_entries
                            .len()
                            .saturating_sub(layout.visible_entries)
                );
                assert!(
                    app.destination_offset
                        <= app
                            .destination_entries
                            .len()
                            .saturating_sub(layout.visible_entries)
                );
                let rows = app.render_rows(width, height);
                assert!(
                    rows.iter()
                        .filter(|row| row.contains("\x1b[30;46m"))
                        .count()
                        <= 1,
                    "duplicate active selection at event {i}"
                );
                if i % 17 == 0 {
                    screen.present_to(rows, width, height, |_| Ok(())).unwrap();
                }
            }
        }

        #[test]
        fn stalled_settings_worker_does_not_block_mouse_or_resize() {
            let mut app = test_app();
            let (started, starting) = mpsc::channel();
            let (resume, blocked) = mpsc::channel();
            app.settings_worker = BackgroundReader::new(move |request: SettingsRequest| {
                started.send(()).unwrap();
                blocked.recv().unwrap();
                SettingsUpdate {
                    generation: request.generation,
                    result: Ok(()),
                }
            });
            app.request_persist();
            starting
                .recv_timeout(std::time::Duration::from_secs(2))
                .unwrap();
            for i in 0..1_000 {
                let layout = Layout::new(160, 18);
                app.handle_key(
                    Key::MouseWheel {
                        x: layout.source_x + 1,
                        y: layout.list_top,
                        delta: if i % 2 == 0 { -120 } else { 120 },
                    },
                    160,
                    18,
                );
                app.handle_key(Key::Resize, 160, 18);
                app.poll_settings();
                assert!(app.settings_pending);
            }
            resume.send(()).unwrap();
            let deadline = std::time::Instant::now() + std::time::Duration::from_secs(2);
            while app.settings_pending && std::time::Instant::now() < deadline {
                app.poll_settings();
                std::thread::yield_now();
            }
            assert!(!app.settings_pending);
        }

        #[test]
        fn asynchronous_settings_failure_keeps_the_session_selection_and_shows_the_error() {
            let mut app = test_app();
            app.config_path = std::env::temp_dir()
                .join(format!(
                    "potassium-absent-settings-parent-{}",
                    std::process::id()
                ))
                .join("settings.json");
            app.panel = Panel::Destination;
            app.handle_key(Key::Character('s'), 160, 40);
            assert_eq!(app.config.output_dir.as_ref(), Some(&app.destination_dir));
            let deadline = std::time::Instant::now() + std::time::Duration::from_secs(2);
            while app.settings_pending && std::time::Instant::now() < deadline {
                app.poll_settings();
                std::thread::yield_now();
            }
            assert!(!app.settings_pending);
            assert!(app.status.contains("settings could not be saved"));
            assert!(app.status.contains("session"));
        }

        #[test]
        fn overview_counts_instance_classes_without_double_counting_compatibility_arrays() {
            let value = serde_json::json!({"schemaVersion":2,"nodes":[
                {"className":"Script","name":"same"},{"className":"Script","name":"same"},
                {"className":"LocalScript"},{"className":"ModuleScript"},
                {"className":"RemoteEvent"},{"className":"RemoteFunction"},
                {"className":"UnreliableRemoteEvent"},{"className":"Folder"}],
                "scripts":[{"className":"Script"}],"remotes":[{"className":"RemoteEvent"}]});
            let stats = ExportStats::from_manifest(&value).unwrap();
            assert_eq!(
                (stats.scripts, stats.local_scripts, stats.module_scripts),
                (2, 1, 1)
            );
            assert_eq!((stats.all_scripts(), stats.all_remotes()), (4, 3));
            let mut app = test_app();
            app.stats = Some(stats.clone());
            app.manifest_info = stats.lines();
            app.config.manifest_path = Some(PathBuf::from("manifest.json"));
            let rows = app.render_rows(160, 40);
            let plain = rows
                .iter()
                .map(|r| strip_ansi(r))
                .collect::<Vec<_>>()
                .join("\n");
            for label in [
                "EXPORT OVERVIEW",
                "LocalScript",
                "ModuleScript",
                "All remotes",
            ] {
                assert!(plain.contains(label), "{label} was hidden");
            }
        }

        #[test]
        fn overview_supports_legacy_and_rejects_unknown_or_malformed_data() {
            let value = serde_json::json!({"scripts":[{"className":"LocalScript"}],"remotes":[{"className":"RemoteFunction"}]});
            let stats = ExportStats::from_manifest(&value).unwrap();
            assert_eq!((stats.all_scripts(), stats.all_remotes()), (1, 1));
            assert!(
                ExportStats::from_manifest(&serde_json::json!({"schemaVersion":99,"nodes":[]}))
                    .is_none()
            );
            assert!(
                ExportStats::from_manifest(&serde_json::json!({"schemaVersion":2,"nodes":[{}]}))
                    .is_none()
            );
        }

        #[test]
        fn selected_export_counts_remain_visible_in_smaller_terminal_windows() {
            let mut app = test_app();
            let stats = ExportStats {
                scripts: 2,
                local_scripts: 57,
                module_scripts: 110,
                remote_events: 117,
                remote_functions: 22,
                unreliable_events: 0,
            };
            app.manifest_info = stats.lines();
            app.stats = Some(stats);
            app.config.manifest_path = Some(PathBuf::from("selected-export.ahl"));
            for width in [96, 110, 131, 160, 240] {
                for height in [30, 34, 40] {
                    let text = app
                        .render_rows(width, height)
                        .iter()
                        .map(|row| strip_ansi(row))
                        .collect::<Vec<_>>()
                        .join("\n");
                    for label in [
                        "selected-export.ahl",
                        "EXPORT OVERVIEW",
                        "LocalScript",
                        "ModuleScript",
                        "RemoteEvent",
                        "RemoteFunction",
                        "UnreliableRemoteEvent",
                    ] {
                        assert!(text.contains(label), "{label} hidden at {width}x{height}");
                    }
                }
            }
        }

        #[test]
        fn long_status_does_not_hide_the_loading_bar() {
            let panel = job_panel(
                &"A long status message. ".repeat(20),
                Some(std::time::Instant::now()),
                8,
                38,
            );
            assert!(panel.iter().any(|row| row.contains('━')));
        }

        #[test]
        fn details_keep_full_paths_errors_and_do_not_quit_or_move_browsers() {
            let mut app = test_app();
            let message = "Write failed: ".to_owned() + &"permission details ".repeat(300);
            app.status = message.clone();
            let path = "exports/".to_owned() + &"a-long-directory/".repeat(12) + "選択.ahl";
            app.config.manifest_path = Some(PathBuf::from(&path));
            let before = (
                app.source_index,
                app.source_offset,
                app.destination_index,
                app.destination_offset,
            );
            app.handle_key(Key::Character('i'), 131, 40);
            assert!(app.details_open);
            let lines = app.details_lines(84).concat();
            assert!(lines.contains(&message));
            assert!(lines.contains(&path));
            app.handle_key(Key::End, 131, 40);
            assert!(app.details_scroll > 0);
            app.handle_key(Key::Escape, 131, 40);
            assert!(!app.details_open && !app.should_quit);
            assert_eq!(
                before,
                (
                    app.source_index,
                    app.source_offset,
                    app.destination_index,
                    app.destination_offset
                )
            );
        }

        #[test]
        fn page_and_boundary_navigation_keep_cursor_visible() {
            let mut app = test_app();
            let layout = Layout::new(160, 18);
            app.handle_key(Key::End, 160, 18);
            assert_eq!(app.source_index, 11);
            assert!(app.source_index < app.source_offset + layout.visible_entries);
            app.handle_key(Key::Home, 160, 18);
            assert_eq!((app.source_index, app.source_offset), (0, 0));
            app.handle_key(Key::PageDown, 160, 18);
            assert_eq!(app.source_index, layout.visible_entries);
        }

        #[test]
        fn malformed_binary_preview_does_not_stop_the_worker_or_block_the_next_input() {
            fn wait(reader: &BackgroundReader<PreviewRequest, PreviewUpdate>) -> PreviewUpdate {
                let deadline = std::time::Instant::now() + std::time::Duration::from_secs(3);
                loop {
                    match reader.poll() {
                        Ok(update) => return update,
                        Err(mpsc::TryRecvError::Empty) => {}
                        Err(mpsc::TryRecvError::Disconnected) => {
                            panic!("Preview worker stopped after malformed input")
                        }
                    }
                    assert!(
                        std::time::Instant::now() < deadline,
                        "Preview did not complete"
                    );
                    std::thread::sleep(std::time::Duration::from_millis(5));
                }
            }
            let input = std::env::temp_dir().join(format!(
                "potassium-preview-binary-{}.rbxm",
                std::process::id()
            ));
            let valid = input.with_extension("ahl");
            fs::write(&valid,serde_json::to_vec(&serde_json::json!({"format":"potassium-ahl","formatVersion":1,"schemaVersion":2,"hierarchyFormat":"potassium-nodes-v2","nodes":[{"id":"s","name":"QA","className":"ModuleScript","sourceId":"code"}],"sources":[{"id":"code","source":"return 42"}]})).unwrap()).unwrap();
            let reader = preview_reader();
            let mut malformed = Vec::new();
            for (decoded, body) in [
                (4_u32, vec![0]),
                (8, vec![0x40, 0, 0, 0, 0]),
                (
                    8,
                    vec![0x28, 0xb5, 0x2f, 0xfd, 0x20, 4, 0x21, 0, 0, 0, 0, 0, 0],
                ),
            ] {
                let mut packet = b"<roblox!\x89\xff\r\n\x1a\n".to_vec();
                packet.extend([0; 18]);
                packet.extend(b"META");
                packet.extend((body.len() as u32).to_le_bytes());
                packet.extend(decoded.to_le_bytes());
                packet.extend([0; 4]);
                packet.extend(body);
                malformed.push(packet);
            }
            mod binary_strings {
                include!(concat!(
                    env!("CARGO_MANIFEST_DIR"),
                    "/tests/support/binary_strings.rs"
                ));
            }
            for metadata in [false, true] {
                malformed.push(binary_strings::packet(
                    metadata,
                    Some(80),
                    b"QA",
                    b"return 42",
                ));
            }
            mod binary_content {
                include!(concat!(
                    env!("CARGO_MANIFEST_DIR"),
                    "/tests/support/binary_content.rs"
                ));
            }
            for body in binary_content::malformed() {
                malformed.push(binary_content::packet(
                    &body,
                    binary_strings::packet(false, None, b"Content QA", b"return 42"),
                ));
            }
            mod binary_parents {
                include!(concat!(
                    env!("CARGO_MANIFEST_DIR"),
                    "/tests/support/binary_parents.rs"
                ));
            }
            malformed.extend(binary_parents::malformed());
            let next_generation = malformed.len() as u64 + 1;
            for (index, packet) in malformed.into_iter().enumerate() {
                fs::write(&input, packet).unwrap();
                let generation = index as u64 + 1;
                assert!(reader.request(PreviewRequest {
                    path: input.clone(),
                    generation,
                    cancel: std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false)),
                }));
                let result = wait(&reader);
                assert_eq!(result.generation, generation);
                assert!(result.result.is_err());
            }
            assert!(reader.request(PreviewRequest {
                path: valid.clone(),
                generation: next_generation,
                cancel: std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false))
            }));
            let next = wait(&reader);
            assert_eq!(next.generation, next_generation);
            assert_eq!(next.result.unwrap().1.unwrap().module_scripts, 1);
            fs::remove_file(input).unwrap();
            fs::remove_file(valid).unwrap();
        }

        #[test]
        fn stopped_worker_does_not_leave_infinite_loading() {
            let mut app = test_app();
            let (tx, rx) = mpsc::channel();
            drop(tx);
            app.export_updates = Some(rx);
            app.loading_since = Some(std::time::Instant::now());
            app.poll_export();
            app.poll_preview();
            assert!(app.loading_since.is_none());
            assert!(app.export_updates.is_none());
            assert!(app.status.contains("stopped unexpectedly"));
        }

        #[test]
        fn escape_cancels_the_task_without_quitting_and_allows_retry_after_cleanup() {
            let mut app = test_app();
            let token = rbxl_script_extractor::control::CancelToken::default();
            app.export_cancel = Some(token.clone());
            app.loading_since = Some(std::time::Instant::now());
            let (tx, rx) = mpsc::channel();
            app.export_updates = Some(rx);
            app.handle_key(Key::Escape, 160, 40);
            assert!(token.is_cancelled());
            assert!(!app.should_quit);
            assert!(app.loading_since.is_some());
            tx.send(JobUpdate::Finished(Err(
                "Cancelled safely. Press C to retry.".to_owned(),
            )))
            .unwrap();
            app.poll_export();
            assert!(app.loading_since.is_none());
            assert!(app.export_cancel.is_none());
            assert!(app.status.starts_with("Cancelled safely"));
            app.config.manifest_path = Some(PathBuf::from("input.ahl"));
            app.config.output_dir = Some(PathBuf::from("output"));
            app.open_confirmation();
            assert!(app.confirm_open);
        }

        #[test]
        fn dropping_app_after_terminal_error_requests_worker_cancellation() {
            let token = rbxl_script_extractor::control::CancelToken::default();
            {
                let mut app = test_app();
                app.export_cancel = Some(token.clone());
            }
            assert!(token.is_cancelled());
        }

        #[test]
        fn background_links_are_part_of_the_active_export_and_show_in_details() {
            let mut app = test_app();
            let (send, receive) = mpsc::channel();
            app.export_updates = Some(receive);
            app.loading_since = Some(std::time::Instant::now());
            send.send(JobUpdate::Stage("Mapping script links · Esc cancels"))
                .unwrap();
            app.poll_export();
            assert!(app.loading_since.is_some());
            assert!(app.status.contains("Mapping script links"));
            send.send(JobUpdate::Reference(vec![
                "Source map: output/_ref/INDEX.md".to_owned(),
            ]))
            .unwrap();
            send.send(JobUpdate::Finished(Ok(
                "Created workspace; links ready".to_owned()
            )))
            .unwrap();
            app.poll_export();
            assert!(app.loading_since.is_none());
            assert!(
                app.details_lines(160)
                    .iter()
                    .any(|line| line.contains("_ref/INDEX.md"))
            );
        }

        #[test]
        fn cancelled_analysis_keeps_the_successfully_created_workspace_status() {
            let mut app = test_app();
            let token = rbxl_script_extractor::control::CancelToken::default();
            token.cancel();
            app.export_cancel = Some(token);
            app.loading_since = Some(std::time::Instant::now());
            let (send, receive) = mpsc::channel();
            app.export_updates = Some(receive);
            send.send(JobUpdate::Finished(Ok(
                super::super::reference::incomplete(true),
            )))
            .unwrap();
            app.poll_export();
            assert!(app.status.contains("preserved"));
            assert!(!app.status.contains("not published"));
            assert!(!app.status.contains("Export failed"));
        }

        #[test]
        fn optional_snapshot_and_watch_settings_preserve_old_config_compatibility() {
            let old: SavedConfig = serde_json::from_str(r#"{"outputDir":"out"}"#).unwrap();
            assert!(old.reference_previous.is_none());
            assert!(old.reference_watch.is_none());
            let configured: SavedConfig = serde_json::from_str(
                r#"{"referencePrevious":"older-export","referenceWatch":"watch.txt"}"#,
            )
            .unwrap();
            let bytes = serde_json::to_vec(&configured).unwrap();
            let restored: SavedConfig = serde_json::from_slice(&bytes).unwrap();
            assert_eq!(
                restored.reference_watch.unwrap(),
                PathBuf::from("watch.txt")
            );
            assert_eq!(
                restored.reference_previous.unwrap(),
                PathBuf::from("older-export")
            );
        }

        #[test]
        fn confirmation_mouse_buttons_and_hover_do_not_trigger_extra_draws() {
            let mut app = test_app();
            app.confirm_open = true;
            app.dirty = false;
            app.handle_key(Key::MouseMove { x: 46, y: 21 }, 160, 40);
            assert!(!app.dirty);
            assert!(!app.run_requested);
            app.handle_key(
                Key::MouseClick {
                    x: 60,
                    y: 21,
                    double: false,
                },
                160,
                40,
            );
            assert!(!app.confirm_open);
            assert!(!app.run_requested);
            app.confirm_open = true;
            app.handle_key(
                Key::MouseClick {
                    x: 46,
                    y: 21,
                    double: false,
                },
                160,
                40,
            );
            assert!(app.run_requested);
            assert!(!app.confirm_open);
        }

        #[test]
        fn atomic_settings_replacement_preserves_old_content_on_failure() {
            let mut app = test_app();
            let temporary =
                std::env::temp_dir().join(format!("potassium-config-test-{}", std::process::id()));
            fs::create_dir_all(&temporary).unwrap();
            app.config_path = temporary.join("settings.json");
            app.persist().unwrap();
            let before = fs::read(&app.config_path).unwrap();
            let mut permissions = fs::metadata(&app.config_path).unwrap().permissions();
            permissions.set_readonly(true);
            fs::set_permissions(&app.config_path, permissions).unwrap();
            app.config.output_dir = Some(PathBuf::from("new destination"));
            assert!(app.persist().is_err());
            assert_eq!(fs::read(&app.config_path).unwrap(), before);
            // Clear only the readonly attribute of the exact test file before cleaning up.
            let mut permissions = fs::metadata(&app.config_path).unwrap().permissions();
            // This test module is Windows-only; this clears FILE_ATTRIBUTE_READONLY,
            // and cannot change Unix write permission bits.
            #[allow(clippy::permissions_set_readonly_false)]
            permissions.set_readonly(false);
            fs::set_permissions(&app.config_path, permissions).unwrap();
            fs::remove_file(&app.config_path).unwrap();
            fs::remove_dir(&temporary).unwrap();
        }

        #[test]
        fn layout_and_modal_never_write_beyond_small_or_resized_terminal() {
            let mut app = test_app();
            app.confirm_open = true;
            for width in [1, 8, 23, 24, 50, 80, 103, 104, 141, 142, 219, 220, 240] {
                for height in [1, 5, 9, 10, 18, 40] {
                    let mut screen = ScreenBuffer::default();
                    screen
                        .present_to(app.render_rows(width, height), width, height, |s| {
                            assert!(s.starts_with("\x1b[?2026h"));
                            Ok(())
                        })
                        .unwrap();
                }
            }
        }

        #[test]
        #[ignore = "explicit release performance audit"]
        fn render_performance_report() {
            let mut app = test_app();
            app.source_entries = (0..10000)
                .map(|i| Entry {
                    path: PathBuf::from(format!("source/{i}")),
                    label: format!("folder{i}/"),
                    is_dir: true,
                    bytes: None,
                    shortcut: None,
                })
                .collect();
            let mut screen = ScreenBuffer::default();
            let mut bytes = 0;
            let start = std::time::Instant::now();
            for _ in 0..1000 {
                app.handle_key(Key::Down, 160, 40);
                bytes += screen
                    .present_to(app.render_rows(160, 40), 160, 40, |_| Ok(()))
                    .unwrap();
            }
            println!(
                "1000 frames / 10000 cached entries: {:.3} ms/frame, {} output bytes",
                start.elapsed().as_secs_f64() * 1000.0 / 1000.0,
                bytes
            );
        }
    }
}

#[cfg(windows)]
fn main() {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    if args.first().is_some_and(|a| a == "--convert" || a == "--convert-native") {
        if !(3..=4).contains(&args.len()) {
            eprintln!(
                "--convert requires an AHL/Roblox/native-export path and empty output folder"
            );
            std::process::exit(1);
        }
        let name = args
            .get(3)
            .map(|v| v.to_string_lossy().into_owned())
            .unwrap_or_else(|| "Potassium Import".to_owned());
        let input = std::path::Path::new(&args[1]);
        let output = std::path::Path::new(&args[2]);
        let application = std::env::current_exe()
            .ok()
            .and_then(|path| path.parent().map(std::path::Path::to_path_buf))
            .unwrap_or_else(|| std::path::PathBuf::from("."));
        let cancel = rbxl_script_extractor::control::CancelToken::default();
        match rbxl_script_extractor::convert_result_with_cancel_and_app(
            input,
            output,
            &name,
            &cancel,
            Some(&application),
        ) {
            Ok(message) => {
                println!("{message}");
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
            }
            Err(error) => {
                eprintln!("{error}");
                std::process::exit(1);
            }
        }
        return;
    }
    if args.first().is_some_and(|a| a == "--inspect") {
        if args.len() != 2 {
            eprintln!("--inspect requires a file or native export folder");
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
    if args.first().is_some_and(|a| a == "--help") {
        println!(
            "potassium-rojo-tui [--workspace <folder> | --input <file> | <file>]\npotassium-rojo-tui --inspect <file-or-native-export>\npotassium-rojo-tui --convert <file-or-native-export> <empty-output-folder> [project-name]\npotassium-rojo-tui --convert-native <native-export-dir> <empty-output-folder> [project-name]"
        );
        return;
    }
    if args.first().is_some_and(|a| a == "--version") {
        println!(
            "potassium-rojo-tui {} hierarchy-v2",
            env!("CARGO_PKG_VERSION")
        );
        return;
    }
    if let Err(error) = app::run() {
        eprintln!("Could not start Potassium Rojo TUI: {error}");
        eprintln!("Run it from Windows Terminal or a Windows Console window.");
        eprintln!("Press Enter to close.");
        let _ = std::io::stdin().read_line(&mut String::new());
        std::process::exit(1);
    }
}
