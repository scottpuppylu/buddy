use crate::int::{MAX_DIGITS, is_whole};
use crate::value::number;
use serde::Serialize;
use serde_json::Value;
use serde_json::ser::{Formatter, Serializer};
use std::io;

/// What `json.loads` raised.
#[derive(Debug, PartialEq, Eq)]
pub enum LoadError {
    /// `ValueError`. Also for the three things Python takes although they are not JSON: `NaN`, `Infinity`, and half of
    /// a surrogate pair (which the old programs could not print again).
    Invalid,
    /// `RecursionError`: lists or objects nested deeper than Python's stack allows.
    TooDeep,
}

/// Python stops at 1,000 calls, and `json` needs four of them for itself.
const MAX_CALLS: usize = 996;

/// `json.loads(text)` in the main loop of a program, which is two calls deep: the file and its `main()`.
pub fn loads(text: &str) -> Result<Value, LoadError> {
    loads_at(text, 2)
}

/// `json.loads(text)` where the Python program was `calls` calls deep.
pub fn loads_at(text: &str, calls: usize) -> Result<Value, LoadError> {
    if depth(text) > MAX_CALLS - calls {
        return Err(LoadError::TooDeep);
    }
    let mut reader = serde_json::Deserializer::from_str(text);
    reader.disable_recursion_limit(); // its own limit is 128; depth() has checked already
    let value = serde::Deserialize::deserialize(&mut reader).map_err(|_| LoadError::Invalid)?;
    reader.end().map_err(|_| LoadError::Invalid)?;
    if text.len() > MAX_DIGITS && has_long_int(&value) {
        return Err(LoadError::Invalid);
    }
    Ok(value)
}

fn depth(text: &str) -> usize {
    let (mut now, mut deepest, mut in_string, mut escaped) = (0usize, 0, false, false);
    for b in text.bytes() {
        match b {
            _ if escaped => escaped = false,
            b'\\' if in_string => escaped = true,
            b'"' => in_string = !in_string,
            b'[' | b'{' if !in_string => {
                now += 1;
                deepest = deepest.max(now);
            }
            b']' | b'}' if !in_string => now = now.saturating_sub(1),
            _ => {}
        }
    }
    deepest
}

fn has_long_int(value: &Value) -> bool {
    match value {
        Value::Number(n) => {
            let text = n.to_string();
            is_whole(&text) && text.trim_start_matches('-').len() > MAX_DIGITS
        }
        Value::Array(items) => items.iter().any(has_long_int),
        Value::Object(map) => map.values().any(has_long_int),
        _ => false,
    }
}

/// `json.dumps(value, ensure_ascii=False)`
pub fn dumps(value: &impl Serialize) -> String {
    let mut out = Vec::new();
    value.serialize(&mut Serializer::with_formatter(&mut out, Python)).expect("JSON values always serialize");
    String::from_utf8(out).expect("serde_json writes UTF-8")
}

/// Python's default separators and number format; everything else serde_json already writes the same way.
struct Python;

impl Formatter for Python {
    fn begin_array_value<W: ?Sized + io::Write>(&mut self, out: &mut W, first: bool) -> io::Result<()> {
        if first { Ok(()) } else { out.write_all(b", ") }
    }

    fn begin_object_key<W: ?Sized + io::Write>(&mut self, out: &mut W, first: bool) -> io::Result<()> {
        if first { Ok(()) } else { out.write_all(b", ") }
    }

    fn begin_object_value<W: ?Sized + io::Write>(&mut self, out: &mut W) -> io::Result<()> {
        out.write_all(b": ")
    }

    fn write_number_str<W: ?Sized + io::Write>(&mut self, out: &mut W, text: &str) -> io::Result<()> {
        let text = number(text);
        out.write_all(if text.ends_with("inf") { text.replace("inf", "Infinity") } else { text }.as_bytes())
    }
}
