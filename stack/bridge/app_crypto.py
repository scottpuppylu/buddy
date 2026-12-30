"""夥伴 App 的加解密、配對、裝置金鑰。格式說明在 APP1_PROTOCOL.md，測試向量在 tests/app1_vectors.json。

加密格式不自創：信封用 JWE（RFC 7516，compact），alg=dir、enc=A256GCM，表頭整段算進驗證。
- 電腦端套件 jwcrypto（https://github.com/latchset/jwcrypto ，LGPL-3.0-or-later）＋ pyca/cryptography。
- 手機端 Kotlin 用 nimbus-jose-jwt，或直接用 Android 內建的 AES/GCM/NoPadding（向量兩種都驗得過）。
- typ 分「請求／回應／換網址」，照 RFC 8725 §3.11，拿 A 種的包冒充 B 種會被拒；htu、jti 這兩個欄位名取自 RFC 9449。
- 不看時間：每一支 API 重送都安全（見 APP1_PROTOCOL.md「重送」），手機時鐘不準也能用。

配對連結抄 DSH Go packages/dsh_remote/lib/src/gateway/pair_link.dart（commit b3922cc8，AGPL-3.0）的格式和檢查：
同樣的 v／k／s／n／a 五個欄位、base64url 要是標準寫法、金鑰要剛好 32 位元組。差別：k 在它那裡是公鑰，
這裡是只用來配對的對稱金鑰；配對成功後電腦另發一把長期金鑰，QR 照片外流也解不開之後的對話。

裝置金鑰存 runtime\\phone\\app1-devices.json，每把用 Windows DPAPI 包（dpapi_key）。不印、不記 log。
"""
import base64
import json
import logging
import os
import re
import secrets
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from jwcrypto import jwe, jwk
from jwcrypto.common import JWException

import dpapi_key
from her_name import HER

LOG = logging.getLogger("xl_app.crypto")
ALGS = ("dir", "A256GCM")
REQUEST, RESPONSE, ADDRESS = "xl1+req", "xl1+res", "xl1+addr"
KEY_BYTES = 32
HEADER_KEYS = {"alg", "enc", "kid", "typ", "htu", "jti"}
HEADER_MAX = 2048            # 表頭 base64url 的字數上限（正常不到 300）
PAIR_SECONDS = 300
PAIR_PREFIX = "pair."
ADDRESS_PATH = "addr"
SCHEME = "buddy"
DEVICES = Path(os.environ.get("XL_APP_DEVICES") or
               Path(__file__).resolve().parents[2] / "runtime" / "phone" / "app1-devices.json")
_B64 = re.compile(r"^[A-Za-z0-9_-]+$")


class Refused(Exception):
    """解不開或不是給這裡的包。一律同一種錯，不說原因給對方；why 只給 guard_events 記類型。"""

    def __init__(self, why):
        super().__init__(why)
        self.why = why


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64(text):
    """只收標準寫法（重新編回去要一模一樣），照 DSH Go 的 isCanonicalBase64Url。"""
    if not isinstance(text, str) or not _B64.match(text):
        raise ValueError("not base64url")
    data = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    if b64(data) != text:
        raise ValueError("not canonical base64url")
    return data


def new_key():
    return secrets.token_bytes(KEY_BYTES)


def _jwk(key):
    if not isinstance(key, (bytes, bytearray)) or len(key) != KEY_BYTES:
        raise ValueError("key must be 32 bytes")
    return jwk.JWK(kty="oct", k=b64(bytes(key)))


# ---------- 信封 ----------
def seal(key, kid, typ, path, payload, jti=None):
    """payload（可轉 JSON 的東西）→ JWE compact 字串。每次的 12 位元組亂數由 jwcrypto 產。"""
    header = {"alg": "dir", "enc": "A256GCM", "kid": kid, "typ": typ, "htu": path, "jti": jti or str(uuid.uuid4())}
    token = jwe.JWE(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
                    json.dumps(header, separators=(",", ":")), algs=list(ALGS))
    token.add_recipient(_jwk(key))
    return token.serialize(compact=True)


def peek(token):
    """只讀表頭（還沒驗證），拿 kid 去找金鑰。欄位多一個少一個、演算法不對、有壓縮都拒絕。"""
    if not isinstance(token, str) or token.count(".") != 4:
        raise Refused("format")
    first = token.partition(".")[0]
    if len(first) > HEADER_MAX:
        raise Refused("format")
    try:
        header = json.loads(unb64(first))
    except (ValueError, RecursionError):
        raise Refused("format") from None
    if not isinstance(header, dict) or set(header) != HEADER_KEYS or \
            not all(isinstance(value, str) for value in header.values()) or \
            (header["alg"], header["enc"]) != ALGS:
        raise Refused("format")
    return header


def open_sealed(key, token, typ, path, kid=None, jti=None):
    """驗證並解開，回 (payload, header)。用途、路徑、對方編號、（回應時）jti 對不上都算解不開。"""
    header = peek(token)
    if header["typ"] != typ or header["htu"] != path or (kid is not None and header["kid"] != kid) or \
            (jti is not None and header["jti"] != jti):
        raise Refused("binding")
    try:
        box = jwe.JWE(algs=list(ALGS))
        box.deserialize(token, _jwk(key))
        return json.loads(box.payload), header
    except (JWException, ValueError, RecursionError):
        raise Refused("decrypt") from None


# ---------- 配對連結 ----------
def pair_link(key, code, addresses, name=HER):
    """QR 和可複製的連結是同一串字。"""
    query = {"v": "1", "k": b64(key), "s": code, "n": name, "a": ",".join(addresses)}
    return f"{SCHEME}://pair?" + urlencode(query, quote_via=quote)


def parse_pair_link(text):
    """不是第 1 版配對連結就回 None。"""
    try:
        uri = urlsplit(str(text).strip())
        query = {name: values[0] for name, values in parse_qs(uri.query).items()}
        if uri.scheme.lower() != SCHEME or (uri.netloc or "").lower() != "pair" or query.get("v") != "1":
            return None
        key, code = unb64(query["k"]), query["s"]
        unb64(code)
    except (KeyError, ValueError):
        return None
    if len(key) != KEY_BYTES:
        return None
    addresses = [each.strip() for each in query.get("a", "").split(",") if valid_address(each.strip())]
    return {"key": key, "code": code, "name": query.get("n", ""), "addresses": addresses}


def valid_address(url):
    """https 網址，或測試用的本機 http。只有主機和埠，不收路徑、帳號、參數。"""
    try:
        uri = urlsplit(url)
        uri.port  # noqa: B018  # 壞的埠號會丟 ValueError
    except ValueError:
        return False
    if not uri.hostname or uri.username or uri.path or uri.query or uri.fragment:
        return False
    return uri.scheme == "https" or (uri.scheme == "http" and uri.hostname in ("127.0.0.1", "10.0.2.2"))


# ---------- 換網址 ----------
def address_token(device, url, number):
    """給某一支手機的新網址。number 只增不減，舊連結重播沒用。"""
    return seal(device["key"], device["id"], ADDRESS, ADDRESS_PATH, {"url": url, "n": int(number)})


def read_address(key, device_id, token, known_number):
    """手機端的判斷（參考實作，測試和假手機用）：驗不過、號碼沒有比較新、網址不合格 → None，不換。"""
    try:
        body, _header = open_sealed(key, token, ADDRESS, ADDRESS_PATH, kid=device_id)
        url, number = body["url"], int(body["n"])
    except (Refused, KeyError, TypeError, ValueError):
        return None
    if number <= known_number or not isinstance(url, str) or not valid_address(url):
        return None
    return {"url": url, "n": number}


# ---------- 裝置 ----------
class Devices:
    """配對過的手機。金鑰 DPAPI 包好才落地；移除後立刻失效。換 IP、多久沒開都不影響。"""

    def __init__(self, path=None, clock=time.time, wrap=None, unwrap=None):
        self.path = Path(path or DEVICES)
        self._clock = clock
        self._wrap = wrap or dpapi_key._wrap_key        # noqa: SLF001 - 同專案共用的 DPAPI 包裝
        self._unwrap = unwrap or dpapi_key._unwrap_key  # noqa: SLF001
        self._lock = threading.RLock()
        self._pairing = None
        self._rows = self._load()

    def _load(self):
        if not self.path.exists():
            return {}
        data = json.loads(self.path.read_text(encoding="utf-8"))  # 壞檔就讓它丟例外：不能當成「沒有裝置」再蓋掉
        rows = {}
        for row in data["devices"]:
            try:
                rows[row["id"]] = dict(row, key=self._unwrap(base64.b64decode(row["key"])))
            except (OSError, ValueError) as exc:
                LOG.error("app device key not readable (%s)", type(exc).__name__)
                rows[row["id"]] = dict(row, key=None, stored=row["key"])
        return rows

    def _save(self, rows):
        out = []
        for row in rows.values():
            stored = row.get("stored") or base64.b64encode(self._wrap(row["key"])).decode("ascii")
            out.append({**{k: v for k, v in row.items() if k != "stored"}, "key": stored})
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps({"v": 1, "devices": out}, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(temp, self.path)
        self._rows = rows

    def get(self, device_id):
        with self._lock:
            row = self._rows.get(device_id)
            return dict(row) if row and row["key"] else None

    def list(self):
        """給頁面看的，不含金鑰。"""
        with self._lock:
            return [{k: row[k] for k in ("id", "name", "paired_at")} for row in self._rows.values()]

    def ids(self):
        with self._lock:
            return list(self._rows)

    def remove(self, device_id):
        with self._lock:
            if device_id not in self._rows:
                return False
            self._save({key: row for key, row in self._rows.items() if key != device_id})
            return True

    def start_pairing(self, addresses, name=HER):
        """開一個 5 分鐘的配對，回 (連結, 到期時間)。再開一次，舊的就失效。只放記憶體。"""
        with self._lock:
            self._pairing = {"key": new_key(), "code": secrets.token_urlsafe(12), "install": None,
                             "until": self._clock() + PAIR_SECONDS}
            return (pair_link(self._pairing["key"], self._pairing["code"], addresses, name), self._pairing["until"])

    def pairing_key(self, kid):
        """kid 是不是現在這張 QR。過期的、別張的回 None。"""
        with self._lock:
            now = self._pairing
            if not now or self._clock() >= now["until"] or not secrets.compare_digest(
                    kid.encode("utf-8", "replace"), (PAIR_PREFIX + now["code"]).encode("utf-8")):
                return None
            return now["key"]

    def finish_pairing(self, install, name):
        """同一支手機（install 相同）在期限內重送，拿到同一個結果；別支手機用同一張 QR 回 None。"""
        with self._lock:
            now = self._pairing
            if not now or self._clock() >= now["until"]:
                return None
            if now["install"] is not None:
                return self.get(now["device"]) if now["install"] == install else None
            # 同一支手機重新配對：舊的那筆換掉，不留兩把金鑰
            rows = {key: row for key, row in self._rows.items() if row["install"] != install}
            row = {"id": "d." + secrets.token_urlsafe(12), "name": str(name or "")[:60], "install": install,
                   "paired_at": int(self._clock()), "key": new_key()}
            self._save({**rows, row["id"]: row})
            now.update(install=install, device=row["id"])
            return dict(row)
