//! The app's own program, started as it starts itself to read a PDF (src/pdf_reader.rs).
//!
//! No test here may ever open Heliox. The program is started only by `reader`, with three protections that do not
//! depend on each other: HELIOX_PDF_CHILD_ONLY, with which it reads a PDF or ends; scratch folders for every place the
//! environment can move; and only under GitHub Actions, because on Windows the home folder comes from the system and
//! the environment cannot move it. A program that is still there after LIMIT is ended.

use std::path::{Path, PathBuf};
use std::process::{Command, ExitStatus, Stdio};
use std::time::{Duration, Instant};

/// The program ends in well under a second; a busy runner may take longer to load it.
const LIMIT: Duration = Duration::from_secs(20);

/// Every variable the app or its web view finds a folder by.
const FOLDERS: [&str; 10] = [
    "HOME",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_STATE_HOME",
    "XDG_CACHE_HOME",
    "XDG_RUNTIME_DIR",
    "WEBVIEW2_USER_DATA_FOLDER",
];

struct Ended {
    status: ExitStatus,
    output: Vec<u8>,
    said: String,
    files_left: usize,
}

fn fixture(name: &str) -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures")
        .join(name)
}

/// The program with these arguments, or None outside GitHub Actions.
fn reader(name: &str, arguments: &[&Path]) -> Option<Ended> {
    if std::env::var("GITHUB_ACTIONS").as_deref() != Ok("true") {
        println!("skipped: runs only under GitHub Actions");
        return None;
    }
    let scratch = std::env::temp_dir().join(format!("heliox-reader-{name}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&scratch);
    std::fs::create_dir_all(&scratch).unwrap();
    let mut command = Command::new(env!("CARGO_BIN_EXE_heliox-os"));
    command
        .args(arguments)
        .env("HELIOX_PDF_CHILD_ONLY", "1")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    for folder in FOLDERS {
        command.env(folder, &scratch);
    }
    let mut child = command.spawn().unwrap();
    let started = Instant::now();
    while child.try_wait().unwrap().is_none() {
        if started.elapsed() > LIMIT {
            child.kill().unwrap();
            child.wait().unwrap();
            panic!("the program was still running after {LIMIT:?}");
        }
        std::thread::sleep(Duration::from_millis(20));
    }
    let ended = child.wait_with_output().unwrap();
    let files_left = std::fs::read_dir(&scratch).unwrap().count();
    std::fs::remove_dir_all(&scratch).unwrap();
    Some(Ended {
        status: ended.status,
        output: ended.stdout,
        said: String::from_utf8_lossy(&ended.stderr).into_owned(),
        files_left,
    })
}

#[test]
fn with_the_marker_the_program_reads_a_pdf_or_ends_and_is_never_the_app() {
    let pdf = fixture("two_pages.pdf");
    let flag = Path::new("--heliox-read-pdf");
    for (name, arguments) in [
        ("none", &[][..]),
        ("file", &[pdf.as_path()]),
        ("no-file", &[flag]),
        ("other-flag", &[Path::new("--read-pdf"), pdf.as_path()]),
    ] {
        let Some(ended) = reader(name, arguments) else {
            return;
        };
        assert_eq!(ended.status.code(), Some(2), "{name}: {}", ended.said);
        assert_eq!(ended.said.lines().count(), 1, "{name}: {}", ended.said);
        assert!(ended.output.is_empty(), "{name}");
        assert_eq!(ended.files_left, 0, "{name}");
    }
}

#[test]
fn the_program_reads_one_pdf_and_ends() {
    let pdf = fixture("two_pages.pdf");
    let Some(ended) = reader("reads", &[Path::new("--heliox-read-pdf"), &pdf]) else {
        return;
    };
    assert!(ended.status.success(), "{:?}: {}", ended.status, ended.said);
    let answer = String::from_utf8_lossy(&ended.output);
    assert!(answer.contains("Heliox reads this sentence."), "{answer}");
    assert_eq!(ended.output.last(), Some(&0), "the answer is text");
    assert_eq!(ended.files_left, 0);
}

#[test]
fn a_pdf_that_overflows_the_stack_ends_that_process_without_an_answer() {
    let pdf = fixture("draws_itself.pdf");
    let Some(ended) = reader("overflows", &[Path::new("--heliox-read-pdf"), &pdf]) else {
        return;
    };
    assert!(!ended.status.success(), "{:?}", ended.status);
    assert_eq!(ended.files_left, 0);
}
