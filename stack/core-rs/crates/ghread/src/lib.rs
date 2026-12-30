// ghread: her read-only view of code history.
// When she wonders what he has been working on, or what changed in some open-source project, she looks it up herself:
// - public GitHub repos: repo facts, commit lists, one commit, README and files (GET on api.github.com, no token);
// - repos on this computer: `git log` and `git show`, only the ones given with `--repos`.
// What is blocked and why is in `guard.rs`. One answer holds at most MAX_CHARS characters; a longer one ends with
// the `start` to ask for next, so she can read to the end.
// The answers are byte for byte those of the Python program this replaced, down to the names of Python exceptions
// in "現在看不到（…）"; only `git_show` says more, namely what was changed. `tests/compare.py` and
// `tests/golden.rs` keep it that way.

mod github;
mod guard;
mod local;
pub mod net;

use guardlog::GuardLog;
use mcpio::{Answer, Tools};
use pytext::{IntError, PyInt};
use serde_json::{Map, Value};
use std::path::PathBuf;

/// The tool definitions; Python code that needs their names reads the same file.
const TOOLS: &str = include_str!("../tools.json");
const MAX_CHARS: usize = 20_000; // as much as one page of webread

/// Why a tool did not answer.
#[derive(Debug, PartialEq, Eq)]
pub enum Failure {
    /// A guard said no: the rule, and what she is told.
    Blocked(&'static str, &'static str),
    /// Something else went wrong, by the name of the exception Python raised.
    Raised(&'static str),
}

type Args = Map<String, Value>;

pub struct Ghread {
    repos: Vec<PathBuf>,
    log: GuardLog,
    web: Box<dyn net::Fetch>,
    tools: Value,
}

impl Ghread {
    /// `repos` are the folders she may look at, separated by `;`.
    pub fn new(repos: &str, log: GuardLog, web: Box<dyn net::Fetch>) -> Self {
        let tools = pytext::loads(TOOLS).expect("tools.json is valid");
        Ghread { repos: local::roots(repos), log, web, tools }
    }
}

impl Tools for Ghread {
    const NAME: &'static str = "ghread";

    fn list(&self) -> &Value {
        &self.tools
    }

    fn has(&self, name: &str) -> bool {
        matches!(name, "gh_repo" | "gh_commits" | "gh_commit" | "gh_file" | "git_log" | "git_show")
    }

    fn call(&self, name: &str, args: &Args) -> Answer {
        let said = match name {
            "gh_repo" => self.gh_repo(args),
            "gh_commits" => self.gh_commits(args),
            "gh_commit" => self.gh_commit(args),
            "gh_file" => self.gh_file(args),
            "git_log" => self.git_log(args),
            "git_show" => self.git_show(args),
            other => unreachable!("has() does not know {other}"),
        };
        match said {
            Ok(text) => Answer { text, is_error: false },
            Err(Failure::Blocked(rule, why)) => Answer { text: format!("沒讀：{why}（{rule}）"), is_error: true },
            Err(Failure::Raised(exception)) => {
                self.log.warn(&format!("{name} failed ({exception})"));
                Answer { text: format!("現在看不到（{exception}）。"), is_error: true }
            }
        }
    }
}

/// `args.get(key)`
fn arg<'a>(args: &'a Args, key: &str) -> &'a Value {
    args.get(key).unwrap_or(&Value::Null)
}

/// `str(value or "")`
fn text_or_empty(value: &Value) -> String {
    if pytext::is_empty(value) { String::new() } else { pytext::str_of(value) }
}

/// `int(args.get(key) or missing)`, and `unusable` when that is not a number.
fn number_arg(args: &Args, key: &str, missing: u32, unusable: u32) -> Result<PyInt, Failure> {
    let value = arg(args, key);
    if pytext::is_empty(value) {
        return Ok(missing.into());
    }
    match pytext::int_of(value) {
        Ok(n) => Ok(n),
        Err(IntError::NotANumber) => Ok(unusable.into()),
        Err(IntError::Overflow) => Err(Failure::Raised("OverflowError")),
    }
}

/// The page of `text` that the `start` argument asks for.
fn page(text: &str, args: &Args) -> Result<String, Failure> {
    let start = number_arg(args, "start", 0, 0)?.clamp(0, u64::from(u32::MAX));
    Ok(pytext::clip(text, start as usize, MAX_CHARS))
}
