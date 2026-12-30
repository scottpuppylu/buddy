//! Python text behaviour that the replaced programs relied on.
//!
//! The Rust programs must answer byte for byte like the Python ones they replace, so the places where the two
//! languages differ are written down here once: lengths count characters, `str()` and `repr()` of JSON values,
//! `int()` on odd input, `strip`, `splitlines`, `json.dumps`, lenient base64, and URL splitting.
//! `tests/vectors.json` holds what the original Python answered (made by `tools/gen_vectors.py`).

mod b64;
mod int;
mod json;
mod tables;
mod text;
pub mod url;
mod value;

pub use b64::b64decode;
pub use int::{IntError, PyInt, int_of};
pub use json::{LoadError, dumps, loads, loads_at};
pub use text::{clip, decode_utf8, is_digit, is_space, quote, quote_plus, splitlines, strip, strip_bytes, take_chars};
pub use value::{is_empty, repr_of, str_of};
