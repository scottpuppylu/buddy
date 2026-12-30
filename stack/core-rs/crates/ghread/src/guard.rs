// The hard blocks.
// - GH_HOST: only api.github.com and raw.githubusercontent.com over https. This tool looks at public code; it must
//   not become a reader for any address (that is webread's job).
// - GH_NAME: a repo looks like owner/name, so an argument cannot spell another API path.
// - GH_PATH: no `..`, no absolute path.
// - GIT_REPO: only the listed repos, so git cannot be used to look into other folders.
// - GIT_REV: no leading `-` (options such as --output=) and no `rev:path` (reading files).
// - GIT_DAY: a day is YYYY-MM-DD, for the same reason.
// - DENY_PATH: runtime/private, .env (also .env.local, not .env.example / .sample / .template), line.clixml and the
//   phone app's keys. File names and path parts are compared, not loose text: docs/env.md and token-notes are fine.

use crate::Failure;
use guardlog::GuardLog;
use pytext::url::urlsplit;
use regex::Regex;
use std::sync::LazyLock;

const ALLOWED_HOSTS: [&str; 2] = ["api.github.com", "raw.githubusercontent.com"];
const SECRET_FILES: [&str; 3] = ["line.clixml", "app1-devices.json", "app1-devices.tmp"];
const ENV_EXAMPLES: [&str; 3] = [".env.example", ".env.sample", ".env.template"];
const MAX_PATH_CHARS: usize = 300;

macro_rules! pattern {
    ($text:expr) => {
        LazyLock::new(|| Regex::new($text).expect("the pattern is valid"))
    };
}

static REPO: LazyLock<Regex> = pattern!(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$");
static REV: LazyLock<Regex> = pattern!(r"^[0-9A-Za-z._/~^-]{1,80}$");
static DAY: LazyLock<Regex> = pattern!(r"^\d{4}-\d{2}-\d{2}$");
static PATH: LazyLock<Regex> = pattern!(r#"^[^\x00-\x1f:*?"<>|]+$"#);

/// Records the block and says no.
pub fn block(log: &GuardLog, rule: &'static str, kind: &str, said: &'static str) -> Failure {
    log.warn(&format!("ghread block rule={rule} kind={kind}"));
    log.block(rule, kind);
    Failure::Blocked(rule, said)
}

pub fn is_denied(path: &str) -> bool {
    let parts: Vec<String> =
        path.split(['\\', '/']).map(str::to_lowercase).filter(|p| !p.is_empty() && p != ".").collect();
    if parts.windows(2).any(|pair| pair[0] == "runtime" && pair[1] == "private") {
        return true;
    }
    let name = parts.last().map_or("", String::as_str);
    SECRET_FILES.contains(&name) || name == ".env" || (name.starts_with(".env.") && !ENV_EXAMPLES.contains(&name))
}

/// Blocks private data and key files.
pub fn check_denied(log: &GuardLog, path: &str) -> Result<(), Failure> {
    if is_denied(path) {
        return Err(block(log, "DENY_PATH", "path", "這個路徑是私密資料或金鑰檔，不讀"));
    }
    Ok(())
}

/// A path inside a repo, with `/`; empty when none was given.
pub fn check_path(log: &GuardLog, path: &str) -> Result<String, Failure> {
    let path = pytext::strip(path);
    if path.is_empty() {
        return Ok(String::new());
    }
    let valid = PATH.is_match(path) && path.chars().count() <= MAX_PATH_CHARS;
    let slashed = path.replace('\\', "/");
    if !valid || slashed.starts_with('/') || slashed.split('/').any(|part| part == "..") {
        return Err(block(log, "GH_PATH", "path", "路徑格式不對（不能有 .. 或絕對路徑）"));
    }
    check_denied(log, path)?;
    Ok(slashed)
}

/// owner/name, also when given as a github.com address.
pub fn check_repo(log: &GuardLog, repo: &str) -> Result<String, Failure> {
    let slashes = |text: &str| text.trim_matches('/').to_string();
    let mut repo = slashes(pytext::strip(repo));
    let lower = repo.to_lowercase();
    if ["https://github.com/", "http://github.com/", "github.com/"].iter().any(|start| lower.starts_with(start)) {
        // The host is found in any case but cut off in lower case only, so https://GitHub.com/a/b fails like this.
        let (_, rest) = repo.split_once("github.com/").ok_or(Failure::Raised("IndexError"))?;
        repo = slashes(rest).split('/').take(2).collect::<Vec<_>>().join("/");
    }
    let repo = repo.strip_suffix(".git").unwrap_or(&repo);
    if !REPO.is_match(repo) {
        return Err(block(log, "GH_NAME", "repo", "repo 要寫成 owner/name"));
    }
    Ok(repo.to_string())
}

/// A commit, branch or something like HEAD~3.
pub fn check_rev(log: &GuardLog, rev: &str) -> Result<String, Failure> {
    let rev = pytext::strip(rev);
    if !REV.is_match(rev) || rev.starts_with('-') {
        return Err(block(log, "GIT_REV", "rev", "版本號格式不對"));
    }
    Ok(rev.to_string())
}

/// YYYY-MM-DD; empty means no limit.
pub fn check_day(log: &GuardLog, day: &str) -> Result<String, Failure> {
    let day = pytext::strip(day);
    // The second test keeps out digits that only newer Unicode versions know.
    if !day.is_empty() && !(DAY.is_match(day) && day.chars().all(|c| c == '-' || pytext::is_digit(c))) {
        return Err(block(log, "GIT_DAY", "day", "日期要寫成 YYYY-MM-DD"));
    }
    Ok(day.to_string())
}

/// Only GitHub's two public hosts, over https on the usual port.
pub fn check_url(log: &GuardLog, url: &str) -> Result<(), Failure> {
    let invalid = |_| Failure::Raised("ValueError");
    let parts = urlsplit(url).map_err(invalid)?;
    if parts.scheme != "https"
        || !ALLOWED_HOSTS.contains(&parts.hostname().as_str())
        || !matches!(parts.port().map_err(invalid)?, None | Some(443))
    {
        return Err(block(log, "GH_HOST", "url", "只看 GitHub 公開資料（api.github.com、raw.githubusercontent.com）"));
    }
    Ok(())
}
