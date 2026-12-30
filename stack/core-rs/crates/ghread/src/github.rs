//! Public GitHub repos, read through the REST API without a token.
//!
//! The JSON is read the way Python did: a field of an unexpected type ends in the exception name Python gave.

use crate::guard::{check_day, check_denied, check_path, check_repo, check_rev, check_url};
use crate::{Args, Failure, Ghread, arg, number_arg, page, text_or_empty};
use pytext::{is_empty, str_of};
use serde_json::Value;
use std::io::Read;

const API: &str = "https://api.github.com";
const MAX_COMMITS: u32 = 100; // GitHub's own limit per page; older ones are on the next page
const MAX_FETCH: u64 = 8_000_000; // 100 commits can be well over 400 KB, and half a JSON is no use

const NO_ATTRIBUTE: Failure = Failure::Raised("AttributeError");
const WRONG_TYPE: Failure = Failure::Raised("TypeError");

/// What the API said: the data, or a sentence for her when there is none.
enum Api {
    Data(Value),
    Said(String),
}

impl Ghread {
    /// The status, and the text when that is 2xx.
    fn http_get(&self, url: &str, accept: &str) -> Result<(u16, String), Failure> {
        let check = |url: &str| check_url(&self.log, url);
        check(url)?;
        let reply = self.web.open(url, accept, &check)?;
        if !(200..300).contains(&reply.status) {
            return Ok((reply.status, String::new()));
        }
        let mut bytes = Vec::new();
        reply.body.take(MAX_FETCH).read_to_end(&mut bytes).map_err(crate::net::read_failure)?;
        Ok((reply.status, pytext::decode_utf8(bytes)))
    }

    fn api(&self, path: &str) -> Result<Api, Failure> {
        let (status, body) = self.http_get(&format!("{API}{path}"), "application/vnd.github+json")?;
        let said = match status {
            200 => match pytext::loads_at(&body, 6) {
                Ok(Value::Null) => "",
                Ok(data) => return Ok(Api::Data(data)),
                Err(pytext::LoadError::Invalid) => "GitHub 回的資料看不懂",
                Err(pytext::LoadError::TooDeep) => return Err(Failure::Raised("RecursionError")),
            },
            404 => "找不到（可能不是公開 repo，或名字打錯）",
            403 => "GitHub 暫時不讓看（未登入的查詢次數用完了，晚點再試）",
            other => return Ok(Api::Said(format!("GitHub 回 {other}"))),
        };
        Ok(Api::Said(said.to_string()))
    }

    pub(crate) fn gh_repo(&self, args: &Args) -> Result<String, Failure> {
        const KEYS: [&str; 12] = [
            "full_name",
            "description",
            "language",
            "stargazers_count",
            "forks_count",
            "open_issues_count",
            "default_branch",
            "pushed_at",
            "updated_at",
            "license",
            "homepage",
            "archived",
        ];
        let repo = check_repo(&self.log, &text_or_empty(arg(args, "repo")))?;
        let data = match self.api(&format!("/repos/{repo}"))? {
            Api::Data(data) => data,
            Api::Said(text) => return Ok(text),
        };
        let mut lines = Vec::new();
        for key in KEYS {
            let mut value = get(&data, key)?;
            if key == "license" && value.is_object() {
                value = or(get(value, "spdx_id")?, get(value, "name")?);
            }
            if !value.is_null() && value != "" {
                lines.push(format!("{key}: {}", str_of(value)));
            }
        }
        page(&lines.join("\n"), args)
    }

    pub(crate) fn gh_commits(&self, args: &Args) -> Result<String, Failure> {
        let repo = check_repo(&self.log, &text_or_empty(arg(args, "repo")))?;
        let limit = number_arg(args, "limit", 30, 30)?.clamp(1, MAX_COMMITS.into()) as usize;
        let page_number = number_arg(args, "page", 1, 1)?.at_least_one();
        let mut query = format!("per_page={limit}&page={page_number}");
        let mut add = |key: &str, value: &str| {
            query.push_str(&format!("&{key}={}", pytext::quote_plus(value)));
        };
        for (key, time) in [("since", "00:00:00"), ("until", "23:59:59")] {
            let day = check_day(&self.log, &text_or_empty(arg(args, key)))?;
            if !day.is_empty() {
                add(key, &format!("{day}T{time}+08:00"));
            }
        }
        let path = check_path(&self.log, &text_or_empty(arg(args, "path")))?;
        if !path.is_empty() {
            add("path", &path);
        }
        if let Some(branch) = self.branch(args)? {
            add("sha", &branch);
        }
        let data = match self.api(&format!("/repos/{repo}/commits?{query}"))? {
            Api::Data(data) => data,
            Api::Said(text) => return Ok(text),
        };
        let Some(commits) = data.as_array().filter(|list| !list.is_empty()) else {
            let first = page_number.to_string() == "1";
            return Ok(if first {
                "這段沒有 commit。"
            } else {
                "已經翻到最後了，沒有更早的 commit。"
            }
            .to_string());
        };
        let lines = commits.iter().take(limit).map(commit_line).collect::<Result<Vec<_>, _>>()?;
        let mut text = lines.join("\n");
        if commits.len() >= limit {
            let next = page_number.plus_one();
            text += &format!("\n（這一頁滿 {limit} 筆，可能還有更早的：同樣的參數加上 page={next}）");
        }
        page(&text, args)
    }

    pub(crate) fn gh_commit(&self, args: &Args) -> Result<String, Failure> {
        let repo = check_repo(&self.log, &text_or_empty(arg(args, "repo")))?;
        let sha = check_rev(&self.log, &text_or_empty(arg(args, "sha")))?;
        let data = match self.api(&format!("/repos/{repo}/commits/{}", pytext::quote(&sha, false)))? {
            Api::Data(data) => data,
            Api::Said(text) => return Ok(text),
        };
        let first = commit_line(&data)?;
        let message = text_or_empty(get_in(get(&data, "commit")?, "message")?);
        let mut lines = vec![first, String::new(), pytext::strip(&message).to_string(), String::new()];
        let stats = get(&data, "stats")?;
        if !is_empty(stats) {
            lines.push(format!("+{} -{}", field(stats, "additions", "0")?, field(stats, "deletions", "0")?));
        }
        for file in items(get(&data, "files")?)? {
            lines.push(format!(
                "{} {} (+{} -{})",
                field(file, "status", "")?,
                field(file, "filename", "")?,
                field(file, "additions", "0")?,
                field(file, "deletions", "0")?
            ));
        }
        page(&lines.join("\n"), args)
    }

    /// Without a path: the README.
    pub(crate) fn gh_file(&self, args: &Args) -> Result<String, Failure> {
        let repo = check_repo(&self.log, &text_or_empty(arg(args, "repo")))?;
        let path = check_path(&self.log, &text_or_empty(arg(args, "path")))?;
        let query = self.branch(args)?.map_or(String::new(), |branch| format!("?ref={}", pytext::quote_plus(&branch)));
        let api = if path.is_empty() {
            format!("/repos/{repo}/readme{query}")
        } else {
            format!("/repos/{repo}/contents/{}{query}", pytext::quote(&path, true))
        };
        let data = match self.api(&api)? {
            Api::Data(data) => data,
            Api::Said(text) => return Ok(text),
        };
        if let Value::Array(entries) = &data {
            // a folder: its names
            let line = |entry| Ok(format!("{} {}", field(entry, "type", "")?, field(entry, "path", "")?));
            let names = entries.iter().map(line).collect::<Result<Vec<_>, Failure>>()?;
            return page(&names.join("\n"), args);
        }
        // a README can be a link to somewhere else in the repo
        check_denied(&self.log, &text_or_empty(get(&data, "path")?))?;
        let content = get(&data, "content")?;
        let text = if !is_empty(content) && get(&data, "encoding")? == "base64" {
            match pytext::b64decode(content.as_str().ok_or(WRONG_TYPE)?) {
                Some(bytes) => pytext::decode_utf8(bytes),
                None => return Ok("檔案內容解不開。".to_string()),
            }
        } else if let url = get(&data, "download_url")?
            && !is_empty(url)
        {
            let (status, text) = self.http_get(&str_of(url), "text/plain")?;
            if status != 200 {
                return Ok(format!("GitHub 回 {status}"));
            }
            text
        } else {
            return Ok("這個檔案看不到內容（可能太大或是二進位檔）。".to_string());
        };
        page(&format!("{}\n\n{text}", field(&data, "path", "")?), args)
    }

    /// The `ref` argument, when there is one.
    fn branch(&self, args: &Args) -> Result<Option<String>, Failure> {
        let branch = text_or_empty(arg(args, "ref"));
        if pytext::strip(&branch).is_empty() { Ok(None) } else { check_rev(&self.log, &branch).map(Some) }
    }
}

/// `value.get(key)`
fn get<'a>(value: &'a Value, key: &str) -> Result<&'a Value, Failure> {
    Ok(value.as_object().ok_or(NO_ATTRIBUTE)?.get(key).unwrap_or(&Value::Null))
}

/// `(value or {}).get(key)`
fn get_in<'a>(value: &'a Value, key: &str) -> Result<&'a Value, Failure> {
    if is_empty(value) { Ok(&Value::Null) } else { get(value, key) }
}

/// `f"{value.get(key, missing)}"`: a field that is there but null prints as None.
fn field(value: &Value, key: &str, missing: &str) -> Result<String, Failure> {
    Ok(value.as_object().ok_or(NO_ATTRIBUTE)?.get(key).map_or(missing.to_string(), str_of))
}

/// `a or b`
fn or<'a>(a: &'a Value, b: &'a Value) -> &'a Value {
    if is_empty(a) { b } else { a }
}

/// What `for item in (value or [])` goes through.
fn items(value: &Value) -> Result<&[Value], Failure> {
    match value {
        Value::Array(list) => Ok(list),
        empty if is_empty(empty) => Ok(&[]),
        // these can be looped over, but their parts are strings, which have no fields
        Value::String(_) | Value::Object(_) => Err(NO_ATTRIBUTE),
        _ => Err(WRONG_TYPE),
    }
}

fn commit_line(item: &Value) -> Result<String, Failure> {
    let commit = get(item, "commit")?;
    let author = get_in(commit, "author")?;
    let who = text_or_empty(get_in(author, "name")?);
    let when = get_in(author, "date")?;
    let message = get_in(commit, "message")?;
    let first_line = if is_empty(message) {
        ""
    } else {
        let lines = pytext::splitlines(message.as_str().ok_or(NO_ATTRIBUTE)?);
        lines.first().copied().unwrap_or_default()
    };
    let sha = text_or_empty(get(item, "sha")?);
    let day = match when {
        Value::String(text) => pytext::take_chars(text, 10).to_string(),
        Value::Array(list) if !list.is_empty() => str_of(&Value::Array(list.iter().take(10).cloned().collect())),
        empty if is_empty(empty) => String::new(),
        _ => return Err(WRONG_TYPE), // cannot be sliced
    };
    Ok(format!("{} {day} {who}: {first_line}", pytext::take_chars(&sha, 7)))
}
