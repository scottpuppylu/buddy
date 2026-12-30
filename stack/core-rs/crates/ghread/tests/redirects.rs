// Redirects: every address is checked before it is asked, with the limits of Python's urllib.

use ghread::Failure;
use ghread::net::{Ask, Fetch, Follow, Hop, Reply, redirect_next};
use std::cell::RefCell;

const API: &str = "https://api.github.com";
const NOT_GITHUB: Failure = Failure::Blocked("GH_HOST", "no");

/// Sends every address in the list on to the next one; the last one answers 200.
struct Chain<'a> {
    to: Vec<(&'a str, &'a str)>,
    asked: RefCell<Vec<String>>,
}

impl Ask for Chain<'_> {
    fn ask(&self, url: &str, _accept: &str) -> Result<Hop, Failure> {
        self.asked.borrow_mut().push(url.to_string());
        let next = self.to.iter().find(|(from, _)| *from == url).map(|(_, to)| to.as_bytes().to_vec());
        let status = if next.is_some() { 302 } else { 200 };
        Ok(Hop { reply: Reply { status, body: Box::new(std::io::empty()) }, location: next })
    }
}

/// The final status, and which addresses were asked.
fn follow(to: &[(&str, &str)]) -> (Result<u16, Failure>, Vec<String>) {
    let chain = Follow(Chain { to: to.to_vec(), asked: RefCell::default() });
    let check = |url: &str| if url.starts_with("https://api.github.com/") { Ok(()) } else { Err(NOT_GITHUB) };
    let status = chain.open(&format!("{API}/start"), "text/plain", &check).map(|reply| reply.status);
    (status, chain.0.asked.into_inner())
}

#[test]
fn same_host() {
    let (status, asked) = follow(&[("https://api.github.com/start", "https://api.github.com/end")]);
    assert_eq!(status, Ok(200));
    assert_eq!(asked, ["https://api.github.com/start", "https://api.github.com/end"]);
}

#[test]
fn other_hosts_http_and_other_ports_are_never_asked() {
    for to in
        ["https://evil.example/steal", "http://api.github.com/x", "https://api.github.com:8443/x", "//evil.example/x"]
    {
        let (status, asked) = follow(&[("https://api.github.com/start", to)]);
        assert_eq!(status, Err(NOT_GITHUB), "{to}");
        assert_eq!(asked.len(), 1, "{to}");
    }
}

#[test]
fn relative_addresses() {
    for (to, end) in [("/a/b", "/a/b"), ("next", "/next"), ("?page=2", "/start?page=2"), ("//api.github.com/x", "/x")] {
        let (status, asked) = follow(&[("https://api.github.com/start", to)]);
        assert_eq!((status, asked[1].as_str()), (Ok(200), format!("{API}{end}").as_str()), "{to}");
    }
}

#[test]
fn ten_hops_are_followed_and_the_eleventh_is_not() {
    let names: Vec<String> = (0..12).map(|i| format!("{API}/{i}")).collect();
    let mut to = vec![("https://api.github.com/start", names[0].as_str())];
    to.extend(names.windows(2).map(|pair| (pair[0].as_str(), pair[1].as_str())));
    let (status, asked) = follow(&to[..10]);
    assert_eq!((status, asked.len()), (Ok(200), 11));
    let (status, asked) = follow(&to[..11]);
    assert_eq!((status, asked.len()), (Ok(302), 11)); // the redirect itself is the answer
}

#[test]
fn the_same_address_is_asked_at_most_four_more_times() {
    let (status, asked) = follow(&[("https://api.github.com/start", "/start")]);
    assert_eq!((status, asked.len()), (Ok(302), 5));
}

#[test]
fn only_these_statuses_redirect() {
    let next = |status| redirect_next(API, status, Some(b"/x")).unwrap();
    for status in [301, 302, 303, 307, 308] {
        assert_eq!(next(status), Some(format!("{API}/x")));
    }
    for status in [200, 300, 304, 305, 306, 404] {
        assert_eq!(next(status), None);
    }
    assert_eq!(redirect_next(API, 302, None), Ok(None));
}

#[test]
fn odd_locations() {
    let next = |to: &[u8]| redirect_next(&format!("{API}/a/b"), 302, Some(to));
    assert_eq!(next(b"/x y\xe9"), Ok(Some(format!("{API}/x%20y%E9"))));
    assert_eq!(next(b"file:///c:/x"), Ok(None)); // not followed, the 302 is the answer
    assert_eq!(next(b"https://[/"), Err(Failure::Raised("ValueError")));
}
