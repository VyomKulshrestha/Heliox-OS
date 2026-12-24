//! A PDF is read in a process of its own.
//!
//! The PDF library can end the process it runs in (a stack that overflows cannot be caught), so the app starts its own
//! program again with READ_PDF and the file's path, and takes the text from that process's standard output. main calls
//! `serve_if_this_is_the_reader` before anything else, so that process opens no window, takes no lock, starts no
//! daemon and reads no settings: it reads one file, writes one answer and ends.
//!
//! It is started with ONLY_READER in its environment. With that set the program reads a PDF or ends with an error,
//! whatever its arguments are: it never becomes the app. Without it READ_PDF ends with an error too, so neither a file,
//! a link nor a second launch, which bring arguments and no environment of their own, can ask for a PDF to be read.
//!
//! What it is given: no standard input, no standard error, the names in KEPT from the environment, and only the file
//! handles the app marked to be passed on (Rust marks none). It is ended after DEADLINE, and ends itself then if the
//! app is no longer there to do it.
//!
//! The answer is a body, its length in four bytes, and one byte that says what it is: 0 for text, else a place in
//! KINDS, with the reason as the body. It is read from the end, because the library writes notes of its own to
//! standard output first.

use crate::commands::{problem, too_large, FileProblem, ProblemKind, MAX_TEXT_BYTES};
use std::ffi::OsString;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::mpsc;
use std::time::{Duration, Instant};

const READ_PDF: &str = "--heliox-read-pdf";

/// Set, to anything, in the environment of a process that may only be the reader.
const ONLY_READER: &str = "HELIOX_PDF_CHILD_ONLY";

/// How long one PDF may take. A 48 MB file with 480,000 letters of text, near both limits, takes under 4 seconds in an
/// unoptimised build on a laptop.
const DEADLINE: Duration = Duration::from_secs(30);

/// The stack the PDF is read on: what the library's own nesting limit is tested with.
const STACK_BYTES: usize = 64 * 1024 * 1024;

/// The most read from the process: the text limit, and room for the library's notes.
const MAX_OUTPUT_BYTES: usize = MAX_TEXT_BYTES + 64 * 1024;

const KINDS: [ProblemKind; 4] = [
    ProblemKind::TooLarge,
    ProblemKind::Locked,
    ProblemKind::Damaged,
    ProblemKind::Unreadable,
];

/// What the system needs to load the program: its own folder and the library search path on Windows, the AppImage's
/// libraries on Linux, nothing on macOS.
#[cfg(target_os = "windows")]
const KEPT: &[&str] = &["SystemRoot", "PATH"];
#[cfg(target_os = "macos")]
const KEPT: &[&str] = &[];
#[cfg(not(any(target_os = "windows", target_os = "macos")))]
const KEPT: &[&str] = &["LD_LIBRARY_PATH"];

/// The first line of main. It returns only when this process is the app.
pub(crate) fn serve_if_this_is_the_reader() {
    if is_the_reader(std::env::args_os(), std::env::var_os(ONLY_READER)) {
        serve(std::env::args_os());
    }
}

/// Whether this process may only read a PDF or end: either sign of it is enough.
fn is_the_reader(
    arguments: impl IntoIterator<Item = OsString>,
    only_reader: Option<OsString>,
) -> bool {
    only_reader.is_some()
        || arguments
            .into_iter()
            .nth(1)
            .is_some_and(|it| it == READ_PDF)
}

/// The PDF to read: ONLY_READER is set, READ_PDF is the first argument and one path follows it.
fn asked_for(
    arguments: impl IntoIterator<Item = OsString>,
    only_reader: Option<OsString>,
) -> Option<PathBuf> {
    only_reader?;
    let mut arguments = arguments.into_iter().skip(1);
    match (arguments.next(), arguments.next(), arguments.next()) {
        (Some(flag), Some(path), None) if flag == READ_PDF => Some(path.into()),
        _ => None,
    }
}

/// Read the PDF the arguments name, or say that they name none, and end this process.
fn serve(arguments: impl IntoIterator<Item = OsString>) -> ! {
    match asked_for(arguments, std::env::var_os(ONLY_READER)) {
        Some(path) => answer(path),
        None => {
            eprintln!("[Heliox OS] Started to read a PDF, without one PDF to read");
            std::process::exit(2)
        }
    }
}

/// Read the PDF, write the answer and end this process.
fn answer(path: PathBuf) -> ! {
    leave_no_crash_report();
    let (sender, answer) = mpsc::channel();
    let reading = std::thread::Builder::new()
        .stack_size(STACK_BYTES)
        .spawn(move || sender.send(read(&path)));
    let outcome = match (reading, answer.recv_timeout(DEADLINE)) {
        (Ok(_), Ok(outcome)) => outcome,
        (Ok(_), Err(mpsc::RecvTimeoutError::Timeout)) => std::process::exit(1),
        _ => Err(problem(
            ProblemKind::Damaged,
            "The PDF library panicked on this file",
        )),
    };
    let mut output = std::io::stdout().lock();
    let written = output
        .write_all(&pack(&outcome))
        .and_then(|()| output.flush());
    std::process::exit(if written.is_ok() { 0 } else { 1 })
}

/// A crash here is expected of some files, and a report of it would hold parts of the person's document.
fn leave_no_crash_report() {
    #[cfg(target_os = "windows")]
    {
        #[link(name = "kernel32")]
        extern "system" {
            fn SetErrorMode(mode: u32) -> u32;
        }
        // SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX
        // SAFETY: takes a number and changes only this process's error mode.
        unsafe { SetErrorMode(0x0001 | 0x0002 | 0x8000) };
    }
    #[cfg(unix)]
    {
        let none = libc::rlimit {
            rlim_cur: 0,
            rlim_max: 0,
        };
        // SAFETY: `none` outlives the call, which changes only this process's limit.
        unsafe { libc::setrlimit(libc::RLIMIT_CORE, &none) };
    }
    #[cfg(target_os = "linux")]
    // SAFETY: takes numbers and changes only whether this process may be dumped.
    unsafe {
        libc::prctl(libc::PR_SET_DUMPABLE, 0, 0, 0, 0)
    };
}

fn read(path: &Path) -> Result<String, FileProblem> {
    std::fs::File::open(path).map_err(|error| problem(ProblemKind::Unreadable, error))?;
    let text = pdf_extract::extract_text(path).map_err(pdf_problem)?;
    if text.len() > MAX_TEXT_BYTES {
        return Err(too_large());
    }
    Ok(text)
}

fn pdf_problem(error: pdf_extract::OutputError) -> FileProblem {
    use pdf_extract::{Error, OutputError};
    let kind = match error {
        OutputError::PdfError(Error::Decryption(_)) => ProblemKind::Locked,
        _ => ProblemKind::Damaged,
    };
    problem(kind, format!("Failed to parse PDF: {}", error))
}

fn pack(outcome: &Result<String, FileProblem>) -> Vec<u8> {
    let (body, code) = match outcome {
        Ok(text) => (text, 0),
        Err(FileProblem { kind, detail }) => {
            let place = KINDS.iter().position(|known| known == kind);
            (detail, place.map_or(u8::MAX, |place| place as u8 + 1))
        }
    };
    let mut bytes = body.as_bytes().to_vec();
    bytes.extend((body.len() as u32).to_le_bytes());
    bytes.push(code);
    bytes
}

fn unpack(bytes: &[u8]) -> Option<Result<String, FileProblem>> {
    let (rest, code) = bytes.split_at_checked(bytes.len().checked_sub(1)?)?;
    let (rest, length) = rest.split_at_checked(rest.len().checked_sub(4)?)?;
    let length = u32::from_le_bytes(length.try_into().ok()?) as usize;
    let body = std::str::from_utf8(&rest[rest.len().checked_sub(length)?..]).ok()?;
    match code[0] {
        0 => Some(Ok(body.to_string())),
        code => {
            let kind = *KINDS.get(usize::from(code) - 1)?;
            Some(Err(problem(kind, body)))
        }
    }
}

/// The text of a PDF, read by a process of its own.
pub(crate) fn text_of(path: &Path) -> Result<String, FileProblem> {
    let command = command(path).map_err(did_not_start)?;
    answer_of(command, DEADLINE)
}

fn did_not_start(error: std::io::Error) -> FileProblem {
    problem(
        ProblemKind::Unreadable,
        format!("The PDF reader did not start: {error}"),
    )
}

#[cfg(not(test))]
fn command(path: &Path) -> std::io::Result<Command> {
    let mut command = Command::new(program()?);
    command.arg(READ_PDF).arg(path);
    prepare(&mut command);
    Ok(command)
}

/// Under test this program is the test program, so it is asked for the one test that serves.
#[cfg(test)]
fn command(path: &Path) -> std::io::Result<Command> {
    tests::child("read", path.as_os_str())
}

/// This program. In an AppImage that is the program inside it, already mounted, not the AppImage's launcher. Linux
/// opens it through /proc, which still finds it after a package update has replaced the file.
fn program() -> std::io::Result<PathBuf> {
    let itself = Path::new("/proc/self/exe");
    if cfg!(target_os = "linux") && itself.exists() {
        return Ok(itself.to_path_buf());
    }
    std::env::current_exe()
}

fn prepare(command: &mut Command) {
    command
        .env_clear()
        .env(ONLY_READER, "1")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    for name in KEPT {
        if let Some(value) = std::env::var_os(name) {
            command.env(name, value);
        }
    }
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x08000000); // CREATE_NO_WINDOW
    }
}

/// Ended and waited for when it goes out of scope, however the reading went.
struct Reader(std::process::Child);

impl Drop for Reader {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn answer_of(mut command: Command, limit: Duration) -> Result<String, FileProblem> {
    let started = Instant::now();
    let too_slow = || {
        problem(
            ProblemKind::TooSlow,
            format!("The PDF reader was ended after {limit:?}"),
        )
    };
    let damaged = |detail: String| problem(ProblemKind::Damaged, detail);

    let mut reader = Reader(command.spawn().map_err(did_not_start)?);
    let output = reader.0.stdout.take();
    let (sender, received) = mpsc::channel();
    std::thread::spawn(move || {
        let mut bytes = Vec::new();
        let read = output.map_or(Ok(0), |output| {
            output
                .take(MAX_OUTPUT_BYTES as u64 + 1)
                .read_to_end(&mut bytes)
        });
        let _ = sender.send(read.map(|_| bytes));
    });
    let bytes = received
        .recv_timeout(limit)
        .map_err(|_| too_slow())?
        .map_err(|error| damaged(format!("The PDF reader's answer: {error}")))?;
    if bytes.len() > MAX_OUTPUT_BYTES {
        return Err(too_large());
    }
    let status = loop {
        match reader.0.try_wait() {
            Ok(Some(status)) => break status,
            Ok(None) if started.elapsed() < limit => {
                std::thread::sleep(Duration::from_millis(5));
            }
            Ok(None) => return Err(too_slow()),
            Err(error) => return Err(damaged(format!("The PDF reader's end: {error}"))),
        }
    };
    if !status.success() {
        return Err(damaged(format!("The PDF reader ended with {status}")));
    }
    unpack(&bytes).unwrap_or_else(|| Err(damaged("The PDF reader gave no answer".into())))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::ffi::OsStr;

    const MODE: &str = "HELIOX_TEST_PDF_READER";
    const VALUE: &str = "HELIOX_TEST_PDF_READER_VALUE";

    /// This test program again, running only `the_child` in the given mode.
    pub(super) fn child(mode: &str, value: &OsStr) -> std::io::Result<Command> {
        let mut command = Command::new(program()?);
        command.args(["--exact", "pdf_reader::tests::the_child", "--nocapture"]);
        prepare(&mut command);
        command.env(MODE, mode).env(VALUE, value);
        Ok(command)
    }

    /// Not a test by itself: what the other tests start. In the suite MODE is not set and it does nothing.
    #[test]
    fn the_child() {
        let Ok(mode) = std::env::var(MODE) else {
            return;
        };
        let say = |outcome| {
            let mut output = std::io::stdout().lock();
            output.write_all(&pack(&outcome)).unwrap();
            output.flush().unwrap();
            std::process::exit(0)
        };
        match mode.as_str() {
            "read" => {
                let path = std::env::var_os(VALUE).unwrap();
                serve(["heliox".into(), READ_PDF.into(), path])
            }
            "hang" => std::thread::sleep(Duration::from_secs(120)),
            "flood" => {
                let mut output = std::io::stdout().lock();
                while output.write_all(&[b'a'; 4096]).is_ok() {}
                std::process::exit(0)
            }
            "fail" => std::process::exit(3),
            "silent" => std::process::exit(0),
            "environment" => say(Ok(std::env::vars_os()
                .map(|(name, _)| name.to_string_lossy().into_owned())
                .collect::<Vec<_>>()
                .join("\n"))),
            other => panic!("no such mode: {other}"),
        }
    }

    fn answer_to(mode: &str, limit: Duration) -> Result<String, FileProblem> {
        answer_of(child(mode, OsStr::new("")).unwrap(), limit)
    }

    fn fixture(name: &str) -> PathBuf {
        Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("tests/fixtures")
            .join(name)
    }

    /// Reading either file overflows the stack, whatever its size.
    #[test]
    fn a_pdf_that_ends_its_reader_is_damaged_and_the_next_one_is_read() {
        for name in ["draws_itself.pdf", "its_own_parent.pdf"] {
            let error = text_of(&fixture(name)).unwrap_err();
            assert_eq!(error.kind, ProblemKind::Damaged, "{name}: {error:?}");
            assert!(error.detail.contains("ended with"), "{name}: {error:?}");
            let text = text_of(&fixture("two_pages.pdf")).unwrap();
            assert!(text.contains("Heliox reads this sentence."), "{text}");
        }
    }

    #[test]
    fn a_reader_that_does_not_answer_is_ended_at_the_deadline() {
        let started = Instant::now();
        let error = answer_to("hang", Duration::from_millis(200)).unwrap_err();
        assert_eq!(error.kind, ProblemKind::TooSlow, "{error:?}");
        // It was waited for, and it would have slept for two minutes.
        assert!(started.elapsed() < Duration::from_secs(60));
    }

    #[test]
    fn a_reader_that_never_stops_writing_is_cut_off() {
        let error = answer_to("flood", DEADLINE).unwrap_err();
        assert_eq!(error.kind, ProblemKind::TooLarge, "{error:?}");
    }

    #[test]
    fn a_reader_that_fails_or_says_nothing_is_a_damaged_file() {
        for mode in ["fail", "silent"] {
            let error = answer_to(mode, DEADLINE).unwrap_err();
            assert_eq!(error.kind, ProblemKind::Damaged, "{mode}: {error:?}");
        }
    }

    #[test]
    fn the_reader_gets_no_more_of_the_environment_than_it_needs() {
        let names = answer_to("environment", DEADLINE).unwrap();
        for name in names.lines() {
            let known = KEPT.iter().any(|kept| kept.eq_ignore_ascii_case(name))
                || [ONLY_READER, MODE, VALUE].contains(&name)
                || name.starts_with("__CF"); // macOS adds this to every process
            assert!(known, "{name}");
        }
        assert!(names.lines().any(|name| name == ONLY_READER));
    }

    #[test]
    fn an_answer_is_read_from_its_end() {
        let mut bytes = b"a note of the library's\n".to_vec();
        bytes.extend(pack(&Ok("Grüße".into())));
        assert_eq!(unpack(&bytes).unwrap().unwrap(), "Grüße");
        for kind in KINDS {
            let error = unpack(&pack(&Err(problem(kind, "why"))))
                .unwrap()
                .unwrap_err();
            assert_eq!((error.kind, error.detail.as_str()), (kind, "why"));
        }
        // Too short, a length past the start, an unknown code, not text.
        for bytes in [
            &b""[..],
            b"\0\0\0\0",
            b"\x05\0\0\0\0",
            b"\0\0\0\0\x09",
            b"\xff\x01\0\0\0\0",
        ] {
            assert!(unpack(bytes).is_none(), "{bytes:?}");
        }
    }

    /// With the marker the program is the reader or ends, never the app; so it is with the flag and no marker.
    #[test]
    fn the_reader_needs_the_marker_and_the_flag_first_and_one_path_after_it() {
        let words = |arguments: &[&str]| arguments.iter().map(OsString::from).collect::<Vec<_>>();
        let marker = || Some(OsString::from("1"));
        let asked = |arguments: &[&str]| {
            assert!(is_the_reader(words(arguments), marker()), "{arguments:?}");
            asked_for(words(arguments), marker())
        };
        let whole = words(&["heliox", READ_PDF, "/a.pdf"]);
        assert!(is_the_reader(whole.clone(), None));
        assert_eq!(asked_for(whole, None), None);
        for app in [
            &["heliox"][..],
            &["heliox", "/a.pdf"],
            &["heliox", "/a.pdf", READ_PDF],
            &[],
        ] {
            assert!(!is_the_reader(words(app), None), "{app:?}");
        }
        assert_eq!(
            asked(&["heliox", READ_PDF, "/a.pdf"]),
            Some("/a.pdf".into())
        );
        for arguments in [
            &[][..],
            &["heliox"],
            &["heliox", "/a.pdf"],
            &["heliox", "heliox://open?file=--heliox-read-pdf"],
            &["heliox", READ_PDF],
            &["heliox", "/a.pdf", READ_PDF],
            &["heliox", "/a.pdf", READ_PDF, "/b.pdf"],
            &["heliox", READ_PDF, "/a.pdf", "/b.pdf"],
        ] {
            assert_eq!(asked(arguments), None, "{arguments:?}");
        }
    }

    /// Nothing of the app runs before the question, so nothing of it runs in the reader.
    #[test]
    fn main_calls_the_reader_before_it_does_anything_else() {
        let main = include_str!("main.rs").replace("\r\n", "\n");
        let body = main.split_once("\nfn main() {\n").unwrap().1;
        let first = body
            .lines()
            .map(str::trim)
            .find(|line| !line.is_empty() && !line.starts_with("//"));
        assert_eq!(first, Some("pdf_reader::serve_if_this_is_the_reader();"));
    }
}
