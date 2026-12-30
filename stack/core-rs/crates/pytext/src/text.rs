use crate::tables::DIGIT_ZEROS;
use percent_encoding::{AsciiSet, NON_ALPHANUMERIC, utf8_percent_encode};

/// `str.isspace()` for one character: like Rust's, plus the four separators U+001C to U+001F.
pub fn is_space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

/// `str.strip()`
pub fn strip(text: &str) -> &str {
    text.trim_matches(is_space)
}

/// `bytes.strip()`: ASCII white space only.
pub fn strip_bytes(line: &[u8]) -> &[u8] {
    let space = |b: &u8| matches!(b, b' ' | b'\t'..=b'\r');
    let start = line.iter().position(|b| !space(b)).unwrap_or(line.len());
    let end = line.iter().rposition(|b| !space(b)).map_or(start, |i| i + 1);
    &line[start..end]
}

/// The value of a decimal digit of any script, as `int()` and `\d` see it.
pub(crate) fn digit_value(c: char) -> Option<u8> {
    if c.is_ascii() {
        return c.to_digit(10).map(|d| d as u8);
    }
    let c = c as u32;
    let at = DIGIT_ZEROS.partition_point(|&zero| zero <= c);
    let zero = DIGIT_ZEROS[at.checked_sub(1)?];
    (c - zero < 10).then(|| (c - zero) as u8)
}

/// `\d` in a Python pattern on `str`: full-width and other scripts' digits count.
pub fn is_digit(c: char) -> bool {
    digit_value(c).is_some()
}

/// `text[:n]`
pub fn take_chars(text: &str, n: usize) -> &str {
    &text[..byte_at(text, n)]
}

/// Where character `n` starts; the end of the text when it is shorter.
fn byte_at(text: &str, n: usize) -> usize {
    if n >= text.len() {
        return text.len(); // a character is at least one byte
    }
    text.char_indices().nth(n).map_or(text.len(), |(at, _)| at)
}

/// `str.splitlines()`
pub fn splitlines(text: &str) -> Vec<&str> {
    let mut lines = Vec::new();
    let (mut start, mut chars) = (0, text.char_indices().peekable());
    while let Some((at, c)) = chars.next() {
        let mut end = at + c.len_utf8();
        match c {
            '\r' => {
                if let Some(&(next, '\n')) = chars.peek() {
                    chars.next();
                    end = next + 1;
                }
            }
            '\n' | '\u{b}' | '\u{c}' | '\u{1c}'..='\u{1e}' | '\u{85}' | '\u{2028}' | '\u{2029}' => {}
            _ => continue,
        }
        lines.push(&text[start..at]);
        start = end;
    }
    if start < text.len() {
        lines.push(&text[start..]);
    }
    lines
}

/// `bytes.decode("utf-8", "replace")`
pub fn decode_utf8(bytes: Vec<u8>) -> String {
    // from_utf8_lossy puts one U+FFFD per invalid piece, the same way Python does
    String::from_utf8(bytes).unwrap_or_else(|e| String::from_utf8_lossy(e.as_bytes()).into_owned())
}

/// One page of a long text, from character `start`. When there is more, the page ends with the `start` to ask for
/// next; it is cut after a line break if there is one in the second half of the page.
pub fn clip(text: &str, start: usize, limit: usize) -> String {
    let total = text.chars().count();
    if start > 0 && start >= total {
        return format!("（已經讀完了，全部共 {total} 字）");
    }
    let page = &text[byte_at(text, start)..];
    if start + limit >= total {
        return page.to_string();
    }
    let half = byte_at(page, limit / 2);
    let full = half + byte_at(&page[half..], limit - limit / 2);
    let cut = page[half..full].rfind('\n').map_or(full, |at| half + at + 1);
    let page = &page[..cut];
    let end = start + page.chars().count();
    format!(
        "{}\n…（還沒完：全部 {total} 字，後面還有 {} 字。接著讀就用同樣的參數再叫一次，加上 start={end}）",
        page.trim_end_matches('\n'),
        total - end
    )
}

const UNRESERVED: AsciiSet = NON_ALPHANUMERIC.remove(b'_').remove(b'.').remove(b'-').remove(b'~');
const WITH_SLASH: AsciiSet = UNRESERVED.remove(b'/');
const WITH_SPACE: AsciiSet = UNRESERVED.remove(b' ');

/// `urllib.parse.quote(text)`; `slash` tells whether `/` stays as it is (`safe="/"`, the default) or not (`safe=""`).
pub fn quote(text: &str, slash: bool) -> String {
    let set: &'static AsciiSet = if slash { &WITH_SLASH } else { &UNRESERVED };
    utf8_percent_encode(text, set).to_string()
}

/// `urllib.parse.quote_plus(text)`, which `urlencode` uses for every value.
pub fn quote_plus(text: &str) -> String {
    utf8_percent_encode(text, &WITH_SPACE).to_string().replace(' ', "+")
}
