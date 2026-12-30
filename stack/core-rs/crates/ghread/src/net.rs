//! GET over https, following redirects by hand so that every address is checked before it is asked.
//!
//! The rules are those of Python's urllib: which statuses redirect, how a Location is read, how many hops, and which
//! exception each failure gets.

use crate::Failure;
use pytext::url::{urljoin, urlsplit};
use std::io::{self, Read};
use std::time::Duration;
use ureq::Agent;
use ureq::config::AutoHeaderValue;
use ureq::tls::{RootCerts, TlsConfig, TlsProvider};

/// For each single wait: connecting, sending, or the next piece of the answer.
pub const HTTP_TIMEOUT: Duration = Duration::from_secs(20);
const USER_AGENT: &str = "ghread/1.0 (read-only)";
const MAX_HOPS: usize = 10;
const MAX_VISITS: usize = 4; // of the same address

pub struct Reply {
    pub status: u16,
    pub body: Box<dyn Read>,
}

/// Opens an address and follows its redirects; `check` is asked about every address it leads to.
pub trait Fetch {
    fn open(&self, url: &str, accept: &str, check: &dyn Fn(&str) -> Result<(), Failure>) -> Result<Reply, Failure>;
}

/// The answer to a single request, with its Location header as the bytes that were sent.
pub struct Hop {
    pub reply: Reply,
    pub location: Option<Vec<u8>>,
}

/// One request, without following anything.
pub trait Ask {
    fn ask(&self, url: &str, accept: &str) -> Result<Hop, Failure>;
}

/// Follows the redirects of whatever answers single requests.
pub struct Follow<A: Ask>(pub A);

impl<A: Ask> Fetch for Follow<A> {
    fn open(&self, url: &str, accept: &str, check: &dyn Fn(&str) -> Result<(), Failure>) -> Result<Reply, Failure> {
        let mut url = pytext::strip(url).to_string();
        let mut visited: Vec<String> = Vec::new();
        loop {
            let hop = self.0.ask(&url, accept)?;
            let Some(next) = redirect_next(&url, hop.reply.status, hop.location.as_deref())? else {
                return Ok(hop.reply);
            };
            check(&next)?;
            let times = visited.iter().filter(|seen| **seen == next).count();
            let different = visited.iter().enumerate().filter(|(i, seen)| !visited[..*i].contains(seen)).count();
            if times >= MAX_VISITS || different >= MAX_HOPS {
                return Ok(hop.reply);
            }
            visited.push(next.clone());
            url = next;
        }
    }
}

/// Where an answer sends us next; `None` when it is the final one.
pub fn redirect_next(url: &str, status: u16, location: Option<&[u8]>) -> Result<Option<String>, Failure> {
    let (301 | 302 | 303 | 307 | 308, Some(location)) = (status, location) else {
        return Ok(None);
    };
    let invalid = |_| Failure::Raised("ValueError");
    let location: String = location.iter().map(|&b| char::from(b)).collect(); // ISO-8859-1
    let mut to = urlsplit(&location).map_err(invalid)?;
    if !matches!(to.scheme.as_str(), "http" | "https" | "ftp" | "") {
        return Ok(None);
    }
    if to.path.is_empty() && !to.netloc.is_empty() {
        to.path.push('/');
    }
    let quoted: String = to
        .join()
        .chars()
        .map(|c| if c.is_ascii_graphic() { c.to_string() } else { format!("%{:02X}", c as u32) })
        .collect();
    urljoin(url, &quoted).map(Some).map_err(invalid)
}

/// The real network: https with Windows' own TLS and certificates.
pub struct Https(Agent);

impl Https {
    pub fn new(timeout: Duration) -> Self {
        let tls = TlsConfig::builder().provider(TlsProvider::NativeTls).root_certs(RootCerts::PlatformVerifier).build();
        let config = Agent::config_builder()
            .tls_config(tls)
            .http_status_as_error(false)
            .max_redirects(0)
            .max_redirects_will_error(false)
            .user_agent(USER_AGENT)
            .accept_encoding(AutoHeaderValue::Provided("identity".to_string().into()))
            .timeout_connect(Some(timeout))
            .timeout_per_read(Some(timeout))
            .timeout_per_write(Some(timeout))
            .max_idle_connections(0)
            .input_buffer_size(16 * 1024)
            .output_buffer_size(16 * 1024)
            .build();
        Https(config.into())
    }
}

impl Ask for Https {
    fn ask(&self, url: &str, accept: &str) -> Result<Hop, Failure> {
        check_sendable(url)?;
        let reply = self.0.get(url).header("Accept", accept).call().map_err(|e| Failure::Raised(call_exception(&e)))?;
        let location = reply.headers().get("location").or_else(|| reply.headers().get("uri"));
        let location = location.map(|value| value.as_bytes().to_vec());
        let status = reply.status().as_u16();
        let chunked = reply.headers().contains_key("transfer-encoding");
        let body = Body { inner: reply.into_body().into_reader(), chunked };
        Ok(Hop { reply: Reply { status, body: Box::new(body) }, location })
    }
}

/// An answer that ends before its Content-Length: Python takes what arrived without a word.
struct Body<R> {
    inner: R,
    chunked: bool,
}

impl<R: Read> Read for Body<R> {
    fn read(&mut self, buffer: &mut [u8]) -> io::Result<usize> {
        match self.inner.read(buffer) {
            Err(e) if e.kind() == io::ErrorKind::UnexpectedEof && !self.chunked => Ok(0),
            other => other,
        }
    }
}

/// Addresses Python's http.client refuses to send.
fn check_sendable(url: &str) -> Result<(), Failure> {
    if url.contains(|c: char| c <= ' ' || c == '\u{7f}') {
        return Err(Failure::Raised("InvalidURL"));
    }
    if !url.is_ascii() {
        return Err(Failure::Raised("UnicodeEncodeError"));
    }
    // It takes "user@host" for the name of the host and so never finds it; ureq would log in with it.
    if urlsplit(url).is_ok_and(|parts| parts.netloc.contains('@')) {
        return Err(Failure::Raised("URLError"));
    }
    Ok(())
}

/// What urllib raises when there is no answer: URLError up to the point where the request has been sent, and the
/// plain exception after that.
fn call_exception(e: &ureq::Error) -> &'static str {
    match e {
        ureq::Error::Timeout(ureq::Timeout::PerRead | ureq::Timeout::RecvResponse) => "TimeoutError",
        ureq::Error::Io(e) => match e.kind() {
            io::ErrorKind::UnexpectedEof => "RemoteDisconnected",
            io::ErrorKind::ConnectionReset => "ConnectionResetError",
            io::ErrorKind::ConnectionAborted => "ConnectionAbortedError",
            _ => "URLError",
        },
        ureq::Error::Protocol(_) => "BadStatusLine",
        _ => "URLError",
    }
}

/// What reading the answer raises when it stops half-way.
pub fn read_failure(e: io::Error) -> Failure {
    let e = ureq::Error::from(e);
    Failure::Raised(match &e {
        ureq::Error::Timeout(_) => "TimeoutError",
        ureq::Error::Io(e) if e.kind() == io::ErrorKind::ConnectionReset => "ConnectionResetError",
        ureq::Error::Io(e) if e.kind() == io::ErrorKind::ConnectionAborted => "ConnectionAbortedError",
        ureq::Error::Io(_) | ureq::Error::Protocol(_) => "IncompleteRead",
        _ => "OSError",
    })
}
