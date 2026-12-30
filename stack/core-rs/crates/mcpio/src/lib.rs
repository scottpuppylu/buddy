//! MCP over stdio: one JSON-RPC 2.0 message per line in, at most one per line out.
//!
//! The answers are the ones the Python programs gave, including the odd ones: a message without an `id` is never
//! answered, and `initialize` returns whatever protocol version the client asked for.

use serde_json::{Map, Value, json};
use std::io::{self, BufRead, Write};
use std::panic::{AssertUnwindSafe, catch_unwind};

const DEFAULT_PROTOCOL: &str = "2025-06-18";

/// The tools of one program.
pub trait Tools {
    /// `serverInfo.name`
    const NAME: &'static str;

    /// What `tools/list` returns.
    fn list(&self) -> &Value;

    fn has(&self, name: &str) -> bool;

    /// Runs a tool that `has` knows. A failure is an answer too.
    fn call(&self, name: &str, args: &Map<String, Value>) -> Answer;
}

/// What a tool says, and whether that is an error.
#[derive(Debug, PartialEq, Eq)]
pub struct Answer {
    pub text: String,
    pub is_error: bool,
}

/// Where the Python programs ended in an exception (for example `params` that is a list): answered with -32603.
struct Internal;

/// Answers messages until the input ends.
pub fn serve<T: Tools>(tools: &T, mut input: impl BufRead, mut output: impl Write) -> io::Result<()> {
    let mut line = Vec::new();
    loop {
        line.clear();
        if input.read_until(b'\n', &mut line)? == 0 {
            return Ok(());
        }
        if let Some(reply) = answer_line(tools, &line) {
            output.write_all((pytext::dumps(&reply) + "\n").as_bytes())?;
            output.flush()?;
        }
    }
}

fn answer_line<T: Tools>(tools: &T, line: &[u8]) -> Option<Value> {
    let line = pytext::strip_bytes(line);
    if line.is_empty() {
        return None;
    }
    let message = std::str::from_utf8(line).ok().and_then(|text| pytext::loads(text).ok());
    let Some(message) = message else {
        return Some(error(&Value::Null, -32700, "Parse error"));
    };
    // A bug in a tool must not end the program: the next message is still answered.
    match catch_unwind(AssertUnwindSafe(|| handle(tools, &message))) {
        Ok(Ok(reply)) => reply,
        Ok(Err(Internal)) | Err(_) => Some(error(&message["id"], -32603, "Internal error")),
    }
}

fn handle<T: Tools>(tools: &T, message: &Value) -> Result<Option<Value>, Internal> {
    let Value::Object(message) = message else {
        return Ok(Some(error(&Value::Null, -32600, "Invalid Request")));
    };
    let id = match message.get("id") {
        None | Some(Value::Null) => return Ok(None),
        Some(id) => id,
    };
    let method = message.get("method").unwrap_or(&Value::Null);
    let param = |name: &str| match message.get("params") {
        Some(Value::Object(params)) => Ok(params.get(name).unwrap_or(&Value::Null)),
        Some(other) if !pytext::is_empty(other) => Err(Internal),
        _ => Ok(&Value::Null),
    };
    let result = match method.as_str() {
        Some("initialize") => {
            let version = param("protocolVersion")?.as_str().filter(|v| !v.is_empty()).unwrap_or(DEFAULT_PROTOCOL);
            json!({
                "protocolVersion": version,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": T::NAME, "version": "1.0.0"},
            })
        }
        Some("ping") => json!({}),
        Some("tools/list") => json!({"tools": tools.list()}),
        Some("tools/call") => {
            let name = param("name")?;
            if name.is_array() || name.is_object() {
                return Err(Internal); // unhashable in Python
            }
            let Some(known) = name.as_str().filter(|n| tools.has(n)) else {
                return Ok(Some(error(id, -32602, &format!("Unknown tool: {}", pytext::str_of(name)))));
            };
            let none = Map::new();
            let answer = tools.call(known, param("arguments")?.as_object().unwrap_or(&none));
            json!({"content": [{"type": "text", "text": answer.text}], "isError": answer.is_error})
        }
        _ => return Ok(Some(error(id, -32601, &format!("Method not found: {}", pytext::str_of(method))))),
    };
    Ok(Some(json!({"jsonrpc": "2.0", "id": id, "result": result})))
}

fn error(id: &Value, code: i32, message: &str) -> Value {
    json!({"jsonrpc": "2.0", "id": id, "error": {"code": code, "message": message}})
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Demo(Value);

    impl Tools for Demo {
        const NAME: &'static str = "demo";
        fn list(&self) -> &Value {
            &self.0
        }
        fn has(&self, name: &str) -> bool {
            matches!(name, "echo" | "crash")
        }
        fn call(&self, name: &str, args: &Map<String, Value>) -> Answer {
            assert_ne!(name, "crash", "a bug in a tool");
            Answer { text: pytext::dumps(args), is_error: false }
        }
    }

    fn run(input: &str) -> Vec<String> {
        let mut out = Vec::new();
        serve(&Demo(json!([])), input.as_bytes(), &mut out).unwrap();
        String::from_utf8(out).unwrap().lines().map(String::from).collect()
    }

    #[test]
    fn a_crash_is_answered_and_the_next_message_still_works() {
        let out = run(concat!(
            r#"{"id": 7, "method": "tools/call", "params": {"name": "crash"}}"#,
            "\n",
            r#"{"id": 8, "method": "ping"}"#
        ));
        assert_eq!(
            out,
            [
                r#"{"jsonrpc": "2.0", "id": 7, "error": {"code": -32603, "message": "Internal error"}}"#,
                r#"{"jsonrpc": "2.0", "id": 8, "result": {}}"#,
            ]
        );
    }

    #[test]
    fn arguments_that_are_not_an_object_count_as_none() {
        let out = run(r#"{"id": 1, "method": "tools/call", "params": {"name": "echo", "arguments": [1]}}"#);
        assert!(out[0].contains(r#""text": "{}""#), "{}", out[0]);
    }
}
