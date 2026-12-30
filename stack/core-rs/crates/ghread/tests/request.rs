//! What really leaves the computer: a plain GET that says nothing about the user, also with tokens in the environment.

use ghread::net::{Ask, Https};
use std::io::{Read, Write};
use std::net::TcpListener;
use std::time::Duration;

#[test]
fn only_these_headers_are_sent() {
    // SAFETY: this is the only test in this program, and no other thread is running yet.
    unsafe {
        for name in ["GITHUB_TOKEN", "GH_TOKEN", "GITHUB_PAT", "GH_ENTERPRISE_TOKEN"] {
            std::env::set_var(name, "made-up-value-for-this-test");
        }
        for name in ["ALL_PROXY", "HTTPS_PROXY", "HTTP_PROXY", "all_proxy", "https_proxy", "http_proxy"] {
            std::env::remove_var(name);
        }
    }
    let server = TcpListener::bind("127.0.0.1:0").unwrap();
    let address = server.local_addr().unwrap();
    let heard = std::thread::spawn(move || {
        let (mut connection, _) = server.accept().unwrap();
        let mut request = Vec::new();
        while !request.ends_with(b"\r\n\r\n") {
            let mut byte = [0];
            connection.read_exact(&mut byte).unwrap();
            request.push(byte[0]);
        }
        connection.write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok").unwrap();
        String::from_utf8(request).unwrap()
    });

    let hop = Https::new(Duration::from_secs(20)).ask(&format!("http://{address}/a?b=1"), "text/plain").unwrap();
    let mut body = String::new();
    hop.reply.body.take(100).read_to_string(&mut body).unwrap();
    assert_eq!((hop.reply.status, body.as_str()), (200, "ok"));

    let request = heard.join().unwrap();
    assert!(!request.contains("made-up-value"), "{request}");
    let mut lines = request.trim_end().split("\r\n");
    assert_eq!(lines.next(), Some("GET /a?b=1 HTTP/1.1"));
    let mut headers: Vec<String> = lines.map(|line| line.to_ascii_lowercase()).collect();
    headers.sort();
    let host = format!("host: {address}");
    assert_eq!(
        headers,
        ["accept-encoding: identity", "accept: text/plain", host.as_str(), "user-agent: ghread/1.0 (read-only)"]
    );
}
