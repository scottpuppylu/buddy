//! Replays the answers of the old Python program (golden/, written by compare.py --record). Needs git but no Python.
//!
//! Left out, and only checked by compare.py: cases with a local server, a changed PATH or another working folder.

#[path = "../examples/support/pages.rs"]
mod pages;

use ghread::{Ghread, net};
use guardlog::GuardLog;
use serde_json::Value;
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::Duration;

const GOLDEN: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/golden");

fn git(folder: &Path, args: &[&str], input: Option<&str>) {
    let mut child = Command::new("git")
        .arg("-C")
        .arg(folder)
        .args(args)
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .spawn()
        .unwrap();
    let mut stdin = child.stdin.take().unwrap();
    if let Some(file) = input {
        stdin.write_all(&fs::read(Path::new(GOLDEN).join(file)).unwrap()).unwrap();
    }
    drop(stdin);
    assert!(child.wait().unwrap().success());
}

/// The same folders compare.py makes, and the names the cases use for them.
fn world(top: &Path) -> Vec<(&'static str, String)> {
    let folder = |name: &str| -> PathBuf {
        let path = top.join(name);
        fs::create_dir_all(&path).unwrap();
        path
    };
    let (repo, spaced, many) = (folder("Demo程式"), folder("second repo"), folder("many"));
    let (empty, plain, changes) = (folder("empty"), folder("plain"), folder("changes"));
    fs::create_dir(repo.join("sub")).unwrap();
    for (path, stream) in [
        (&repo, Some("demo.fi")),
        (&spaced, Some("demo.fi")),
        (&many, Some("many.fi")),
        (&changes, Some("changes.fi")),
        (&empty, None),
    ] {
        git(path, &["init", "-q", "-b", "main"], None);
        if stream.is_some() {
            git(path, &["fast-import", "--quiet"], stream);
        }
    }
    let text = |path: &Path| path.to_str().unwrap().to_string();
    vec![
        ("{REPO}", text(&repo)),
        ("{REPO_UPPER}", text(&repo).to_uppercase()),
        ("{REPO_SLASH}", text(&repo).replace('\\', "/")),
        ("{NAME}", "Demo程式".into()),
        ("{NAME_UPPER}", "DEMO程式".into()),
        ("{PARENT}", text(top)),
        ("{TOP}", text(top)),
        ("{SPACED}", text(&spaced)),
        ("{SPACED_NAME}", "second repo".into()),
        ("{MANY}", text(&many)),
        ("{MANY_NAME}", "many".into()),
        ("{EMPTY}", text(&empty)),
        ("{CHANGES}", text(&changes)),
        ("{PLAIN}", text(&plain)),
    ]
}

fn hide_times(record: &str) -> String {
    let (start, end) = (r#""ts": ""#, r#"", "rule""#);
    let hide = |line: &str| match (line.find(start), line.find(end)) {
        (Some(a), Some(b)) => format!("{}(time){}", &line[..a + start.len()], &line[b..]),
        _ => line.to_string(),
    };
    record.split_inclusive('\n').map(hide).collect()
}

#[test]
fn same_answers_as_the_old_program() {
    let top = tempfile::tempdir().unwrap();
    let config = top.path().join("gitconfig");
    fs::write(&config, "").unwrap();
    // SAFETY: this is the only test in this program, and no other thread is running yet.
    unsafe {
        std::env::set_var("GIT_CONFIG_GLOBAL", &config);
        std::env::set_var("GIT_CONFIG_NOSYSTEM", "1");
    }
    let top_path = PathBuf::from(top.path().canonicalize().unwrap().to_str().unwrap().trim_start_matches(r"\\?\"));
    let names = world(&top_path);
    let fill = |text: &str, in_json: bool| {
        names.iter().fold(text.to_string(), |text, (name, value)| {
            text.replace(name, &if in_json { value.replace('\\', r"\\") } else { value.clone() })
        })
    };

    let golden: Value = pytext::loads(&fs::read_to_string(format!("{GOLDEN}/cases.json")).unwrap()).unwrap();
    let whole = |value: &Value| -> Vec<u8> {
        match (value.as_str(), value["b64"].as_str(), value["text"].as_u64()) {
            (Some(text), ..) => text.into(),
            (_, Some(b64), _) => pytext::b64decode(b64).unwrap(),
            (.., Some(at)) => golden["texts"][at as usize].as_str().unwrap().into(),
            _ => panic!("not a text: {value}"),
        }
    };
    let list = |value: &Value| value.as_array().cloned().unwrap_or_default();

    let (mut ran, mut wrong) = (0, Vec::new());
    for (number, case) in list(&golden["cases"]).iter().enumerate() {
        if case.get("needs").is_some() || case.get("cwd").is_some() {
            continue;
        }
        let mut lines: Vec<Vec<u8>> = Vec::new();
        for line in list(&case["lines"]) {
            let line = whole(&line);
            lines.push(String::from_utf8(line).map_or_else(|e| e.into_bytes(), |text| fill(&text, true).into_bytes()));
        }
        let mut input = lines.join(&b'\n');
        if case.get("no_newline").is_none() && !input.is_empty() {
            input.push(b'\n');
        }
        let mut answers = list(&case["pages"]);
        for page in &mut answers {
            for key in ["body", "b64"] {
                if page[key].is_object() {
                    page[key] = String::from_utf8(whole(&page[key])).unwrap().into();
                }
            }
        }

        let folder = top_path.join(format!("events{number}"));
        let (custom, root, file) = match case["events"].as_str() {
            Some("file" | "folder/sub/file") => {
                let file = folder.join("file");
                (file.to_str().map(String::from), None, Some(file))
            }
            Some("root") => (None, Some(folder.clone()), Some(folder.join("runtime").join("guard-events"))),
            Some(other) => (Some(fill(other, false)), None, None),
            None => (Some("off".to_string()), None, None),
        };
        let web = pages::Pages::new(Value::Array(answers), Duration::from_secs(1));
        let seen = web.seen.clone();
        let repos = fill(case["repos"].as_str().unwrap_or("{REPO}"), false);
        let log = GuardLog::new("ghread", custom.as_deref(), root.as_deref());
        let tools = Ghread::new(&repos, log, Box::new(net::Follow(web)));
        let mut out = Vec::new();
        mcpio::serve(&tools, input.as_slice(), &mut out).unwrap();

        ran += 1;
        let name = case["name"].as_str().unwrap();
        let expected: Vec<u8> = list(&case["out"]).iter().flat_map(&whole).collect();
        if out != expected {
            wrong.push(format!(
                "{name}: stdout\n{}",
                String::from_utf8_lossy(&out).chars().take(600).collect::<String>()
            ));
        }
        if seen.borrow().iter().map(|line| format!("{line}\n")).collect::<String>() != case["seen"].as_str().unwrap() {
            wrong.push(format!("{name}: requests {:?}", seen.borrow()));
        }
        let mut record = String::new();
        if let Some(file) = file {
            let file = if file.is_dir() { fs::read_dir(file).unwrap().next().unwrap().unwrap().path() } else { file };
            record = fs::read_to_string(file).unwrap_or_default();
        }
        if hide_times(&record) != case["record"].as_str().unwrap() {
            wrong.push(format!("{name}: guard events\n{record}"));
        }
    }
    assert!(ran > 300, "only {ran} cases");
    assert!(wrong.is_empty(), "{} differences in {ran} cases\n{}", wrong.len(), wrong.join("\n"));
}
