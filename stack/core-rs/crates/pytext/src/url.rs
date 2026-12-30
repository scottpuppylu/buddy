//! `urllib.parse`: `urlsplit` and `urljoin`, as far as http(s) addresses need them.

use crate::tables::URL_DELIMITERS;
use std::net::Ipv6Addr;

/// The `ValueError` that `urlsplit` and `.port` raise.
#[derive(Debug, PartialEq, Eq)]
pub struct Invalid;

#[derive(Debug, PartialEq, Eq)]
pub struct Split {
    pub scheme: String,
    pub netloc: String,
    pub path: String,
    pub query: String,
    pub fragment: String,
}

/// `urlsplit(url)`
pub fn urlsplit(url: &str) -> Result<Split, Invalid> {
    split_with(url, "")
}

fn split_with(url: &str, default_scheme: &str) -> Result<Split, Invalid> {
    let url: String = url.trim_start_matches(|c| c <= ' ').replace(['\t', '\r', '\n'], "");
    let (mut scheme, mut rest) = (default_scheme.to_string(), url.as_str());
    if let Some((head, tail)) = url.split_once(':') {
        let valid = |c: char| c.is_ascii_alphanumeric() || matches!(c, '+' | '-' | '.');
        if head.starts_with(|c: char| c.is_ascii_alphabetic()) && head.chars().all(valid) {
            (scheme, rest) = (head.to_ascii_lowercase(), tail);
        }
    }
    let mut netloc = "";
    if let Some(after) = rest.strip_prefix("//") {
        (netloc, rest) = after.split_at(after.find(['/', '?', '#']).unwrap_or(after.len()));
        check_brackets(netloc)?;
    }
    let (rest, fragment) = rest.split_once('#').unwrap_or((rest, ""));
    let (path, query) = rest.split_once('?').unwrap_or((rest, ""));
    if netloc.chars().any(|c| URL_DELIMITERS.contains(&(c as u32))) {
        return Err(Invalid);
    }
    Ok(Split {
        scheme,
        netloc: netloc.to_string(),
        path: path.to_string(),
        query: query.to_string(),
        fragment: fragment.to_string(),
    })
}

fn check_brackets(netloc: &str) -> Result<(), Invalid> {
    let host = match (netloc.contains('['), netloc.contains(']')) {
        (false, false) => return Ok(()),
        (true, true) => {
            let inside = netloc.split_once('[').map_or("", |(_, rest)| rest);
            inside.split_once(']').map_or(inside, |(host, _)| host)
        }
        _ => return Err(Invalid),
    };
    let valid = if let Some(future) = host.strip_prefix('v') {
        future
            .split_once('.')
            .is_some_and(|(v, rest)| !v.is_empty() && v.chars().all(|c| c.is_ascii_hexdigit()) && !rest.is_empty())
    } else {
        let (address, scope) = host.split_once('%').map_or((host, None), |(a, s)| (a, Some(s)));
        address.parse::<Ipv6Addr>().is_ok() && scope.is_none_or(|s| !s.is_empty() && !s.contains('%'))
    };
    if valid { Ok(()) } else { Err(Invalid) }
}

impl Split {
    fn host_and_port(&self) -> (&str, &str) {
        let info = self.netloc.rsplit_once('@').map_or(self.netloc.as_str(), |(_, info)| info);
        match info.split_once('[') {
            Some((_, rest)) => {
                let (host, tail) = rest.split_once(']').unwrap_or((rest, ""));
                (host, tail.split_once(':').map_or("", |(_, port)| port))
            }
            None => info.split_once(':').unwrap_or((info, "")),
        }
    }

    /// `(parts.hostname or "").lower()`
    pub fn hostname(&self) -> String {
        self.host_and_port().0.to_lowercase()
    }

    /// `parts.port`
    pub fn port(&self) -> Result<Option<u16>, Invalid> {
        let port = self.host_and_port().1;
        if port.is_empty() {
            return Ok(None);
        }
        if !port.bytes().all(|b| b.is_ascii_digit()) {
            return Err(Invalid);
        }
        let port = port.trim_start_matches('0');
        if port.is_empty() { Ok(Some(0)) } else { port.parse().map(Some).map_err(|_| Invalid) }
    }

    /// `urlunsplit(parts)`
    pub fn join(&self) -> String {
        let mut url = String::new();
        if !self.scheme.is_empty() {
            url.push_str(&self.scheme);
            url.push(':');
        }
        let has_place = matches!(self.scheme.as_str(), "http" | "https" | "ftp");
        if !self.netloc.is_empty() || (has_place && !self.path.starts_with("//")) {
            url.push_str("//");
            url.push_str(&self.netloc);
            if !self.path.is_empty() && !self.path.starts_with('/') {
                url.push('/');
            }
        }
        url.push_str(&self.path);
        for (mark, part) in [('?', &self.query), ('#', &self.fragment)] {
            if !part.is_empty() {
                url.push(mark);
                url.push_str(part);
            }
        }
        url
    }
}

/// `path;params` of the last segment, the way `urlparse` splits them off.
fn split_params(path: &str) -> (&str, &str) {
    let last = path.rfind('/').unwrap_or(0);
    path[last..].find(';').map_or((path, ""), |at| (&path[..last + at], &path[last + at + 1..]))
}

fn with_params(path: &str, params: &str) -> String {
    if params.is_empty() { path.to_string() } else { format!("{path};{params}") }
}

/// `urljoin(base, url)` for an http or https base.
pub fn urljoin(base: &str, url: &str) -> Result<String, Invalid> {
    if base.is_empty() || url.is_empty() {
        return Ok(if url.is_empty() { base } else { url }.to_string());
    }
    let base = urlsplit(base)?;
    let mut to = split_with(url, &base.scheme)?;
    if to.scheme != base.scheme {
        return Ok(url.to_string());
    }
    let to_path = to.path.clone();
    let (path, params) = split_params(&to_path);
    if !to.netloc.is_empty() {
        to.path = with_params(path, params);
        return Ok(to.join());
    }
    to.netloc = base.netloc;
    let (base_path, base_params) = split_params(&base.path);
    if path.is_empty() && params.is_empty() {
        to.path = with_params(base_path, base_params);
        if to.query.is_empty() {
            to.query = base.query;
        }
        return Ok(to.join());
    }

    let mut segments: Vec<&str> = Vec::new();
    if !path.starts_with('/') {
        segments.extend(base_path.split('/'));
        if segments.last() != Some(&"") {
            segments.pop();
        }
    }
    let relative = !path.starts_with('/');
    segments.extend(path.split('/'));
    if relative && segments.len() > 2 {
        let last = segments.len() - 1;
        let mut at = 0;
        segments.retain(|s| {
            at += 1;
            at == 1 || at == last + 1 || !s.is_empty()
        });
    }
    let mut resolved: Vec<&str> = Vec::new();
    for segment in &segments {
        match *segment {
            ".." => drop(resolved.pop()),
            "." => {}
            other => resolved.push(other),
        }
    }
    if matches!(segments.last(), Some(&"." | &"..")) {
        resolved.push("");
    }
    let joined = resolved.join("/");
    to.path = with_params(if joined.is_empty() { "/" } else { &joined }, params);
    Ok(to.join())
}
