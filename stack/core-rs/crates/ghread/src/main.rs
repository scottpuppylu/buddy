//! ghread.exe --repos <folder;folder> [--events-root <folder>]
//!
//! `--events-root` is where runtime\guard-events lives; without it (and without GUARD_EVENTS_LOG) blocks are only
//! written to stderr.

use ghread::{Ghread, net};
use guardlog::GuardLog;
use std::io;
use std::path::PathBuf;
use std::process::ExitCode;

fn main() -> ExitCode {
    let (mut repos, mut events_root) = (String::new(), None);
    let mut args = std::env::args().skip(1);
    while let Some(arg) = args.next() {
        match (arg.as_str(), args.next()) {
            ("--repos", Some(value)) => repos = value,
            ("--events-root", Some(value)) => events_root = Some(PathBuf::from(value)),
            _ => {
                eprintln!("usage: ghread --repos <folder;folder> [--events-root <folder>]");
                return ExitCode::from(2);
            }
        }
    }
    let custom = std::env::var("GUARD_EVENTS_LOG").ok();
    let log = GuardLog::new("ghread", custom.as_deref(), events_root.as_deref());
    let web = net::Follow(net::Https::new(net::HTTP_TIMEOUT));
    let tools = Ghread::new(&repos, log, Box::new(web));
    match mcpio::serve(&tools, io::stdin().lock(), io::stdout().lock()) {
        Ok(()) => ExitCode::SUCCESS,
        Err(_) => ExitCode::FAILURE, // whoever started us is gone
    }
}
