//! Stands in for git.exe in compare.py: says nothing for a minute, or with FAKEGIT_FAILS set, a lot at once and fails.

use std::io::{self, Write};

fn main() {
    if std::env::var_os("FAKEGIT_FAILS").is_none() {
        std::thread::sleep(std::time::Duration::from_secs(60));
        return;
    }
    // More than a pipe holds, on both; a reader that takes one after the other would wait forever.
    let _ = io::stdout().write_all(&[b'o'; 300_000]);
    let _ = io::stderr()
        .write_all(format!("\r\n fatal: {}結尾{}", "中".repeat(292), " and more".repeat(30_000)).as_bytes());
    std::process::exit(128);
}
