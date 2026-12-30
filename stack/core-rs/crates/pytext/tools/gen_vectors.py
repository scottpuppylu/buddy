"""Writes what Python answers for hand-picked and random inputs; tests/vectors.rs checks that Rust answers the same.

Run:  python -X utf8 tools/gen_vectors.py                        -> tests/vectors.json (committed)
      python -X utf8 tools/gen_vectors.py --per 20000 --seed 7 --out big.json    then set PYTEXT_VECTORS=big.json
"""
import argparse
import base64
import importlib.util
import json
import random
import sys
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve()
opts = argparse.ArgumentParser()
opts.add_argument("--per", type=int, default=120)
opts.add_argument("--seed", type=int, default=1)
opts.add_argument("--out", type=Path, default=HERE.parents[1] / "tests" / "vectors.json")
opts.add_argument("--clip-from", type=Path, default=HERE.parents[5] / "stack" / "bridge" / "ghread_mcp.py")
opts = opts.parse_args()
R = random.Random(opts.seed)

ODD = list("\t\n\x0b\x0c\r\x1c\x1d\x1e\x1f \x85\xa0\u1680\u2000\u200a\u200b\u2028\u2029\u202f\u205f\u3000\ufeff\x00\x07\x7f\xad"
           "'\"\\/=_+-.%?#@:;[]{}<>&~*|0123456789５٣߀๙aZéßİΣς中文字😀👨\u200d👩\ue000\U0010ffff\u0301Ⅷ²①K℀／：")
WORDS = ["https", "http", "://", "//", "api.github.com", "raw.githubusercontent.com", "github.com", "..", ".", "/", "a", "b;p", "?q=1", "#f",
         ":443", ":8443", ":", "user@", "[::1]", "[v1.a]", "[", "]", "%20", " ", "HTTPS", "中", "/repos/a/b"]


def text(longest=12):
    return "".join(R.choice(ODD) for _ in range(R.randint(0, longest)))


def number():
    k = R.randint(0, 5)
    if k == 0:
        return str(R.randint(-10**6, 10**6))
    if k == 1:
        return str(R.randint(-10**40, 10**40))
    if k == 2:
        return f"{R.uniform(-1, 1) * 10 ** R.randint(-25, 25)!r}"
    if k == 3:
        return f"{R.randint(-9, 9)}.{R.randint(0, 999)}E{R.choice(['', '+', '-'])}{R.randint(0, 40)}"
    if k == 4:
        return f"{R.randint(1, 9)}e{R.randint(300, 420)}"
    return R.choice(["-0", "0", "-0.0", "0.0", "1e-400", "1e999", "-1e999", "1e16", "1e15", "9999999999999998.0", "0.0001", "0.00001",
                     "5e-324", "1.7976931348623157e308", "3.9", "-3.9", "2.5", "1E5", "123456789012345680.0"])


def raw_json(depth=0):
    k = R.randint(0, 7 if depth < 3 else 4)
    if k == 0:
        return R.choice(["null", "true", "false"])
    if k in (1, 2):
        return number()
    if k in (3, 4):
        return json.dumps(text(), ensure_ascii=R.random() < 0.3)
    sep = R.choice([",", ", ", " ,\n"])
    if k in (5, 6):
        return "[" + sep.join(raw_json(depth + 1) for _ in range(R.randint(0, 3))) + "]"
    return "{" + sep.join(f"{json.dumps(R.choice(['a', 'b', '', '鍵', text(3)]))}{R.choice([':', ' : '])}{raw_json(depth + 1)}"
                          for _ in range(R.randint(0, 3))) + "}"


def damaged_json():
    s = raw_json()
    for _ in range(R.randint(1, 2)):
        at = R.randint(0, len(s))
        s = s[:at] + R.choice(['"', ",", "}", "]", "[", "\\", "\\u12", "\\x", "\n", "\x01", "01", ".", "e", "-", "+", " ", "\ufeff", "tru", "'"]) + s[at + R.randint(0, 1):]
    return s


def attempt(make):
    try:
        return make()
    except (ValueError, TypeError, OverflowError) as exc:
        kind = "OverflowError" if isinstance(exc, OverflowError) else "error"
        return {"error": kind}


def reject(name):
    raise ValueError(name)


def pairs(items):
    json.dumps(items, ensure_ascii=False).encode("utf-8")  # half of a surrogate pair, even in a key that is replaced later
    return dict(items)


def loads(raw):
    """NaN, Infinity and half surrogate pairs are refused on purpose."""
    return json.loads(raw, parse_constant=reject, object_pairs_hook=pairs)


def split(url):
    parts = urllib.parse.urlsplit(url)
    return [*parts, (parts.hostname or "").lower(), attempt(lambda: parts.port)]


spec = importlib.util.spec_from_file_location("ghread_mcp", opts.clip_from)
clip = None
if opts.clip_from.is_file():
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    clip = module.clip


def b64():
    raw = base64.b64encode(bytes(R.randrange(256) for _ in range(R.randint(0, 12)))).decode()
    chars = list(raw)
    for _ in range(R.randint(0, 3)):
        at = R.randint(0, len(chars))
        chars[at:at + R.randint(0, 1)] = R.choice(["=", "==", "\n", " ", "-", "_", "A", "é", "", "Q"])
    return "".join(chars)


def broken_utf8():
    out = bytearray()
    for _ in range(R.randint(0, 6)):
        piece = R.choice("a中é😀\u0800\uffff\U0010ffff").encode()
        out += piece[: R.randint(1, len(piece))]
        if R.random() < 0.4:
            out.append(R.choice([0x80, 0xBF, 0xC0, 0xC1, 0xE0, 0xED, 0xA0, 0xF0, 0xF4, 0x90, 0xF5, 0xFF]))
    return bytes(out)


def url():
    return "".join(R.choice(WORDS) if R.random() < 0.8 else text(2) for _ in range(R.randint(0, 7)))


INTS = ["5", " 5 ", "５", "+5", "-5", "- 5", "+-5", "1_000", "1__0", "_1", "1_", "0_5", "007", "", " ", "3.9", "0x10", "1e3", "\x1c5", "\x1c５", "５\x1f",
        "\u30005", "5\u2028", "\x85" "5", "5\x00", "٣٤", "5５", "²", "Ⅷ", "9" * 4300, "9" * 4301, "-" + "9" * 4300, "0" * 4301, "1_" * 4300 + "1", "\ufeff5", "+", "-0"]
OLD_LIMIT = 40

CASES = {
    "strip": (lambda: text(), str.strip, [" a ", "\x1ca\x1f", "\u200ba", "\ufeffa"]),
    "splitlines": (lambda: text(), str.splitlines, ["", "\n", "a\r\nb\rc\x85d\u2028e", "a\n\n", "\r\r\n\n"]),
    "str": (raw_json, lambda s: str(loads(s)), ['"a\'b"', "[\"a'b\"]", "[\"a'b\\\"c\"]", '{"a": [1, 2.0, null, true]}', '["\\u00ad\\u200b中😀"]', "{}", "[]"]),
    "repr": (raw_json, lambda s: repr(loads(s)), ['""', '"\\u0000\\u007f\\u0085\\ue000"', '"\\\\"']),
    "empty": (raw_json, lambda s: not loads(s), ["0", "0.0", "-0.0", "1e-400", '""', "[]", "{}", "false", "null", "[0]"]),
    "dumps": (raw_json, lambda s: json.dumps(loads(s), ensure_ascii=False), ["577832084312547.25", "-652525935180051.2", "28083284773725.8125", "0.1", "123456789012345680.0", "1e22", "1e23",
                                                                             '{"a":1,"b":2,"a":3}', '"\\u007f\\u2028\\b\\f\\/"', "1e999", "[" * 200 + "]" * 200,
                                                                             "9" * 4300, "-" + "9" * 4300]),
    "loads": (damaged_json, lambda s: json.dumps(loads(s), ensure_ascii=False), ["", " ", "\ufeff1", "1 2", "[1,]", "01", "1.", ".5", "-", "'a'", "\u00a01", '"\t"', "9" * 4301,
                                                                                 "[" + "9" * 4301 + "]", "1.0" + "0" * 5000, "nul", '{"a"}', '{1:2}', "\x0c1"]),
    "int": (raw_json, lambda s: str(int(loads(s))), [json.dumps(s) for s in INTS] + ["true", "false", "null", "[1]", "{}", "1e300", "1e999", "-1e999", "3.9", "-0.5"]),
    "decode": (lambda: broken_utf8().hex(), lambda h: bytes.fromhex(h).decode("utf-8", "replace"), ["e282", "eda080", "f0808080", "c0af", "f4908080", "e4b8ade4b8"]),
    "b64": (b64, lambda s: base64.b64decode(s).hex(), ["QQ", "QQ=", "QQ==", "QQ==QQ==", "Q", "QUI", "QUI=", "QUJD\nRA==", "=QQ==", "Q=Q=", "QQ=Q=", "QR==", "é", "", "====", "QUJDR", "QQ\n="]),
    "quote": (text, lambda s: urllib.parse.quote(s), ["a b/中.txt", "~-_."]),
    "quote_all": (text, lambda s: urllib.parse.quote(s, safe=""), ["v1/x", "HEAD^"]),
    "quote_plus": (text, lambda s: urllib.parse.quote_plus(s), ["a b/中+:", "2026-01-01T00:00:00+08:00"]),
    "urlsplit": (url, split, ["https://api.github.com", "HTTPS://API.GitHub.com:443/x", "https://a:b@api.github.com/", "https://api.github.com:/", "https://api.github.com:99999/",
                              "https://api.github.com:4４3/", "https://[::1]/", "https://[1.2.3.4]/", "https://[::1%25]/", "https://a℀b/", " \x01https://api.github.com\t/x\n"]),
    "urljoin": (lambda: ["https://api.github.com/" + url(), url()], lambda pair: urllib.parse.urljoin(*pair),
                [["https://api.github.com/a/b;p?q#f", u] for u in ("", "c", "/c", "../c", "../../../c", "./", "..", "?x", "#y", ";z", "//raw.githubusercontent.com/z", "http://e/x", "c//d", "a//b/..")]),
}
if clip:
    CASES["clip"] = (lambda: ["".join(R.choice("中a\n😀") for _ in range(R.randint(0, 90))), R.randint(0, 60)], lambda a: clip(a[0], a[1], OLD_LIMIT),
                     [["a" * 40, 0], ["a" * 41, 0], ["中" * 41, 0], ["中" * 41, 41], ["中" * 41, 40], ["", 0], ["", 5], ["a" * 20 + "\n" + "b" * 60, 0], ["a" * 19 + "\n" + "b" * 60, 0],
                      ["a" * 38 + "\n\n" + "b" * 60, 0]])

out = []
for name, (make, answer, picked) in CASES.items():
    for given in [*picked, *(make() for _ in range(opts.per))]:
        result = attempt(lambda: answer(given))
        try:
            json.dumps([given, result], ensure_ascii=False).encode("utf-8")
        except UnicodeEncodeError:
            continue  # half of a surrogate pair: refused on purpose
        out.append([name, given, result])
opts.out.write_text("[\n" + ",\n".join(json.dumps(row, ensure_ascii=False) for row in out) + "\n]\n", encoding="utf-8", newline="\n")
print(len(out), "vectors from Python", sys.version.split()[0], opts.out.stat().st_size, "bytes")
