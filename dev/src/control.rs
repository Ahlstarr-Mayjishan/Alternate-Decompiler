//! Cooperative cancellation shared by readers, validation and output publication.
use crate::Result;
use std::{
    fmt,
    io::{self, Read, Write},
    sync::{
        Arc, Mutex, OnceLock, Weak,
        atomic::{AtomicBool, AtomicUsize, Ordering},
    },
};

#[derive(Clone)]
pub struct CancelToken(Arc<AtomicBool>);
static TOKENS: OnceLock<Mutex<Vec<Weak<AtomicBool>>>> = OnceLock::new();
static WORKERS: AtomicUsize = AtomicUsize::new(0);
pub const MAX_INPUT_BYTES: u64 = 512 * 1024 * 1024;

impl Default for CancelToken {
    fn default() -> Self {
        Self::from_flag(Arc::new(AtomicBool::new(false)))
    }
}
impl CancelToken {
    pub fn from_flag(flag: Arc<AtomicBool>) -> Self {
        let mut tokens = TOKENS
            .get_or_init(Mutex::default)
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        tokens.retain(|token| token.strong_count() != 0);
        tokens.push(Arc::downgrade(&flag));
        Self(flag)
    }
    pub fn cancel(&self) {
        self.0.store(true, Ordering::Release);
    }
    pub fn is_cancelled(&self) -> bool {
        self.0.load(Ordering::Acquire)
    }
    pub fn check(&self) -> Result<()> {
        if self.is_cancelled() {
            Err(Cancelled.into())
        } else {
            Ok(())
        }
    }
    pub fn read_file(&self, path: &std::path::Path) -> Result<Vec<u8>> {
        self.read_file_with_limit(path, MAX_INPUT_BYTES)
    }
    pub(crate) fn read_file_with_limit(
        &self,
        path: &std::path::Path,
        limit: u64,
    ) -> Result<Vec<u8>> {
        let mut bytes = Vec::new();
        self.open_input_with_limit(path, limit)?
            .read_to_end(&mut bytes)?;
        Ok(bytes)
    }
    pub(crate) fn open_input(
        &self,
        path: &std::path::Path,
    ) -> Result<CancellableReader<LimitedReader<std::fs::File>>> {
        self.open_input_with_limit(path, MAX_INPUT_BYTES)
    }
    fn open_input_with_limit(
        &self,
        path: &std::path::Path,
        limit: u64,
    ) -> Result<CancellableReader<LimitedReader<std::fs::File>>> {
        let limit = limit.min(MAX_INPUT_BYTES);
        self.check()?;
        let file = std::fs::File::open(path)?;
        // Check this open handle, then enforce the same limit while streaming:
        // a file can grow after metadata was checked.
        let metadata = file.metadata()?;
        if !metadata.is_file() {
            return Err(format!("Input must be a regular file: {}", path.display()).into());
        }
        if metadata.len() > limit {
            return Err(format!("{}: {}", InputLimitExceeded(limit), path.display()).into());
        }
        Ok(self.reader(LimitedReader::new(file, limit)))
    }
    pub fn write_file(&self, path: &std::path::Path, bytes: &[u8]) -> Result<()> {
        use std::io::Write;
        self.check()?;
        let mut file = std::fs::File::create(path)?;
        for chunk in bytes.chunks(64 * 1024) {
            self.check()?;
            file.write_all(chunk)?;
        }
        Ok(())
    }
    pub(crate) fn reader<R: Read>(&self, reader: R) -> CancellableReader<R> {
        CancellableReader {
            reader,
            cancel: self.clone(),
        }
    }
    pub(crate) fn writer<W: Write>(&self, writer: W) -> CancellableWriter<W> {
        CancellableWriter {
            writer,
            cancel: self.clone(),
        }
    }
}
#[derive(Debug)]
pub struct Cancelled;
impl fmt::Display for Cancelled {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("Task cancelled")
    }
}
impl std::error::Error for Cancelled {}
struct InputLimitExceeded(u64);
impl fmt::Debug for InputLimitExceeded {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        fmt::Display::fmt(self, f)
    }
}
impl fmt::Display for InputLimitExceeded {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        if self.0.is_multiple_of(1024 * 1024) {
            write!(
                f,
                "Input exceeds the supported {} MiB limit",
                self.0 / (1024 * 1024)
            )
        } else {
            write!(f, "Input exceeds the supported {} byte limit", self.0)
        }
    }
}
impl std::error::Error for InputLimitExceeded {}
pub(crate) struct LimitedReader<R> {
    reader: R,
    remaining: u64,
    limit: u64,
    overflowed: bool,
}
impl<R: Read> LimitedReader<R> {
    fn new(reader: R, limit: u64) -> Self {
        Self {
            reader,
            remaining: limit,
            limit,
            overflowed: false,
        }
    }
}
impl<R: Read> Read for LimitedReader<R> {
    fn read(&mut self, bytes: &mut [u8]) -> io::Result<usize> {
        if bytes.is_empty() {
            return Ok(0);
        }
        if self.overflowed {
            return Err(io::Error::other(InputLimitExceeded(self.limit)));
        }
        if self.remaining == 0 {
            // Returning EOF here could silently accept a valid JSON/XML prefix.
            // Require real EOF; consume at most one byte to detect overflow.
            if self.reader.read(&mut [0])? == 0 {
                return Ok(0);
            }
            self.overflowed = true;
            return Err(io::Error::other(InputLimitExceeded(self.limit)));
        }
        let allowed = bytes.len().min(self.remaining as usize);
        let read = self.reader.read(&mut bytes[..allowed])?;
        self.remaining -= read as u64;
        Ok(read)
    }
}
pub(crate) struct CancellableReader<R> {
    reader: R,
    cancel: CancelToken,
}
impl<R: Read> Read for CancellableReader<R> {
    fn read(&mut self, bytes: &mut [u8]) -> io::Result<usize> {
        if self.cancel.is_cancelled() {
            return Err(io::Error::other(Cancelled));
        }
        self.reader.read(bytes)
    }
}
impl CancellableReader<LimitedReader<std::fs::File>> {
    pub(crate) fn file_bytes(&self) -> io::Result<u64> {
        Ok(self.reader.reader.metadata()?.len())
    }
}
pub(crate) struct CancellableWriter<W> {
    writer: W,
    cancel: CancelToken,
}
impl<W: Write> Write for CancellableWriter<W> {
    fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
        if self.cancel.is_cancelled() {
            return Err(io::Error::other(Cancelled));
        }
        self.writer.write(bytes)
    }
    fn flush(&mut self) -> io::Result<()> {
        if self.cancel.is_cancelled() {
            return Err(io::Error::other(Cancelled));
        }
        self.writer.flush()
    }
}

/// Tracks operations that need time to cancel and remove their owned staging data.
pub struct WorkerGuard;
impl WorkerGuard {
    pub fn enter() -> Self {
        WORKERS.fetch_add(1, Ordering::AcqRel);
        Self
    }
}
impl Drop for WorkerGuard {
    fn drop(&mut self) {
        WORKERS.fetch_sub(1, Ordering::AcqRel);
    }
}
pub fn cancel_all() {
    if let Some(tokens) = TOKENS.get() {
        for token in tokens
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .iter()
            .filter_map(Weak::upgrade)
        {
            token.store(true, Ordering::Release);
        }
    }
}
pub fn wait_for_workers(limit: std::time::Duration) {
    let start = std::time::Instant::now();
    while WORKERS.load(Ordering::Acquire) != 0 && start.elapsed() < limit {
        std::thread::sleep(std::time::Duration::from_millis(10));
    }
}

#[cfg(windows)]
mod console {
    use super::*;
    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn SetConsoleCtrlHandler(
            handler: Option<unsafe extern "system" fn(u32) -> i32>,
            add: i32,
        ) -> i32;
    }
    unsafe extern "system" fn on_control(event: u32) -> i32 {
        if !matches!(event, 0 | 1 | 2 | 5 | 6) {
            return 0;
        }
        cancel_all();
        // Windows gives close handlers a short deadline. Cooperating operations
        // normally finish earlier; jobs also die if Windows terminates us first.
        wait_for_workers(std::time::Duration::from_millis(3500));
        i32::from(matches!(event, 0 | 1))
    }
    pub struct ShutdownGuard;
    impl ShutdownGuard {
        pub fn install() -> io::Result<Self> {
            if unsafe { SetConsoleCtrlHandler(Some(on_control), 1) } == 0 {
                Err(io::Error::last_os_error())
            } else {
                Ok(Self)
            }
        }
    }
    impl Drop for ShutdownGuard {
        fn drop(&mut self) {
            unsafe {
                SetConsoleCtrlHandler(Some(on_control), 0);
            }
        }
    }
}
#[cfg(windows)]
pub use console::ShutdownGuard;

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn limited_reader_accepts_real_eof_and_rejects_a_valid_prefix_with_extra_bytes() {
        let mut exact = LimitedReader::new(io::Cursor::new(b"null"), 4);
        let value: serde_json::Value = serde_json::from_reader(&mut exact).unwrap();
        assert!(value.is_null());
        let mut extra = LimitedReader::new(io::Cursor::new(b"null "), 4);
        assert!(
            serde_json::from_reader::<_, serde_json::Value>(&mut extra)
                .unwrap_err()
                .to_string()
                .contains("4 byte limit")
        );
        assert_eq!(extra.reader.position(), 5);
        assert!(extra.read(&mut [0]).is_err());
        assert_eq!(extra.reader.position(), 5);
    }
    #[test]
    fn limited_reader_keeps_zero_length_reads_and_cancellation_consistent() {
        let token = CancelToken::default();
        let mut reader = token.reader(LimitedReader::new(io::Cursor::new(b"abcdef"), 4));
        assert_eq!(reader.read(&mut []).unwrap(), 0);
        assert_eq!(reader.reader.reader.position(), 0);
        let mut prefix = [0; 8];
        assert_eq!(reader.read(&mut prefix).unwrap(), 4);
        assert_eq!(&prefix[..4], b"abcd");
        token.cancel();
        assert!(
            reader
                .read(&mut [0])
                .unwrap_err()
                .to_string()
                .contains("cancelled")
        );
        assert_eq!(reader.reader.reader.position(), 4);
    }
    #[test]
    fn smaller_source_budget_detects_growth_after_open_and_accepts_empty_at_zero() {
        let folder = std::env::temp_dir().join(format!("potassium-budget-{}", std::process::id()));
        std::fs::create_dir(&folder).unwrap();
        let path = folder.join("source.luau");
        let token = CancelToken::default();
        std::fs::write(&path, b"").unwrap();
        assert!(token.read_file_with_limit(&path, 0).unwrap().is_empty());
        std::fs::write(&path, b"ab").unwrap();
        let mut reader = token.open_input_with_limit(&path, 4).unwrap();
        std::fs::OpenOptions::new()
            .append(true)
            .open(&path)
            .unwrap()
            .write_all(b"cdef")
            .unwrap();
        let mut bytes = Vec::new();
        let error = reader.read_to_end(&mut bytes).unwrap_err();
        assert!(error.to_string().contains("4 byte limit"));
        assert_eq!(bytes, b"abcd");
        drop(reader);
        std::fs::remove_file(&path).unwrap();
        std::fs::remove_dir(&folder).unwrap();
    }
    #[test]
    fn reader_stops_after_request_without_consuming_more_input() {
        let token = CancelToken::default();
        let mut reader = token.reader(io::Cursor::new(b"abcdef"));
        let mut data = [0_u8; 2];
        assert_eq!(reader.read(&mut data).unwrap(), 2);
        token.cancel();
        assert!(
            reader
                .read(&mut data)
                .unwrap_err()
                .to_string()
                .contains("cancelled")
        );
        assert_eq!(reader.reader.position(), 2);
    }
}
