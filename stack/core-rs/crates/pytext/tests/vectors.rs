//! Compares with what the original Python answered (tests/vectors.json, made by tools/gen_vectors.py).

use pytext::{IntError, url};
use serde_json::{Value, json};

fn error(kind: &str) -> Value {
    json!({ "error": kind })
}

fn load(text: &str) -> Value {
    pytext::loads(text).expect("the vector is valid JSON")
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

fn unhex(text: &str) -> Vec<u8> {
    (0..text.len()).step_by(2).map(|i| u8::from_str_radix(&text[i..i + 2], 16).unwrap()).collect()
}

fn answer(name: &str, given: &Value) -> Value {
    let text = given.as_str().unwrap_or_default();
    match name {
        "strip" => json!(pytext::strip(text)),
        "splitlines" => json!(pytext::splitlines(text)),
        "str" => json!(pytext::str_of(&load(text))),
        "repr" => json!(pytext::repr_of(&load(text))),
        "empty" => json!(pytext::is_empty(&load(text))),
        "dumps" => json!(pytext::dumps(&load(text))),
        "loads" => pytext::loads(text).map_or(error("error"), |v| json!(pytext::dumps(&v))),
        "int" => match pytext::int_of(&load(text)) {
            Ok(n) => json!(n.to_string()),
            Err(IntError::NotANumber) => error("error"),
            Err(IntError::Overflow) => error("OverflowError"),
        },
        "decode" => json!(pytext::decode_utf8(unhex(text))),
        "b64" => pytext::b64decode(text).map_or(error("error"), |bytes| json!(hex(&bytes))),
        "quote" => json!(pytext::quote(text, true)),
        "quote_all" => json!(pytext::quote(text, false)),
        "quote_plus" => json!(pytext::quote_plus(text)),
        "urlsplit" => match url::urlsplit(text) {
            Err(url::Invalid) => error("error"),
            Ok(s) => {
                let (host, port) = (s.hostname(), s.port().map_or(error("error"), |p| json!(p)));
                json!([s.scheme, s.netloc, s.path, s.query, s.fragment, host, port])
            }
        },
        "urljoin" => {
            url::urljoin(given[0].as_str().unwrap(), given[1].as_str().unwrap()).map_or(error("error"), |u| json!(u))
        }
        "clip" => json!(pytext::clip(given[0].as_str().unwrap(), given[1].as_u64().unwrap() as usize, 40)),
        other => panic!("no such vector kind: {other}"),
    }
}

#[test]
fn same_as_python() {
    let path = std::env::var("PYTEXT_VECTORS")
        .unwrap_or_else(|_| concat!(env!("CARGO_MANIFEST_DIR"), "/tests/vectors.json").to_string());
    let rows = load(&std::fs::read_to_string(path).unwrap());
    let rows = rows.as_array().unwrap();
    assert!(rows.len() > 1500, "only {} vectors", rows.len());
    let mut wrong = Vec::new();
    for row in rows {
        let (name, given, expected) = (row[0].as_str().unwrap(), &row[1], &row[2]);
        let got = answer(name, given);
        // compared as text: Value's own == treats 1 and 1.0 written differently as different anyway
        if pytext::dumps(&got) != pytext::dumps(expected) {
            wrong.push(format!("{name} {given}\n  python {expected}\n  rust   {got}"));
        }
    }
    assert!(wrong.is_empty(), "{} of {} differ\n{}", wrong.len(), rows.len(), wrong[..wrong.len().min(12)].join("\n"));
    println!("{} vectors", rows.len());
}

#[test]
fn adding_one_to_a_page_number() {
    for (n, next) in [("0", "1"), ("9", "10"), ("1099", "1100"), ("99999999999999999999", "100000000000000000000")] {
        assert_eq!(pytext::int_of(&load(n)).unwrap().plus_one().to_string(), next);
    }
}

/// Measured with the earlier Python version: its main loop reads 994 levels, an answer from GitHub (four calls further in) 990.
#[test]
fn as_deep_as_python_reads() {
    let nested = |levels: usize| "[".repeat(levels) + &"]".repeat(levels);
    assert!(pytext::loads(&nested(994)).is_ok());
    assert_eq!(pytext::loads(&nested(995)), Err(pytext::LoadError::TooDeep));
    assert!(pytext::loads_at(&nested(990), 6).is_ok());
    assert_eq!(pytext::loads_at(&nested(991), 6), Err(pytext::LoadError::TooDeep));
}
