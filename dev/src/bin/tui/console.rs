//! Windows Console FFI, input decoding, and event coalescing.

use std::{
    ffi::c_void,
    io::{self, Write},
};

pub(crate) const STD_INPUT_HANDLE: i32 = -10;
pub(crate) const STD_OUTPUT_HANDLE: i32 = -11;
pub(crate) const ENABLE_WINDOW_INPUT: u32 = 0x0008;
pub(crate) const ENABLE_LINE_INPUT: u32 = 0x0002;
pub(crate) const ENABLE_ECHO_INPUT: u32 = 0x0004;
pub(crate) const ENABLE_MOUSE_INPUT: u32 = 0x0010;
pub(crate) const ENABLE_QUICK_EDIT_MODE: u32 = 0x0040;
pub(crate) const ENABLE_EXTENDED_FLAGS: u32 = 0x0080;
pub(crate) const ENABLE_VIRTUAL_TERMINAL_PROCESSING: u32 = 0x0004;
pub(crate) const KEY_EVENT: u16 = 0x0001;
pub(crate) const MOUSE_EVENT: u16 = 0x0002;
pub(crate) const WINDOW_BUFFER_SIZE_EVENT: u16 = 0x0004;
pub(crate) const FOCUS_EVENT: u16 = 0x0010;
pub(crate) const MOUSE_MOVED: u32 = 0x0001;
pub(crate) const DOUBLE_CLICK: u32 = 0x0002;
pub(crate) const MOUSE_WHEELED: u32 = 0x0004;
pub(crate) const LEFT_BUTTON_PRESSED: u32 = 0x0001;
pub(crate) const VK_UP: u16 = 0x26;
pub(crate) const VK_DOWN: u16 = 0x28;
pub(crate) const VK_LEFT: u16 = 0x25;
pub(crate) const VK_RIGHT: u16 = 0x27;
pub(crate) const VK_RETURN: u16 = 0x0d;
pub(crate) const VK_BACK: u16 = 0x08;
pub(crate) const VK_TAB: u16 = 0x09;
pub(crate) const VK_ESCAPE: u16 = 0x1b;
pub(crate) const VK_HOME: u16 = 0x24;
pub(crate) const VK_END: u16 = 0x23;
pub(crate) const VK_PRIOR: u16 = 0x21;
pub(crate) const VK_NEXT: u16 = 0x22;

#[repr(C)]
#[derive(Default, Clone, Copy)]
pub(crate) struct Coord {
    pub(crate) x: i16,
    pub(crate) y: i16,
}

#[repr(C)]
#[derive(Default, Clone, Copy)]
pub(crate) struct SmallRect {
    pub(crate) left: i16,
    pub(crate) top: i16,
    pub(crate) right: i16,
    pub(crate) bottom: i16,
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
    fn GetConsoleScreenBufferInfo(handle: *mut c_void, info: *mut ConsoleScreenBufferInfo) -> i32;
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
pub(crate) enum Key {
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

pub(crate) struct Terminal {
    input: *mut c_void,
    output: *mut c_void,
    old_input_mode: u32,
    old_output_mode: u32,
    held_key: Option<u16>,
    pub(crate) event_dimensions: (usize, usize),
}

impl Terminal {
    pub(crate) fn enter() -> io::Result<Self> {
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

    pub(crate) fn write_frame(&self, text: &str) -> io::Result<()> {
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

    pub(crate) fn read_events(&mut self, timeout: u32) -> io::Result<Vec<Key>> {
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

    pub(crate) fn dimensions(&self) -> (usize, usize) {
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

pub(crate) fn viewport_position(position: Coord, window: SmallRect) -> Option<(usize, usize)> {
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

pub(crate) fn accept_key_repeat(held_key: Option<u16>, key: u16) -> bool {
    held_key != Some(key) || matches!(key, VK_UP | VK_DOWN)
}

pub(crate) fn push_coalesced(events: &mut Vec<Key>, key: Key) {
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
