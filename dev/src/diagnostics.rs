//! Export diagnostics contain paths, stages and errors, never script contents.
use std::{
    fs::{self, File, OpenOptions},
    io::{self, Write},
    path::{Path, PathBuf},
    sync::atomic::{AtomicU64, Ordering},
    time::{SystemTime, UNIX_EPOCH},
};
pub struct TaskLog {
    pub directory: PathBuf,
    pub path: PathBuf,
    file: File,
}
impl TaskLog {
    pub fn create(base: &Path, input: &Path, output: &Path) -> io::Result<Self> {
        static NEXT: AtomicU64 = AtomicU64::new(0);
        let timestamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_millis();
        let name = format!(
            "export-{timestamp}-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        );
        let mut last_error = None;
        for root in [
            base.join("logs"),
            std::env::temp_dir().join("potassium-rojo-logs"),
        ] {
            let directory = root.join(&name);
            match fs::create_dir_all(&root)
                .and_then(|()| fs::create_dir(&directory))
                .and_then(|()| {
                    OpenOptions::new()
                        .write(true)
                        .create_new(true)
                        .open(directory.join("export.log"))
                }) {
                Ok(file) => {
                    let path = directory.join("export.log");
                    let mut log = Self {
                        directory,
                        path,
                        file,
                    };
                    log.record(&format!(
                        "Potassium Rojo {}\nInput: {}\nOutput: {}",
                        env!("CARGO_PKG_VERSION"),
                        input.display(),
                        output.display()
                    ))?;
                    return Ok(log);
                }
                Err(error) => last_error = Some(error),
            }
        }
        Err(last_error.unwrap_or_else(|| io::Error::other("No writable diagnostics directory")))
    }
    pub fn record(&mut self, text: &str) -> io::Result<()> {
        writeln!(self.file, "{text}")?;
        self.file.flush()
    }
}
