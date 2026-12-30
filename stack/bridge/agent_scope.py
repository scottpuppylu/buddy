"""她讀網頁時一律不讀的「本機管理網址」清單。

目的（一句）：不讓她讀網頁時碰到本機服務的設定頁、管理 API、會改東西的網址（等於繞過權限改自己的系統）。
只對準這個目的：
- 只看本機（localhost、*.localhost、127.0.0.0/8、::1、0.0.0.0、包在 IPv6 裡的 127.x）＋下面列到的埠和路徑。
- 本機其他埠（例如 localhost:3000 的開發頁、:8080 的文件）照讀；其他內網（192.168.x、10.x）這張清單不管。
- 列到的服務也只擋寫入（POST 等）和管理路徑；/health、設定頁的唯讀頁、圖表照讀。
- 被擋回規則名（RULES 的 key），呼叫端記「規則名＋類型」，不記網址內容。

抄誰：主機判斷照 webread_mcp.is_public_ip 的拆法（IPv4 包在 IPv6 裡要拆開再看）；路徑正規化照 OWASP SSRF
Prevention Cheat Sheet（先解碼、去掉 ./..、再比對，CC BY-SA 4.0，只參考做法）。端點清單是把程式裡的路由列一遍的結果。
這支只是清單和判斷函式；真的擋在讀網頁的工具裡（webread_mcp.ScopeBlocked）。
"""
from __future__ import annotations

import ipaddress
import posixpath
from urllib.parse import unquote, urlsplit

from her_name import HER

WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# 規則名 → (埠, 擋哪些方法（None＝全部方法）, 路徑前綴（空＝整個埠）, 目的)
RULES = {
    "bridge_write": (18791, WRITE_METHODS, ("",), f"bridge（{HER}和設定頁後端）的寫入"),
    "bridge_panel_api": (18791, None, ("/panel/api",), "設定頁管理 API（讀也可能帶金鑰或改狀態）"),
    "bridge_webhooks": (18791, None, ("/webhooks",), "webhook 入口（假冒別人傳訊息）"),
    "dsh_write": (18792, WRITE_METHODS, ("",), "DSH 主服務的寫入（開工作、改設定）"),
    "dsh_admin": (18792, None, ("/config", "/profiles"), "DSH 設定和 profile（含工具表）"),
    "xlhost_write": (15950, WRITE_METHODS, ("",), "xl-host 的寫入（送訊息、改記憶）"),
    "xlhost_outbox": (15950, None, ("/outbox",), "xl-host 待送訊息（GET 會把訊息標成已取走）"),
}


_LOCAL_NAMES = ("localhost",)


def is_local_host(host: str) -> bool:
    """這個主機是不是「這台電腦自己」。內網其他機器不算。"""
    host = str(host or "").strip("[]").rstrip(".").lower().split("%", 1)[0]
    if not host:
        return False
    if host in _LOCAL_NAMES or host.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if ip.version == 6:
        inner = ip.ipv4_mapped or ip.sixtofour
        if inner is not None:
            return is_local_host(str(inner))
    return ip.is_loopback or ip.is_unspecified


def _path(raw: str) -> str:
    """解碼兩次（擋 %252F 這類）、統一斜線、去掉 . 和 ..；回小寫、開頭有 /。"""
    text = unquote(unquote(raw or "/")).replace("\\", "/")
    norm = posixpath.normpath("/" + text.lstrip("/"))
    return "/" if norm in (".", "//") else norm.lower()


def _under(path: str, prefix: str) -> bool:
    return not prefix or path == prefix or path.startswith(prefix.rstrip("/") + "/")


def admin_block(url: str, method: str = "GET") -> str:
    """擋的話回規則名，不擋回 ""。只判斷這張清單；網址格式錯、非 http(s) 交給原本的網址檢查。"""
    try:
        parts = urlsplit(str(url or "").strip())
        port = parts.port
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https") or not is_local_host(parts.hostname or ""):
        return ""
    port = port or (443 if parts.scheme.lower() == "https" else 80)
    method = str(method or "GET").upper()
    path = _path(parts.path)
    for name, (rule_port, methods, prefixes, _why) in RULES.items():
        if port != rule_port or (methods is not None and method not in methods):
            continue
        if any(_under(path, p) for p in prefixes):
            return name
    return ""
