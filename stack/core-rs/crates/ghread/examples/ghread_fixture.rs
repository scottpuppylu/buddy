//! Test only, never deployed: ghread with a pretend GitHub.
//!
//! ghread_fixture --repos <folders> --pages <file> --seen <file> --timeout-ms <n> [--events-root <folder>]

#[path = "support/pages.rs"]
mod pages;

use ghread::{Ghread, net};
use guardlog::GuardLog;
use std::collections::HashMap;
use std::io;
use std::path::Path;
use std::time::Duration;

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let args: HashMap<&str, &str> = args.as_chunks::<2>().0.iter().map(|[k, v]| (k.as_str(), v.as_str())).collect();
    let list = args.get("--pages").map(|file| std::fs::read_to_string(file).expect("--pages is a file"));
    let timeout = args.get("--timeout-ms").map_or(net::HTTP_TIMEOUT, |ms| Duration::from_millis(ms.parse().unwrap()));
    let web = pages::Pages::new(pytext::loads(list.as_deref().unwrap_or("[]")).expect("--pages is JSON"), timeout);
    let seen = web.seen.clone();

    let custom = std::env::var("GUARD_EVENTS_LOG").ok();
    let log = GuardLog::new("ghread", custom.as_deref(), args.get("--events-root").map(Path::new));
    let tools = Ghread::new(args.get("--repos").unwrap_or(&""), log, Box::new(net::Follow(web)));
    mcpio::serve(&tools, io::stdin().lock(), io::stdout().lock()).unwrap();
    if let Some(file) = args.get("--seen") {
        std::fs::write(file, seen.borrow().iter().map(|line| format!("{line}\n")).collect::<String>()).unwrap();
    }
}
