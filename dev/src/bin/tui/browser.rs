//! Bounded background work for navigation, previews and settings.
use std::{
    collections::VecDeque,
    fs,
    io::{self, Write},
    path::{Path, PathBuf},
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, Ordering},
        mpsc,
    },
    time::{Duration, Instant},
};

#[path = "shortcut.rs"]
mod shortcut;

#[derive(Clone)]
pub(super) struct Entry {
    pub path: PathBuf,
    pub label: String,
    pub is_dir: bool,
    pub bytes: Option<u64>,
    /// Original .lnk location; path is its verified directory target.
    pub shortcut: Option<PathBuf>,
}

/// The OS drive bitmask does not touch removable or network volume contents.
pub(super) fn logical_drives() -> Vec<PathBuf> {
    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn GetLogicalDrives() -> u32;
    }
    drives_from_mask(unsafe { GetLogicalDrives() })
}

fn drives_from_mask(mask: u32) -> Vec<PathBuf> {
    (0..26)
        .filter(|bit| mask & (1 << bit) != 0)
        .map(|bit| PathBuf::from(format!("{}:\\", (b'A' + bit) as char)))
        .collect()
}

pub(super) fn output_folder_name(input: Option<&Path>) -> String {
    let name = input.and_then(|path| {
        if path.file_name().is_some_and(|name| name == "manifest.json") {
            path.parent()?.file_name()
        } else {
            path.file_stem()
        }
    });
    let clean: String = name
        .map(|name| name.to_string_lossy().into_owned())
        .unwrap_or_else(|| "Potassium".to_owned())
        .chars()
        .take(48)
        .map(|ch| {
            if ch.is_control() || "<>:\"/\\|?*".contains(ch) {
                '_'
            } else {
                ch
            }
        })
        .collect();
    let clean = clean.trim_matches([' ', '.']);
    format!(
        "{}-rojo",
        if clean.is_empty() { "Potassium" } else { clean }
    )
}

/// Called only by the export worker. Never reuse a child, even if it is empty.
pub(super) fn available_output(parent: &Path, name: &str) -> io::Result<PathBuf> {
    if !parent.is_dir() {
        return Err(io::Error::new(
            io::ErrorKind::NotFound,
            "Thư mục chứa kết quả không còn truy cập được; hãy chọn lại ổ/thư mục.",
        ));
    }
    for number in 1..=10_000 {
        let leaf = if number == 1 {
            name.to_owned()
        } else {
            format!("{name}-{number}")
        };
        let candidate = parent.join(leaf);
        match fs::symlink_metadata(&candidate) {
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(candidate),
            Err(error) => return Err(error),
            Ok(_) => continue,
        }
    }
    Err(io::Error::new(
        io::ErrorKind::AlreadyExists,
        "Không tìm được tên kết quả mới; hãy chọn thư mục khác.",
    ))
}

/// One worker per reader. An input burst queues work but never spawns a thread
/// per item; pending requests are replaced by the newest before doing any IO.
pub(super) struct BackgroundReader<Request, Response> {
    wake: mpsc::SyncSender<()>,
    request: Arc<Mutex<Option<Request>>>,
    response: Arc<Mutex<Option<Response>>>,
    alive: Arc<AtomicBool>,
}

impl<Request: Send + 'static, Response: Send + 'static> BackgroundReader<Request, Response> {
    pub fn new(mut read: impl FnMut(Request) -> Response + Send + 'static) -> Self {
        let (wake, incoming) = mpsc::sync_channel(1);
        let request = Arc::new(Mutex::new(None));
        let response = Arc::new(Mutex::new(None));
        let alive = Arc::new(AtomicBool::new(true));
        let worker_request = request.clone();
        let worker_response = response.clone();
        let worker_alive = alive.clone();
        std::thread::spawn(move || {
            struct Finished(Arc<AtomicBool>);
            impl Drop for Finished {
                fn drop(&mut self) {
                    self.0.store(false, Ordering::Relaxed);
                }
            }
            let _finished = Finished(worker_alive);
            while incoming.recv().is_ok() {
                let next = worker_request
                    .lock()
                    .unwrap_or_else(|e| e.into_inner())
                    .take();
                if let Some(next) = next {
                    let result = read(next);
                    *worker_response.lock().unwrap_or_else(|e| e.into_inner()) = Some(result);
                }
            }
        });
        Self {
            wake,
            request,
            response,
            alive,
        }
    }

    pub fn request(&self, request: Request) -> bool {
        if !self.alive.load(Ordering::Relaxed) {
            return false;
        }
        *self.request.lock().unwrap_or_else(|e| e.into_inner()) = Some(request);
        !matches!(
            self.wake.try_send(()),
            Err(mpsc::TrySendError::Disconnected(()))
        )
    }

    pub fn poll(&self) -> Result<Response, mpsc::TryRecvError> {
        self.response
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .take()
            .ok_or_else(|| {
                if self.alive.load(Ordering::Relaxed) {
                    mpsc::TryRecvError::Empty
                } else {
                    mpsc::TryRecvError::Disconnected
                }
            })
    }
}

#[derive(Clone)]
pub(super) struct DirectoryListing {
    pub entries: Arc<[Entry]>,
    pub empty: bool,
}

struct DirectoryRequest {
    path: PathBuf,
    generation: u64,
}

struct DirectoryUpdate {
    path: PathBuf,
    generation: u64,
    result: Result<DirectoryListing, String>,
}

pub(super) struct DirectoryBrowser {
    worker: BackgroundReader<DirectoryRequest, DirectoryUpdate>,
    path: Option<PathBuf>,
    generation: u64,
    pending: bool,
    error: Option<String>,
    cache: VecDeque<(PathBuf, DirectoryListing, Instant)>,
}

impl DirectoryBrowser {
    pub fn new(source_mode: bool) -> Self {
        Self {
            worker: BackgroundReader::new(move |request: DirectoryRequest| DirectoryUpdate {
                result: directory_entries(&request.path, source_mode).map_err(|e| e.to_string()),
                path: request.path,
                generation: request.generation,
            }),
            path: None,
            generation: 0,
            pending: false,
            error: None,
            cache: VecDeque::new(),
        }
    }

    pub fn request(&mut self, path: PathBuf, force: bool) -> Option<DirectoryListing> {
        self.generation = self.generation.wrapping_add(1);
        self.path = Some(path.clone());
        self.error = None;
        if !force
            && let Some(index) = self.cache.iter().position(|(cached, _, at)| {
                cached == &path && at.elapsed() < Duration::from_secs(3)
            })
        {
            let cached = self.cache.remove(index).expect("cache index exists");
            let listing = cached.1.clone();
            self.cache.push_front(cached);
            self.pending = false;
            return Some(listing);
        }
        self.pending = self.worker.request(DirectoryRequest {
            path,
            generation: self.generation,
        });
        if !self.pending {
            self.error = Some("Directory reader stopped unexpectedly".to_owned());
        }
        None
    }

    pub fn pending(&self) -> bool {
        self.pending
    }

    pub fn error(&self) -> Option<&str> {
        self.error.as_deref()
    }

    pub fn poll(&mut self) -> Option<Result<DirectoryListing, String>> {
        loop {
            let update = match self.worker.poll() {
                Ok(update) => update,
                Err(mpsc::TryRecvError::Empty) => return None,
                Err(mpsc::TryRecvError::Disconnected) if !self.pending => return None,
                Err(mpsc::TryRecvError::Disconnected) => {
                    self.pending = false;
                    let message = "Directory reader stopped unexpectedly".to_owned();
                    self.error = Some(message.clone());
                    return Some(Err(message));
                }
            };
            if update.generation != self.generation || self.path.as_ref() != Some(&update.path) {
                continue;
            }
            self.pending = false;
            match &update.result {
                Ok(listing) => {
                    self.cache.retain(|(path, _, _)| path != &update.path);
                    // Limit both number of folders and total cached entries. Current
                    // listings are shared with App and cache hits only clone Arc.
                    let total: usize = self.cache.iter().map(|(_, l, _)| l.entries.len()).sum();
                    if listing.entries.len() <= 20_000 {
                        let mut total = total;
                        while self.cache.len() >= 8 || total + listing.entries.len() > 50_000 {
                            let Some((_, old, _)) = self.cache.pop_back() else {
                                break;
                            };
                            total -= old.entries.len();
                        }
                        self.cache
                            .push_front((update.path, listing.clone(), Instant::now()));
                    }
                }
                Err(message) => self.error = Some(message.clone()),
            }
            return Some(update.result);
        }
    }
}

fn is_input(path: &Path) -> bool {
    path.file_name().is_some_and(|name| {
        matches!(
            name.to_string_lossy().as_ref(),
            "manifest.json" | "manifest.partial.jsonl" | "summary.json"
        )
    }) || rbxl_script_extractor::native_export::is_native_export(path)
        || rbxl_script_extractor::import::supported(path)
}

fn directory_entries(directory: &Path, source_mode: bool) -> io::Result<DirectoryListing> {
    let read_dir = fs::read_dir(directory)?;
    let mut entries = Vec::new();
    if let Some(parent) = directory.parent() {
        entries.push(Entry {
            path: parent.to_path_buf(),
            label: "..".to_owned(),
            is_dir: true,
            bytes: None,
            shortcut: None,
        });
    }
    let mut folders = Vec::new();
    let mut files = Vec::new();
    let mut empty = true;
    let mut links = None;
    for item in read_dir {
        let item = item?;
        empty = false;
        let file_type = item.file_type()?;
        let path = item.path();
        if file_type.is_dir() || (file_type.is_symlink() && path.is_dir()) {
            folders.push(Entry {
                label: format!("{}/", item.file_name().to_string_lossy()),
                path,
                is_dir: true,
                bytes: None,
                shortcut: None,
            });
        } else if file_type.is_file() || file_type.is_symlink() {
            if path
                .extension()
                .is_some_and(|ext| ext.eq_ignore_ascii_case("lnk"))
                && let Some(target) = links
                    .get_or_insert_with(shortcut::FolderLinks::new)
                    .target(&path)
            {
                folders.push(Entry {
                    path: target,
                    label: format!(
                        "{} ↗/",
                        path.file_stem().unwrap_or_default().to_string_lossy()
                    ),
                    is_dir: true,
                    bytes: None,
                    shortcut: Some(path),
                });
                continue;
            }
            files.push(Entry {
                label: item.file_name().to_string_lossy().into_owned(),
                path,
                is_dir: false,
                bytes: item.metadata().ok().map(|m| m.len()),
                shortcut: None,
            });
        }
    }
    // Compute each comparison key once, rather than allocating lowercase strings
    // in every O(n log n) comparator invocation.
    folders.sort_by_cached_key(|entry| entry.label.to_lowercase());
    files.sort_by_cached_key(|entry| {
        (
            source_mode && !is_input(&entry.path),
            entry.label.to_lowercase(),
        )
    });
    entries.extend(folders);
    entries.extend(files);
    Ok(DirectoryListing {
        entries: entries.into(),
        empty,
    })
}

pub(super) fn persist_config(path: &Path, bytes: &[u8]) -> io::Result<()> {
    static SEQUENCE: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
    let sequence = SEQUENCE.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
    let temporary = path.with_extension(format!("json.{}.{sequence}.tmp", std::process::id()));
    // Only clean up a file that this invocation actually created.
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&temporary)?;
    let result = file.write_all(bytes).and_then(|()| file.sync_all());
    drop(file);
    let result = result.and_then(|()| fs::rename(&temporary, path));
    if result.is_err() {
        let _ = fs::remove_file(&temporary);
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn folder_shortcuts_are_listed_in_both_modes_without_launching_any_target() {
        let root = std::env::temp_dir().join(format!("potassium-link-test-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        fs::create_dir(root.join("Thư mục đích")).unwrap();
        fs::write(
            root.join("application.exe"),
            b"inert fixture, never execute",
        )
        .unwrap();
        let creator = shortcut::FolderLinks::new();
        for (name, target, arguments) in [
            ("workspace.lnk", root.join("Thư mục đích"), ""),
            ("missing.lnk", root.join("absent"), ""),
            ("application.lnk", root.join("application.exe"), ""),
            ("arguments.lnk", root.join("Thư mục đích"), "not-run"),
        ] {
            assert!(creator.write_fixture(&root.join(name), &target, arguments));
        }
        fs::write(root.join("corrupt.lnk"), b"not a shortcut").unwrap();
        let before = fs::read(root.join("workspace.lnk")).unwrap();
        for source_mode in [true, false] {
            let listing = directory_entries(&root, source_mode).unwrap();
            let link = listing
                .entries
                .iter()
                .find(|entry| entry.label == "workspace ↗/")
                .unwrap();
            assert!(link.is_dir);
            assert_eq!(link.path, root.join("Thư mục đích"));
            assert_eq!(link.shortcut.as_ref(), Some(&root.join("workspace.lnk")));
            for name in [
                "application.exe",
                "application.lnk",
                "arguments.lnk",
                "corrupt.lnk",
                "missing.lnk",
            ] {
                let item = listing
                    .entries
                    .iter()
                    .find(|entry| entry.label == name)
                    .unwrap();
                assert!(!item.is_dir && item.shortcut.is_none());
            }
        }
        assert_eq!(fs::read(root.join("workspace.lnk")).unwrap(), before);
        assert_eq!(
            fs::read(root.join("application.exe")).unwrap(),
            b"inert fixture, never execute"
        );
        for name in [
            "workspace.lnk",
            "missing.lnk",
            "application.lnk",
            "arguments.lnk",
            "corrupt.lnk",
            "application.exe",
        ] {
            fs::remove_file(root.join(name)).unwrap();
        }
        fs::remove_dir(root.join("Thư mục đích")).unwrap();
        fs::remove_dir(root).unwrap();
    }

    #[test]
    fn drives_are_roots_in_letter_order_and_do_not_require_accessing_media() {
        assert_eq!(
            drives_from_mask((1 << 2) | (1 << 3) | (1 << 25)),
            vec![
                PathBuf::from(r"C:\"),
                PathBuf::from(r"D:\"),
                PathBuf::from(r"Z:\")
            ]
        );
        assert!(drives_from_mask(0).is_empty());
        assert_eq!(drives_from_mask(u32::MAX).len(), 26);
    }

    #[test]
    fn output_name_is_bounded_and_uses_export_name_without_path_components() {
        assert_eq!(
            output_folder_name(Some(Path::new(r"C:\Exports\Đêm tối.ahl"))),
            "Đêm tối-rojo"
        );
        assert_eq!(
            output_folder_name(Some(Path::new(r"C:\Exports\Game\manifest.json"))),
            "Game-rojo"
        );
        let name = output_folder_name(Some(Path::new(r"C:\Exports\bad<>name.ahl")));
        assert_eq!(name, "bad__name-rojo");
        assert!(output_folder_name(None).ends_with("-rojo"));
    }

    #[test]
    fn populated_parent_gets_a_new_child_without_changing_existing_files() {
        let directory =
            std::env::temp_dir().join(format!("potassium-parent-output-{}", std::process::id()));
        fs::create_dir(&directory).unwrap();
        fs::write(directory.join("keep.txt"), b"keep original").unwrap();
        fs::create_dir(directory.join("Game-rojo")).unwrap();
        fs::write(directory.join("Game-rojo-2"), b"file collision").unwrap();
        assert_eq!(
            available_output(&directory, "Game-rojo").unwrap(),
            directory.join("Game-rojo-3")
        );
        assert_eq!(
            fs::read(directory.join("keep.txt")).unwrap(),
            b"keep original"
        );
        assert_eq!(
            fs::read_dir(&directory).unwrap().count(),
            3,
            "planning must not create output"
        );
        assert!(available_output(&directory.join("missing"), "Game-rojo").is_err());
        fs::remove_file(directory.join("keep.txt")).unwrap();
        fs::remove_file(directory.join("Game-rojo-2")).unwrap();
        fs::remove_dir(directory.join("Game-rojo")).unwrap();
        fs::remove_dir(directory).unwrap();
    }

    #[test]
    fn input_burst_coalesces_without_spawning_or_processing_each_request() {
        let (blocked, wait) = mpsc::channel();
        let (started, started_rx) = mpsc::channel();
        let count = Arc::new(std::sync::atomic::AtomicUsize::new(0));
        let worker_count = count.clone();
        let worker = BackgroundReader::new(move |request: usize| {
            worker_count.fetch_add(1, Ordering::Relaxed);
            if request == 0 {
                started.send(()).unwrap();
                wait.recv().unwrap();
            }
            request
        });
        worker.request(0);
        started_rx.recv_timeout(Duration::from_secs(2)).unwrap();
        for request in 1..=10_000 {
            worker.request(request);
        }
        blocked.send(()).unwrap();
        let deadline = Instant::now() + Duration::from_secs(2);
        let mut updates = Vec::new();
        while Instant::now() < deadline {
            if let Ok(value) = worker.poll() {
                updates.push(value);
                if value == 10_000 {
                    break;
                }
            }
            std::thread::yield_now();
        }
        assert_eq!(updates.last(), Some(&10_000));
        assert_eq!(count.load(Ordering::Relaxed), 2);
    }

    #[test]
    fn stale_directory_updates_cannot_replace_a_newer_location() {
        let (wake, incoming) = mpsc::sync_channel(1);
        let requests = Arc::new(Mutex::new(None));
        let responses = Arc::new(Mutex::new(None));
        let mut browser = DirectoryBrowser {
            worker: BackgroundReader {
                wake,
                request: requests.clone(),
                response: responses.clone(),
                alive: Arc::new(AtomicBool::new(true)),
            },
            path: None,
            generation: 0,
            pending: false,
            error: None,
            cache: VecDeque::new(),
        };
        browser.request(PathBuf::from("old"), false);
        incoming.recv().unwrap();
        let old = requests.lock().unwrap().take().unwrap();
        browser.request(PathBuf::from("new"), false);
        incoming.recv().unwrap();
        let new = requests.lock().unwrap().take().unwrap();
        let listing = DirectoryListing {
            entries: Arc::from([]),
            empty: true,
        };
        *responses.lock().unwrap() = Some(DirectoryUpdate {
            path: old.path,
            generation: old.generation,
            result: Ok(listing.clone()),
        });
        assert!(browser.poll().is_none());
        assert!(browser.pending());
        *responses.lock().unwrap() = Some(DirectoryUpdate {
            path: new.path.clone(),
            generation: new.generation,
            result: Ok(listing.clone()),
        });
        let accepted = browser.poll().unwrap().unwrap();
        assert!(!browser.pending());
        let cached = browser.request(new.path, false).unwrap();
        assert!(Arc::ptr_eq(&accepted.entries, &cached.entries));
        assert!(incoming.try_recv().is_err(), "cache hit scheduled IO");
        browser.request(PathBuf::from("new"), true);
        assert!(browser.pending());
        assert!(
            incoming.try_recv().is_ok(),
            "explicit refresh did not schedule IO"
        );
    }

    #[test]
    fn directory_read_shows_other_files_without_mistaking_them_for_empty() {
        let directory =
            std::env::temp_dir().join(format!("potassium-directory-test-{}", std::process::id()));
        fs::create_dir(&directory).unwrap();
        let file = directory.join("ignored.txt");
        fs::write(&file, b"not an export").unwrap();
        let source = directory_entries(&directory, true).unwrap();
        assert!(!source.empty);
        assert!(
            source
                .entries
                .iter()
                .any(|entry| entry.label == "ignored.txt" && !entry.is_dir)
        );
        let absent = directory.join("absent");
        assert!(directory_entries(&absent, false).is_err());
        fs::remove_file(file).unwrap();
        assert!(directory_entries(&directory, false).unwrap().empty);
        fs::remove_dir(directory).unwrap();
    }
}
