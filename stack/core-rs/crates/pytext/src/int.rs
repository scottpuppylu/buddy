use crate::text::digit_value;
use serde_json::Value;
use std::fmt;

/// Python refuses to turn longer digit strings into a number.
pub(crate) const MAX_DIGITS: usize = 4300;

/// What `int()` raised.
#[derive(Debug, PartialEq, Eq)]
pub enum IntError {
    /// `TypeError` or `ValueError`: the programs treat both as "no usable number".
    NotANumber,
    /// `OverflowError`: an infinite float such as `1e999`. The programs do not expect this one.
    Overflow,
}

/// A whole number of any size, kept as text: the programs only compare it with small limits, add one, or print it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PyInt {
    negative: bool,
    digits: String, // no leading zeros
}

impl PyInt {
    fn new(negative: bool, digits: &str) -> Self {
        let digits = digits.trim_start_matches('0');
        let digits = if digits.is_empty() { "0" } else { digits };
        PyInt { negative: negative && digits != "0", digits: digits.to_string() }
    }

    /// `max(low, min(high, n))`
    pub fn clamp(&self, low: u64, high: u64) -> u64 {
        match self.digits.parse::<u64>() {
            _ if self.negative => low,
            Ok(n) => n.clamp(low, high),
            Err(_) => high, // more than 64 bits
        }
    }

    /// `max(1, n)`
    pub fn at_least_one(self) -> Self {
        if self.negative || self.digits == "0" { PyInt::from(1) } else { self }
    }

    /// `n + 1`, for a number that is not negative.
    pub fn plus_one(&self) -> Self {
        debug_assert!(!self.negative);
        let kept = self.digits.trim_end_matches('9');
        let nines = self.digits.len() - kept.len();
        let mut digits = match kept.as_bytes().last() {
            Some(last) => format!("{}{}", &kept[..kept.len() - 1], last - b'0' + 1),
            None => "1".to_string(),
        };
        digits.extend(std::iter::repeat_n('0', nines));
        PyInt { negative: false, digits }
    }
}

impl From<u32> for PyInt {
    fn from(n: u32) -> Self {
        PyInt { negative: false, digits: n.to_string() }
    }
}

impl fmt::Display for PyInt {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}{}", if self.negative { "-" } else { "" }, self.digits)
    }
}

/// `int(value)` for anything JSON can hold.
pub fn int_of(value: &Value) -> Result<PyInt, IntError> {
    match value {
        Value::Bool(b) => Ok(PyInt::from(u32::from(*b))),
        Value::Number(n) => {
            let text = n.to_string();
            if is_whole(&text) {
                let (negative, digits) = split_sign(&text);
                return Ok(PyInt::new(negative, digits));
            }
            let float = as_float(&text);
            if float.is_infinite() {
                return Err(IntError::Overflow);
            }
            let text = format!("{:.0}", float.trunc()); // the exact value, not rounded to 17 digits
            let (negative, digits) = split_sign(&text);
            Ok(PyInt::new(negative, digits))
        }
        Value::String(s) => parse(s).ok_or(IntError::NotANumber),
        Value::Null | Value::Array(_) | Value::Object(_) => Err(IntError::NotANumber),
    }
}

/// A JSON number without fraction or exponent is an `int` in Python, everything else a `float`.
pub(crate) fn is_whole(number: &str) -> bool {
    !number.contains(['.', 'e', 'E'])
}

pub(crate) fn as_float(number: &str) -> f64 {
    number.parse().expect("a JSON number is a valid float")
}

fn split_sign(text: &str) -> (bool, &str) {
    text.strip_prefix('-').map_or((false, text), |rest| (true, rest))
}

/// `int(str)`: spaces around it, a sign, single underscores between digits, digits of any script.
fn parse(text: &str) -> Option<PyInt> {
    // For ASCII text int() skips only ASCII white space; otherwise every Unicode space counts, but the separators
    // U+001C to U+001F never do.
    let ascii = text.is_ascii();
    let space = |c: char| if ascii { matches!(c, ' ' | '\t'..='\r') } else { c.is_whitespace() };
    let text = text.trim_matches(space);
    let (negative, body) = match text.as_bytes().first()? {
        b'-' => (true, &text[1..]),
        b'+' => (false, &text[1..]),
        _ => (false, text),
    };
    let (mut digits, mut after_digit) = (String::new(), false);
    for c in body.chars() {
        match digit_value(c) {
            Some(d) => digits.push(char::from(b'0' + d)),
            None if c == '_' && after_digit => {
                after_digit = false;
                continue;
            }
            None => return None,
        }
        after_digit = true;
    }
    (after_digit && digits.len() <= MAX_DIGITS).then(|| PyInt::new(negative, &digits))
}
