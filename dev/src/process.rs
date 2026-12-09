//! Windows converter supervision. A child cannot run before entering its job.
use crate::{Result, control::CancelToken};
use std::{
    ffi::c_void,
    fs::{File, OpenOptions},
    io::{self, Read, Write},
    os::windows::{io::AsRawHandle, process::CommandExt},
    path::Path,
    process::{Command, ExitStatus, Stdio},
    time::{Duration, Instant},
};

type Handle = *mut c_void;
#[repr(C)]
#[derive(Default)]
struct BasicLimits {
    process_time: i64,
    job_time: i64,
    flags: u32,
    minimum_working_set: usize,
    maximum_working_set: usize,
    active_process_limit: u32,
    affinity: usize,
    priority_class: u32,
    scheduling_class: u32,
}
#[repr(C)]
#[derive(Default)]
struct ExtendedLimits {
    basic: BasicLimits,
    io_counters: [u64; 6],
    process_memory_limit: usize,
    job_memory_limit: usize,
    peak_process_memory_used: usize,
    peak_job_memory_used: usize,
}
#[repr(C)]
struct ThreadEntry {
    size: u32,
    usage: u32,
    id: u32,
    process_id: u32,
    base_priority: i32,
    delta_priority: i32,
    flags: u32,
}
#[link(name = "kernel32")]
unsafe extern "system" {
    fn CreateJobObjectW(attributes: *const c_void, name: *const u16) -> Handle;
    fn SetInformationJobObject(job: Handle, class: u32, info: *const c_void, bytes: u32) -> i32;
    fn AssignProcessToJobObject(job: Handle, process: Handle) -> i32;
    fn TerminateJobObject(job: Handle, code: u32) -> i32;
    fn CloseHandle(handle: Handle) -> i32;
    fn CreateToolhelp32Snapshot(flags: u32, process_id: u32) -> Handle;
    fn Thread32First(snapshot: Handle, entry: *mut ThreadEntry) -> i32;
    fn Thread32Next(snapshot: Handle, entry: *mut ThreadEntry) -> i32;
    fn OpenThread(access: u32, inherit: i32, id: u32) -> Handle;
    fn ResumeThread(thread: Handle) -> u32;
    #[cfg(test)]
    fn OpenProcess(access: u32, inherit: i32, id: u32) -> Handle;
    #[cfg(test)]
    fn GetExitCodeProcess(process: Handle, code: *mut u32) -> i32;
}
struct OwnedHandle(Handle);
impl Drop for OwnedHandle {
    fn drop(&mut self) {
        unsafe {
            CloseHandle(self.0);
        }
    }
}
struct Job(OwnedHandle);
impl Job {
    fn new() -> io::Result<Self> {
        let handle = unsafe { CreateJobObjectW(std::ptr::null(), std::ptr::null()) };
        if handle.is_null() {
            return Err(io::Error::last_os_error());
        }
        let job = Self(OwnedHandle(handle));
        let mut limits = ExtendedLimits::default();
        limits.basic.flags = 0x0000_2000; // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if unsafe {
            SetInformationJobObject(
                handle,
                9,
                &limits as *const _ as *const c_void,
                std::mem::size_of_val(&limits) as u32,
            )
        } == 0
        {
            return Err(io::Error::last_os_error());
        }
        Ok(job)
    }
    fn terminate(&self) {
        unsafe {
            TerminateJobObject(self.0.0, 130);
        }
    }
}
fn resume_primary_thread(process_id: u32) -> io::Result<()> {
    let snapshot = unsafe { CreateToolhelp32Snapshot(4, 0) }; // TH32CS_SNAPTHREAD
    if snapshot == -1_isize as Handle {
        return Err(io::Error::last_os_error());
    }
    let snapshot = OwnedHandle(snapshot);
    let mut entry = ThreadEntry {
        size: std::mem::size_of::<ThreadEntry>() as u32,
        usage: 0,
        id: 0,
        process_id: 0,
        base_priority: 0,
        delta_priority: 0,
        flags: 0,
    };
    let mut present = unsafe { Thread32First(snapshot.0, &mut entry) } != 0;
    while present {
        if entry.process_id == process_id {
            let thread = unsafe { OpenThread(2, 0, entry.id) }; // THREAD_SUSPEND_RESUME
            if thread.is_null() {
                return Err(io::Error::last_os_error());
            }
            let thread = OwnedHandle(thread);
            if unsafe { ResumeThread(thread.0) } == u32::MAX {
                return Err(io::Error::last_os_error());
            }
            return Ok(());
        }
        present = unsafe { Thread32Next(snapshot.0, &mut entry) } != 0;
    }
    Err(io::Error::other(
        "Cannot locate the suspended converter thread",
    ))
}

pub struct Output {
    pub status: ExitStatus,
    /// Last 64 KiB for concise display. Complete streams are in their log files.
    pub stdout: Vec<u8>,
    pub stderr: Vec<u8>,
}
fn capture(mut input: impl Read, mut file: impl Write) -> io::Result<Vec<u8>> {
    let mut tail = Vec::new();
    let mut bytes = [0_u8; 8192];
    loop {
        let count = input.read(&mut bytes)?;
        if count == 0 {
            break;
        }
        file.write_all(&bytes[..count])?;
        tail.extend_from_slice(&bytes[..count]);
        if tail.len() > 64 * 1024 {
            tail.drain(..tail.len() - 64 * 1024);
        }
    }
    file.flush()?;
    Ok(tail)
}
fn create_stream_log(directory: &Path, label: &str, stream: &str) -> io::Result<File> {
    OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(directory.join(format!("{label}.{stream}.log")))
}
pub fn run(
    command: &mut Command,
    cancel: &CancelToken,
    timeout: Duration,
    log_directory: &Path,
    label: &str,
) -> Result<Output> {
    cancel.check()?;
    let stdout_log = create_stream_log(log_directory, label, "stdout")?;
    let stderr_log = create_stream_log(log_directory, label, "stderr")?;
    run_with_logs(command, cancel, timeout, stdout_log, stderr_log)
}
fn run_with_logs(
    command: &mut Command,
    cancel: &CancelToken,
    timeout: Duration,
    stdout_log: impl Write + Send + 'static,
    stderr_log: impl Write + Send + 'static,
) -> Result<Output> {
    let job = Job::new().map_err(|e| format!("Cannot create a supervised converter job: {e}"))?;
    let mut child = command
        .creation_flags(0x0800_0004) // CREATE_NO_WINDOW | CREATE_SUSPENDED
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("Cannot start converter: {e}"))?;
    if unsafe { AssignProcessToJobObject(job.0.0, child.as_raw_handle() as Handle) } == 0 {
        let error = io::Error::last_os_error();
        let _ = child.kill();
        let _ = child.wait();
        return Err(
            format!("Cannot supervise converter; it was stopped before running: {error}").into(),
        );
    }
    let stdout = child
        .stdout
        .take()
        .ok_or("Converter stdout pipe unavailable")?;
    let stderr = child
        .stderr
        .take()
        .ok_or("Converter stderr pipe unavailable")?;
    let (stdout_send, stdout_receive) = std::sync::mpsc::channel();
    let (stderr_send, stderr_receive) = std::sync::mpsc::channel();
    let stdout_thread = std::thread::spawn(move || {
        let _ = stdout_send.send(capture(stdout, stdout_log));
    });
    let stderr_thread = std::thread::spawn(move || {
        let _ = stderr_send.send(capture(stderr, stderr_log));
    });
    let mut stdout_result = None;
    let mut stderr_result = None;
    let resumed = resume_primary_thread(child.id());
    let start = Instant::now();
    let result: Result<ExitStatus> = if let Err(error) = resumed {
        Err(format!("Cannot resume the supervised converter: {error}").into())
    } else {
        loop {
            if cancel.is_cancelled() {
                break Err(crate::control::Cancelled.into());
            }
            if start.elapsed() >= timeout {
                break Err(format!("Converter exceeded {} seconds; it was stopped. Retry after checking the input.", timeout.as_secs()).into());
            }
            if stdout_result.is_none() {
                stdout_result = stdout_receive.try_recv().ok();
            }
            if stderr_result.is_none() {
                stderr_result = stderr_receive.try_recv().ok();
            }
            // Logging failure closes its pipe reader. Stop the complete job now,
            // even if the converter otherwise continues running indefinitely.
            if let Some(Err(error)) = &stdout_result {
                break Err(format!(
                    "Cannot write converter stdout log: {error}; converter stopped."
                )
                .into());
            }
            if let Some(Err(error)) = &stderr_result {
                break Err(format!(
                    "Cannot write converter stderr log: {error}; converter stopped."
                )
                .into());
            }
            if (stdout_thread.is_finished() && stdout_result.is_none())
                || (stderr_thread.is_finished() && stderr_result.is_none())
            {
                break Err("Converter log capture stopped unexpectedly; converter stopped.".into());
            }
            match child.try_wait() {
                Ok(Some(status)) => break Ok(status),
                Ok(None) => {}
                Err(error) => break Err(error.into()),
            }
            std::thread::sleep(Duration::from_millis(10));
        }
    };
    // Kill descendants even after a normal parent exit, before joining pipe drains.
    job.terminate();
    // Close the final job handle before waiting as a second kill guarantee; the
    // kill-on-close policy must not depend on TerminateJobObject succeeding.
    drop(job);
    let _ = child.wait();
    let stdout_join = stdout_thread.join();
    let stderr_join = stderr_thread.join();
    let status = result?;
    stdout_join.map_err(|_| "Converter stdout capture stopped unexpectedly")?;
    stderr_join.map_err(|_| "Converter stderr capture stopped unexpectedly")?;
    let stdout = match stdout_result {
        Some(result) => result,
        None => stdout_receive
            .recv()
            .map_err(|_| "Converter stdout log unavailable")?,
    }?;
    let stderr = match stderr_result {
        Some(result) => result,
        None => stderr_receive
            .recv()
            .map_err(|_| "Converter stderr log unavailable")?,
    }?;
    Ok(Output {
        status,
        stdout,
        stderr,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};
    struct Temp(std::path::PathBuf);
    impl Temp {
        fn new() -> Self {
            static NEXT: AtomicU64 = AtomicU64::new(0);
            let path = std::env::temp_dir().join(format!(
                "potassium-job-test-{}-{}",
                std::process::id(),
                NEXT.fetch_add(1, Ordering::Relaxed)
            ));
            std::fs::create_dir(&path).unwrap();
            Self(path)
        }
    }
    impl Drop for Temp {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.0);
        }
    }
    fn powershell(script: &str) -> Command {
        let mut command = Command::new("powershell.exe");
        command.args(["-NoProfile", "-NonInteractive", "-Command", script]);
        command
    }
    fn running(id: u32) -> bool {
        let process = unsafe { OpenProcess(0x1000, 0, id) };
        if process.is_null() {
            return false;
        }
        let process = OwnedHandle(process);
        let mut code = 0;
        unsafe { GetExitCodeProcess(process.0, &mut code) != 0 && code == 259 }
    }
    #[test]
    fn supervised_converter_logs_complete_streams_without_unbounded_memory() {
        let temp = Temp::new();
        let output = run(&mut powershell("[Console]::Out.Write(('x' * 180000)); [Console]::Error.WriteLine('detail'); exit 0"), &CancelToken::default(), Duration::from_secs(10), &temp.0, "complete").unwrap();
        assert!(output.status.success());
        assert_eq!(output.stdout.len(), 64 * 1024);
        assert_eq!(
            std::fs::metadata(temp.0.join("complete.stdout.log"))
                .unwrap()
                .len(),
            180000
        );
        assert!(String::from_utf8_lossy(&output.stderr).contains("detail"));
    }
    #[test]
    fn cancellation_terminates_converter_and_descendant_then_returns_promptly() {
        let temp = Temp::new();
        let directory = temp.0.clone();
        let token = CancelToken::default();
        let worker_token = token.clone();
        let worker = std::thread::spawn(move || {
            let script = "$p = Start-Process -WindowStyle Hidden -PassThru -FilePath powershell.exe -ArgumentList @('-NoProfile','-NonInteractive','-Command','Start-Sleep -Seconds 30'); [Console]::WriteLine($p.Id); Start-Sleep -Seconds 30";
            run(
                &mut powershell(script),
                &worker_token,
                Duration::from_secs(20),
                &directory,
                "cancel",
            )
            .map(|output| output.status.success())
            .map_err(|error| error.to_string())
        });
        let start = Instant::now();
        let path = temp.0.join("cancel.stdout.log");
        let id = loop {
            if let Ok(text) = std::fs::read_to_string(&path)
                && let Ok(id) = text.trim().parse::<u32>()
            {
                break id;
            }
            if start.elapsed() > Duration::from_secs(10) {
                token.cancel();
                let _ = worker.join();
                panic!("Converter never started its descendant");
            }
            std::thread::sleep(Duration::from_millis(10));
        };
        assert!(running(id));
        let requested = Instant::now();
        token.cancel();
        assert!(worker.join().unwrap().unwrap_err().contains("cancelled"));
        assert!(requested.elapsed() < Duration::from_secs(3));
        assert!(!running(id));
    }
    struct NoSpace;
    impl Write for NoSpace {
        fn write(&mut self, _: &[u8]) -> io::Result<usize> {
            Err(io::Error::from_raw_os_error(112))
        }
        fn flush(&mut self) -> io::Result<()> {
            Ok(())
        }
    }
    #[test]
    fn full_log_disk_stops_job_immediately_instead_of_waiting_for_timeout() {
        let start = Instant::now();
        let error = run_with_logs(&mut powershell("[Console]::WriteLine($PID); [Console]::Out.Write(('x' * 180000)); Start-Sleep -Seconds 30"), &CancelToken::default(), Duration::from_secs(20), NoSpace, io::sink()).err().expect("log write failure must fail the task");
        assert!(error.to_string().contains("stdout log"));
        assert!(
            start.elapsed() < Duration::from_secs(8),
            "must terminate on drain error, not after the 20s timeout"
        );
    }
    #[test]
    fn timeout_stops_and_reaps_a_hung_converter() {
        let temp = Temp::new();
        let start = Instant::now();
        let error = run(
            &mut powershell("Start-Sleep -Seconds 30"),
            &CancelToken::default(),
            Duration::from_millis(300),
            &temp.0,
            "timeout",
        )
        .err()
        .expect("hung converter must time out");
        assert!(error.to_string().contains("exceeded"));
        assert!(start.elapsed() < Duration::from_secs(3));
    }
}
