//! Exercise the actual CLI legacy branch, including a failure after a first file.
use serde_json::json;
use std::{
    fs,
    path::PathBuf,
    process::Command,
    sync::atomic::{AtomicU64, Ordering},
};
struct Temp(PathBuf);
impl Temp {
    fn new() -> Self {
        static NEXT: AtomicU64 = AtomicU64::new(0);
        let path = std::env::temp_dir().join(format!(
            "potassium-legacy-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&path).unwrap();
        Self(path)
    }
}
impl Drop for Temp {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}
fn record(name: &str, source: &str) -> serde_json::Value {
    json!({"name":name,"className":"ModuleScript","robloxPath":format!("ReplicatedStorage.{name}"),"pathSegments":["ReplicatedStorage",name],"bytecodeHash":name,"sourceFile":source,"status":"decompiled"})
}
#[cfg(windows)]
#[test]
fn legacy_io_failure_keeps_empty_destination_and_removes_partial_owned_staging() {
    use std::os::windows::fs::OpenOptionsExt;
    let temp = Temp::new();
    let input = temp.0.join("manifest.json");
    let output = temp.0.join("project");
    fs::create_dir(&output).unwrap();
    fs::write(temp.0.join("bad-source"), b"return 2").unwrap();
    fs::write(temp.0.join("good.luau"), b"return 42").unwrap();
    let _locked_source = fs::OpenOptions::new()
        .read(true)
        .share_mode(0)
        .open(temp.0.join("bad-source"))
        .unwrap();
    fs::write(&input, serde_json::to_vec(&json!({"schemaVersion":1,"placeId":1,"scripts":[record("Good", "good.luau"),record("Bad", "bad-source")]})).unwrap()).unwrap();
    let result = Command::new(env!("CARGO_BIN_EXE_manifest_to_rojo"))
        .arg(input)
        .arg(&output)
        .output()
        .unwrap();
    assert!(!result.status.success());
    assert_eq!(fs::read_dir(output).unwrap().count(), 0);
    assert!(!fs::read_dir(&temp.0).unwrap().flatten().any(|entry| {
        entry
            .file_name()
            .to_string_lossy()
            .starts_with(".potassium-stage-")
    }));
    assert_eq!(fs::read(temp.0.join("good.luau")).unwrap(), b"return 42");
}
#[test]
fn legacy_success_publishes_complete_project_and_prints_final_destination() {
    let temp = Temp::new();
    let input = temp.0.join("manifest.json");
    let output = temp.0.join("project");
    fs::write(temp.0.join("good.luau"), b"return 42").unwrap();
    fs::write(
        &input,
        serde_json::to_vec(
            &json!({"schemaVersion":1,"placeId":1,"scripts":[record("Good", "good.luau")]}),
        )
        .unwrap(),
    )
    .unwrap();
    let result = Command::new(env!("CARGO_BIN_EXE_manifest_to_rojo"))
        .arg(input)
        .arg(&output)
        .output()
        .unwrap();
    assert!(
        result.status.success(),
        "{}",
        String::from_utf8_lossy(&result.stderr)
    );
    assert!(output.join("default.project.json").is_file());
    assert!(output.join("studio-import-manifest.json").is_file());
    assert!(String::from_utf8_lossy(&result.stdout).contains(&output.display().to_string()));
    assert!(!fs::read_dir(&temp.0).unwrap().flatten().any(|entry| {
        entry
            .file_name()
            .to_string_lossy()
            .starts_with(".potassium-stage-")
    }));
}
