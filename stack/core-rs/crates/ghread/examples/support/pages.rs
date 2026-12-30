//! A pretend GitHub for tests: answers come from a list of pages instead of the network.
//!
//! A page is `{"url": <start of the address>, "code", "location", "body" | "b64", "repeat": [text, times], "tail"}`;
//! with `"real"` the request goes to that (local) address through the real network code.

use ghread::Failure;
use ghread::net::{Ask, Hop, Https, Reply};
use serde_json::Value;
use std::cell::RefCell;
use std::io::{Cursor, Read};
use std::rc::Rc;
use std::time::Duration;

pub struct Pages {
    pages: Value,
    network: Https,
    /// `<accept> <address>` of every request.
    pub seen: Rc<RefCell<Vec<String>>>,
}

impl Pages {
    pub fn new(pages: Value, timeout: Duration) -> Self {
        Pages { pages, network: Https::new(timeout), seen: Rc::default() }
    }
}

impl Ask for Pages {
    fn ask(&self, url: &str, accept: &str) -> Result<Hop, Failure> {
        self.seen.borrow_mut().push(format!("{accept} {url}"));
        let text = |page: &Value, key: &str| page[key].as_str().unwrap_or_default().to_string();
        let pages = self.pages.as_array().map_or(&[][..], Vec::as_slice);
        let Some(page) = pages.iter().find(|page| url.starts_with(&text(page, "url"))) else {
            return Err(Failure::Raised("AssertionError"));
        };
        if let Some(address) = page["real"].as_str() {
            return self.network.ask(address, accept);
        }
        let start = match page["b64"].as_str() {
            Some(b64) => pytext::b64decode(b64).expect("the page is valid base64"),
            None => text(page, "body").into_bytes(),
        };
        let times = page["repeat"][1].as_u64().unwrap_or(0);
        let repeated = Repeat { unit: page["repeat"][0].as_str().unwrap_or_default().into(), at: 0, times };
        let body = Cursor::new(start).chain(repeated).chain(Cursor::new(text(page, "tail").into_bytes()));
        Ok(Hop {
            reply: Reply { status: page["code"].as_u64().unwrap_or(200) as u16, body: Box::new(body) },
            location: page["location"].as_str().map(|l| l.chars().map(|c| c as u8).collect()), // ISO-8859-1
        })
    }
}

/// The same text over and over, without holding it all in memory.
struct Repeat {
    unit: Vec<u8>,
    at: usize,
    times: u64,
}

impl Read for Repeat {
    fn read(&mut self, buffer: &mut [u8]) -> std::io::Result<usize> {
        if self.times == 0 {
            return Ok(0);
        }
        let copied = buffer.len().min(self.unit.len() - self.at);
        buffer[..copied].copy_from_slice(&self.unit[self.at..self.at + copied]);
        self.at += copied;
        if self.at == self.unit.len() {
            (self.at, self.times) = (0, self.times - 1);
        }
        Ok(copied)
    }
}
