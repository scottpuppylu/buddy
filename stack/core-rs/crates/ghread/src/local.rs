//! The git history of the repos on this computer: `git log` and `git show`, nothing else.

use crate::guard::{block, check_day, check_path, check_rev, is_denied};
use crate::{Args, Failure, Ghread, arg, number_arg, page, text_or_empty};
use pytext::is_empty;
use std::collections::BTreeSet;
use std::io::{self, Read};
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, Instant};
use wait_timeout::ChildExt;

const MAX_LOG: u32 = 1000;
const GIT_TIMEOUT: Duration = Duration::from_secs(20);
const MAX_CHANGES: u64 = 8_000_000; // bytes; as much as is read from GitHub. Longer ones are cut and say so
const MAX_COMMAND: usize = 24_000; // Windows allows a command line of 32,767 characters
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

/// The folders of `--repos` that exist, each once.
pub fn roots(list: &str) -> Vec<PathBuf> {
    let mut roots: Vec<PathBuf> = Vec::new();
    for part in list.split(';').map(pytext::strip).filter(|part| !part.is_empty()) {
        if let Some(root) = resolve(part).filter(|path| path.is_dir())
            && !roots.iter().any(|known| same_path(known, &root))
        {
            roots.push(root);
        }
    }
    roots
}

/// The real path of something that exists; otherwise just an absolute one. A path given in the `\\\\?\\` form keeps it,
/// as in Python, and so never equals one given the usual way.
fn resolve(path: &str) -> Option<PathBuf> {
    let full = Path::new(path).canonicalize().or_else(|_| std::path::absolute(path)).ok()?;
    let text = full.to_str()?;
    if path.replace('/', r"\").starts_with(r"\\?\") {
        return Some(PathBuf::from(if text.starts_with(r"\\?\") { text.to_string() } else { format!(r"\\?\{text}") }));
    }
    Some(match text.strip_prefix(r"\\?\UNC\") {
        Some(share) => PathBuf::from(format!(r"\\{share}")),
        None => PathBuf::from(text.strip_prefix(r"\\?\").unwrap_or(text)),
    })
}

fn same_path(a: &Path, b: &Path) -> bool {
    let lower = |p: &Path| p.to_string_lossy().trim_end_matches('\\').to_lowercase();
    lower(a) == lower(b)
}

impl Ghread {
    /// The listed repo that `repo` means: its folder name or its full path. With one repo the name can be left out.
    fn check_local(&self, repo: &str) -> Result<&Path, Failure> {
        let repo = pytext::strip(repo);
        if repo.is_empty() {
            if let [only] = self.repos.as_slice() {
                return Ok(only);
            }
        } else {
            let (lower, path) = (repo.to_lowercase(), resolve(repo));
            let is_it = |root: &&PathBuf| {
                root.file_name().is_some_and(|name| name.to_string_lossy().to_lowercase() == lower)
                    || path.as_ref().is_some_and(|path| same_path(path, root))
            };
            if let Some(root) = self.repos.iter().find(is_it) {
                return Ok(root);
            }
        }
        Err(block(&self.log, "GIT_REPO", "repo", "這個資料夾不在可以看的 repo 清單裡"))
    }

    pub(crate) fn git_log(&self, args: &Args) -> Result<String, Failure> {
        let root = self.check_local(&text_or_empty(arg(args, "repo")))?;
        // Naming a first day means wanting that whole period, so without n the limit is the highest one.
        let missing = if is_empty(arg(args, "since")) { 20 } else { MAX_LOG };
        let n = number_arg(args, "n", missing, 20)?.clamp(1, MAX_LOG.into());
        let mut command: Vec<String> =
            ["log", "--no-ext-diff", "--date=short", "--format=%h %ad %an: %s", "-n"].map(String::from).into();
        command.push(n.to_string());
        let since = check_day(&self.log, &text_or_empty(arg(args, "since")))?;
        let until = check_day(&self.log, &text_or_empty(arg(args, "until")))?;
        if !since.is_empty() {
            command.push(format!("--since={since} 00:00:00"));
        }
        if !until.is_empty() {
            command.push(format!("--until={until} 23:59:59"));
        }
        let rev = text_or_empty(arg(args, "rev"));
        if !pytext::strip(&rev).is_empty() {
            command.push(check_rev(&self.log, &rev)?);
        }
        let path = check_path(&self.log, &text_or_empty(arg(args, "path")))?;
        command.push("--".to_string());
        if !path.is_empty() {
            command.push(path);
        }

        let mut text = run_git(root, &command, Instant::now() + GIT_TIMEOUT).unwrap_or_else(|said| said);
        if text.is_empty() {
            return Ok("沒有 commit。".to_string());
        }
        if !since.is_empty() {
            // the count is written out, so she does not have to count
            let count = pytext::splitlines(&text).len();
            let (scope, more) = if count as u64 >= n {
                ("這裡", "，只列到上限，更早的把 until 改成最後那筆的日期再叫一次")
            } else {
                ("這段共", "")
            };
            text = format!("（{scope} {count} 筆{more}）\n{text}");
        }
        page(&text, args)
    }

    pub(crate) fn git_show(&self, args: &Args) -> Result<String, Failure> {
        let root = self.check_local(&text_or_empty(arg(args, "repo")))?;
        let mut rev = text_or_empty(arg(args, "rev"));
        if rev.is_empty() {
            rev = "HEAD".to_string();
        }
        let rev = check_rev(&self.log, &rev)?;
        let end = Instant::now() + GIT_TIMEOUT; // for all of it
        if !only_commits(root, &rev, end) {
            return Err(block(&self.log, "GIT_REV", "rev", "這是檔案或資料夾的編號，不是 commit"));
        }
        let command =
            ["-c", "core.quotePath=false", "show", "--no-ext-diff", "--stat", "--format=%H%n%an %ad%n%n%B", &rev, "--"];
        let text = match run_git(root, &command.map(String::from), end) {
            Ok(text) => text + &self.changes(root, &rev, end),
            Err(said) => said,
        };
        page(&text, args)
    }

    // The contents that a commit changed. What DENY_PATH keeps from being read is left out, and so is a file
    // that such a one was renamed to or from, because its lines are the same. When it is not certain what has to be
    // left out, nothing is shown.
    fn changes(&self, root: &Path, rev: &str, end: Instant) -> String {
        let several = rev.contains("..") || rev.contains("^-"); // more than one commit
        let what = if several { rev.to_string() } else { format!("{rev}^{{commit}}") };
        // Both questions must be asked the same way, or the list would not fit the changes. A merge is compared with
        // its first parent, like the statistics above it.
        let show = |more: &[&str], paths: &[String]| {
            let how = ["-c", "core.quotePath=false", "show", "--no-ext-diff", "--no-textconv", "--no-color"];
            let how = how.iter().chain(&["--no-relative", "--submodule=short", "--diff-merges=first-parent", "-M"]);
            let mut args: Vec<String> = how.chain(more).map(|arg| arg.to_string()).collect();
            args.extend([what.clone(), "--".to_string()]);
            args.extend_from_slice(paths);
            try_git(root, &args, end, MAX_CHANGES)
        };
        let unseen = |why: &str| format!("\n（看不到改動內容：{why}）\n");

        let hidden = match show(&["--format=", "--name-status", "-z"], &[]) {
            Err(e) => return unseen(exception(&e)),
            Ok(list) if list.cut => return unseen("改到的檔案太多"),
            Ok(list) if !list.success => return String::new(), // not a commit
            Ok(list) => match hidden_paths(&list.out) {
                Some(hidden) => hidden,
                None => return unseen("認不出改到哪些檔"),
            },
        };
        let mut paths = Vec::new();
        let mut note = String::new();
        if !hidden.is_empty() {
            let _ = block(&self.log, "DENY_PATH", "path", ""); // left out and recorded; the rest is still shown
            note = "\n（私密資料或金鑰檔的改動內容不列（DENY_PATH））\n".to_string();
            paths.push(":(top)".to_string());
            paths.extend(hidden.iter().map(|path| format!(":(top,exclude,literal){path}")));
            if paths.iter().map(|path| path.len() + 3).sum::<usize>() > MAX_COMMAND {
                return note + &unseen("這種檔太多");
            }
        }
        let format = if several { "--format=%ncommit %h %s%n" } else { "--format=" };
        match show(&[format, "--patch"], &paths) {
            Err(e) => note + &unseen(exception(&e)),
            Ok(patch) if patch.cut => {
                let whole = patch.out.iter().rposition(|b| *b == b'\n').map_or(0, |at| at + 1);
                let text = pytext::decode_utf8(patch.out[..whole].to_vec());
                format!("{note}\n{text}\n（改動內容太長，後面的沒有列）\n")
            }
            Ok(patch) if !patch.success => note + &unseen("git 失敗"),
            Ok(patch) if patch.out.is_empty() => note,
            Ok(patch) => format!("{note}\n{}", pytext::decode_utf8(patch.out)),
        }
    }
}

/// Whether everything `rev` names is a commit, also behind a tag and at both ends of a range. `git show` prints a whole
/// file when it is given the number of that file, and then DENY_PATH never sees a path. A name git does not know counts
/// as fine here: git says so itself.
fn only_commits(root: &Path, rev: &str, end: Instant) -> bool {
    let ask = |args: &[&str]| {
        let args: Vec<String> = args.iter().map(|arg| arg.to_string()).collect();
        try_git(root, &args, end, 65_536).ok().filter(|said| said.success)
    };
    let Some(names) = ask(&["rev-parse", "--revs-only", rev]) else { return true };
    pytext::decode_utf8(names.out).lines().all(|name| {
        let peeled = format!("{}^{{}}", name.trim_start_matches('^'));
        ask(&["cat-file", "-t", &peeled]).is_none_or(|kind| kind.out.trim_ascii() == b"commit")
    })
}

/// The paths to leave out, from `--name-status -z`: a status, then one path, or two for a rename or copy. Everything in
/// runtime/private becomes that one folder. None when the list is not understood or a path cannot be given to git.
fn hidden_paths(list: &[u8]) -> Option<BTreeSet<String>> {
    let mut hidden = BTreeSet::new();
    let mut fields = list.split(|b| *b == 0).filter(|field| !field.is_empty());
    while let Some(status) = fields.next() {
        let status = status.trim_ascii_start(); // a line break between commits
        let (kind, score) = status.split_first()?;
        if !kind.is_ascii_uppercase() || !score.iter().all(u8::is_ascii_digit) {
            return None;
        }
        let mut names = vec![fields.next()?];
        if matches!(kind, b'R' | b'C') {
            names.push(fields.next()?);
        }
        if names.iter().any(|name| is_denied(&String::from_utf8_lossy(name))) {
            for name in names {
                // git takes a backslash in a path given to it for a slash
                let name = std::str::from_utf8(name).ok().filter(|name| !name.contains('\\'))?;
                hidden.insert(private_folder(name).unwrap_or(name).to_string());
            }
        }
    }
    Some(hidden)
}

/// `a/runtime/private` for `a/runtime/private/b/c`
fn private_folder(path: &str) -> Option<&str> {
    let mut end = 0;
    let mut before = "";
    for part in path.split('/') {
        end += part.len();
        if before.eq_ignore_ascii_case("runtime") && part.eq_ignore_ascii_case("private") {
            return Some(&path[..end]);
        }
        before = part;
        end += 1;
    }
    None
}

/// What git printed, or a sentence about why it did not work.
fn run_git(root: &Path, args: &[String], end: Instant) -> Result<String, String> {
    match try_git(root, args, end, u64::MAX) {
        Ok(done) if done.success => Ok(pytext::decode_utf8(done.out)),
        Ok(done) => {
            let err = pytext::decode_utf8(done.err);
            Err(format!("git 失敗：{}", pytext::take_chars(pytext::strip(&err), 300)))
        }
        Err(e) => Err(format!("git 跑不起來（{}）", exception(&e))),
    }
}

struct Done {
    success: bool,
    out: Vec<u8>,
    err: Vec<u8>,
    /// There was more than `limit` bytes of output. Git was stopped by that, so `success` says nothing.
    cut: bool,
}

/// Runs git until `end` and keeps at most `limit` bytes of what it prints.
fn try_git(root: &Path, args: &[String], end: Instant, limit: u64) -> io::Result<Done> {
    let mut child = Command::new("git")
        .args(["-c", "core.pager=cat", "-c", "color.ui=false", "-C"])
        .arg(root)
        .args(args)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .creation_flags(CREATE_NO_WINDOW)
        .spawn()?;
    // Both pipes are read at the same time, or git would wait for ever once one of them is full.
    let out = read_in_background(child.stdout.take(), limit);
    let err = read_in_background(child.stderr.take(), limit);
    let late = || io::Error::from(io::ErrorKind::TimedOut);
    let Some(status) = child.wait_timeout(end.saturating_duration_since(Instant::now()))? else {
        let _ = child.kill();
        let _ = child.wait();
        return Err(late());
    };
    let rest = |pipe: mpsc::Receiver<io::Result<Vec<u8>>>| {
        pipe.recv_timeout(end.saturating_duration_since(Instant::now())).map_err(|_| late())?
    };
    let (out, err) = (rest(out)?, rest(err)?);
    Ok(Done { success: status.success(), cut: out.len() as u64 >= limit, out, err })
}

/// Closes the pipe after `limit` bytes, which ends git.
fn read_in_background(pipe: Option<impl Read + Send + 'static>, limit: u64) -> mpsc::Receiver<io::Result<Vec<u8>>> {
    let (done, result) = mpsc::channel();
    let mut pipe = pipe.expect("the pipe was asked for").take(limit);
    thread::spawn(move || {
        let mut bytes = Vec::new();
        let read = pipe.read_to_end(&mut bytes);
        drop(pipe);
        let _ = done.send(read.map(|_| bytes));
    });
    result
}

/// The name Python gives the error.
fn exception(e: &io::Error) -> &'static str {
    match e.kind() {
        io::ErrorKind::TimedOut => "TimeoutExpired",
        io::ErrorKind::NotFound => "FileNotFoundError",
        io::ErrorKind::PermissionDenied => "PermissionError",
        _ => "OSError",
    }
}
