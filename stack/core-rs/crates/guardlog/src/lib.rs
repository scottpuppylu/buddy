//! Guard events: which rule fired, how often and where. Never what was said.
//!
//! The file is the one `stack/bridge/guard_events.py` writes: one JSON object per line, one file per month, `\r\n`
//! line ends (Python writes it in text mode on Windows).

use chrono::{DateTime, Local};
use serde::Serialize;
use std::fs::{self, OpenOptions};
use std::io::{self, Write};
use std::path::{Path, PathBuf};

enum Place {
    Nowhere,
    File(PathBuf),
    /// One file per month in this folder.
    Monthly(PathBuf),
}

/// Where events go. A failed write never stops the caller: the block itself must still happen.
pub struct GuardLog {
    program: &'static str,
    place: Place,
}

#[derive(Serialize)]
struct Event<'a> {
    ts: String,
    rule: &'a str,
    #[serde(rename = "type")]
    kind: &'a str,
    action: &'a str,
    #[serde(rename = "where")]
    program: &'a str,
    count: u32,
}

impl GuardLog {
    /// `custom` is the environment variable GUARD_EVENTS_LOG: a file, or `off`. Without it events go to the monthly
    /// file under `root`, and without a root nothing is written, so tests and runs by hand never reach the real file.
    pub fn new(program: &'static str, custom: Option<&str>, root: Option<&Path>) -> Self {
        let place = match (custom.filter(|c| !c.is_empty()), root) {
            (Some(custom), _) if custom.to_lowercase() == "off" => Place::Nowhere,
            (Some(custom), _) => Place::File(custom.into()),
            (None, Some(root)) => Place::Monthly(root.join("runtime").join("guard-events")),
            (None, None) => Place::Nowhere,
        };
        GuardLog { program, place }
    }

    /// Records that `rule` blocked something once.
    pub fn block(&self, rule: &str, kind: &str) {
        let now = Local::now();
        self.stderr(
            now,
            "INFO",
            &format!("guard-event rule={rule} type={kind} action=block where={} count=1", self.program),
        );
        let file = match &self.place {
            Place::Nowhere => return,
            Place::File(path) => path.clone(),
            Place::Monthly(folder) => folder.join(now.format("events-%Y%m.jsonl").to_string()),
        };
        let event = Event {
            ts: now.format("%Y-%m-%dT%H:%M:%S").to_string(),
            rule,
            kind,
            action: "block",
            program: self.program,
            count: 1,
        };
        if append(&file, &(pytext::dumps(&event) + "\r\n")).is_err() {
            self.stderr(now, "INFO", "guard-event not recorded");
        }
    }

    /// One line on stderr, for the log of whoever started this program.
    pub fn warn(&self, message: &str) {
        self.stderr(Local::now(), "WARNING", message);
    }

    fn stderr(&self, now: DateTime<Local>, level: &str, message: &str) {
        let time = now.format("%Y-%m-%d %H:%M:%S,%3f");
        let _ = writeln!(io::stderr(), "{time} {} {level} {message}", self.program); // stderr may be closed
    }
}

/// The whole line in one write, so that lines of several programs do not mix.
fn append(file: &Path, line: &str) -> io::Result<()> {
    if let Some(folder) = file.parent() {
        fs::create_dir_all(folder)?;
    }
    OpenOptions::new().create(true).append(true).open(file)?.write_all(line.as_bytes())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn files(folder: &Path) -> Vec<PathBuf> {
        fs::read_dir(folder).map_or(vec![], |all| all.map(|f| f.unwrap().path()).collect())
    }

    #[test]
    fn monthly_file_under_the_root() {
        let root = tempfile::tempdir().unwrap();
        let log = GuardLog::new("demo", None, Some(root.path()));
        log.block("DENY_PATH", "path");
        log.block("GIT_REV", "rev");
        let found = files(&root.path().join("runtime/guard-events"));
        assert_eq!(found.len(), 1);
        let name = found[0].file_name().unwrap().to_str().unwrap().to_string();
        assert_eq!(name, Local::now().format("events-%Y%m.jsonl").to_string());
        let text = fs::read_to_string(&found[0]).unwrap();
        let lines: Vec<&str> = text.split_terminator("\r\n").collect();
        assert_eq!(lines.len(), 2);
        assert_eq!(lines[0].len(), lines[0].trim().len());
        assert!(
            lines[0]
                .ends_with(r#""rule": "DENY_PATH", "type": "path", "action": "block", "where": "demo", "count": 1}"#)
        );
    }

    #[test]
    fn nothing_is_written_without_a_place() {
        let root = tempfile::tempdir().unwrap();
        for (custom, base) in
            [(Some("off"), Some(root.path())), (Some("OFF"), Some(root.path())), (None, None), (Some(""), None)]
        {
            GuardLog::new("demo", custom, base).block("DENY_PATH", "path");
        }
        assert!(files(root.path()).is_empty());
    }

    #[test]
    fn the_variable_wins_over_the_root_and_a_failed_write_is_harmless() {
        let root = tempfile::tempdir().unwrap();
        let own = root.path().join("sub").join("mine.jsonl");
        GuardLog::new("demo", own.to_str(), Some(root.path())).block("GH_NAME", "repo");
        assert!(own.is_file());
        assert!(!root.path().join("runtime").exists());
        GuardLog::new("demo", root.path().to_str(), None).block("GH_NAME", "repo"); // a folder cannot be appended to
    }
}
