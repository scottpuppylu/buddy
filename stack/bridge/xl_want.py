"""她想跟他要的，和她自己能調的設定。

- 「我想跟他要的」帳（表 xl_want）：想要什麼都能記，用自己的話寫，不加格式要求。工具 ask_him：ask／list／drop。
- 她能自己調的設定（WHITELIST）：桌寵動作、說話快慢、興趣門檻這類隨時退得回去的。工具 my_settings：list／set，
  不用先問他。範圍就是設定頁原本的選項。每次改都寫進 line_inner.set_setting（source="her:my_settings"）：誰改的、從多少到多少、
  她寫的理由都在改變帳；設定頁列得出來、按一下就改回去。設定 selftune 關掉就全部收回。

- 程式只比對設定代號，不看她說什麼。
- 他說過的原話（he_said、speaking、own_lines）給別的工具核對用：引用（>）別人的那幾行不算他說的。

做法來源：專案自己的設計，沒有抄程式碼。
"""
import importlib
import json
import logging
import sqlite3
import time
import unicodedata


LOG = logging.getLogger("line.xl_want")

SETTINGS = {
    "selftune": ("她可以自己調自己的一些設定", ("on", "off"), "on"),
}
HINTS = {
    "selftune": "桌寵動作、說話快慢、興趣門檻這類隨時改得回來的，她想調就調，每次都記下從多少改到多少和她的理由，下面列得出來、按一下就改回去。"
                "關＝全部收回。花費、權限、模型、公開發文這些本來就不在裡面",
}
# 鍵 → (類別, 模組, 模組裡的名字)。類別只用在擋下紀錄；範圍就是設定頁原本的選項，她調不出設定頁以外的值。
WHITELIST = {
    "life_really_mode": ("life", "xl_life", "life_really_mode"),
    "selfview_n": ("life", "self_view", "selfview_n"),
    **{k: ("reach", "xl_reach", k) for k in ("life_morning_mode",)},
    **{k: ("interest", "xl_interest", k) for k in (
        "interest_window_days", "interest_up_n", "interest_up_days")},
    "mind_scene_max": ("mind", "xl_mind", "mind_scene_max"),
    **{k: ("mood", "line_mood", k) for k in (
        "mood_quiet_days", "mood_wait_cap_min", "mood_pet_reaction_ttl_seconds")},
    **{"pet_" + k: ("pet", "line_pet_presence", k) for k in (
        "self_act", "self_move", "self_line", "self_idle", "self_every", "self_hourly",
        "idle_weights", "mood_idle", "mood_stay", "n1_corner", "n1_walk", "tts_speed")},
    **{k: ("talk", "discord_routes", k) for k in (
        "discord_react", "discord_rp_profile", "discord_rp_cps", "discord_rp_read_max")},
    **{k: ("talk", "reply_pacing", k) for k in ("quote_reply", "quote_level")},
    **{k: ("talk", "line_deliver", k) for k in ("chat_split_mode", "chat_parts")},
}


def panel_op(key):
    """這個設定在設定頁的代號（改回去走原本那條路）。"""
    if key.startswith("pet_"):
        return "pet_s_" + key[4:]
    return {"quote_reply": "rp_quote_reply", "quote_level": "rp_quote_level", "chat_parts": "dlv_chat_parts",
            "chat_split_mode": "dlv_chat_split_mode"}.get(key, key)


# ---------- 設定（和其他模組同一種寫法） ----------
def setting(db, sender, name):
    default = SETTINGS[name][2]
    if db is None:
        return default
    try:
        import line_inner  # noqa: PLC0415
        value = str(line_inner.setting(db, sender, name, default))
    except Exception:  # noqa: BLE001
        return default
    return value if value in SETTINGS[name][1] else default


def set_option(db, sender, name, value):
    import line_inner  # noqa: PLC0415
    if name not in SETTINGS:
        return "不認得這個設定。"
    value = "" if value is None else str(value).strip()
    if value not in SETTINGS[name][1]:
        return "不認得這個選項。"
    line_inner.set_setting(db, sender, name, value)
    return f"{SETTINGS[name][0]}：{'開' if value == 'on' else '關'}。"


# ---------- 我想跟他要的 ----------
def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS xl_want (id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL, "
               "what TEXT NOT NULL, why TEXT NOT NULL DEFAULT '', state TEXT NOT NULL DEFAULT 'asked', at REAL NOT NULL, ended_at REAL)")
    db.commit()


def _has(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='xl_want'").fetchone() is not None


def wants(db, owner, *, every=False):
    if not _has(db):
        return []
    rows = db.execute("SELECT id, what, why, state, at FROM xl_want WHERE owner=? " + ("" if every else "AND state<>'ended' ") + "ORDER BY id", (owner,))
    return [dict(zip(("id", "what", "why", "state", "at"), r)) for r in rows.fetchall()]


def ask(db, owner, what, *, why="", now=None):
    """記一件想跟他要的；已經記著的同一句就回那一筆。"""
    init(db)
    what = " ".join(str(what or "").split())
    if not what:
        return None
    same = next((w for w in wants(db, owner) if w["what"] == what), None)
    if same:
        return same
    with db:
        cur = db.execute("INSERT INTO xl_want (owner, what, why, at) VALUES (?, ?, ?, ?)",
                         (owner, what, str(why or ""), time.time() if now is None else float(now)))
    return next(w for w in wants(db, owner) if w["id"] == cur.lastrowid)


def drop(db, owner, wid, *, now=None):
    """不要了、已經拿到了。"""
    if not any(w["id"] == wid for w in wants(db, owner, every=True)):
        return _no("沒有這一筆。")
    with db:
        db.execute("UPDATE xl_want SET state='ended', ended_at=? WHERE id=? AND state<>'ended'",
                   (time.time() if now is None else float(now), wid))
    return {"ok": True, "text": f"#{wid} 放下了。"}


def line(want):
    return f"#{want['id']} {want['what']}" + ("（結束了）" if want["state"] == "ended" else "")


def lines(db, owner, limit=3):
    """帶進脈絡的「我想跟他要的」：最近的在前。"""
    try:
        return [line(w) for w in reversed(wants(db, owner)[-limit:])]
    except sqlite3.Error:
        return []


# ---------- 我自己能調的設定 ----------
def spec(key):
    """(名稱, 選項, 預設, 現值的讀法)；不在白名單回 None。"""
    if key not in WHITELIST:
        return None
    _kind, module, name = WHITELIST[key]
    mod = importlib.import_module(module)
    label, options, default = mod.SETTINGS[name]
    return label, tuple(options), default, lambda db, o: str(mod.setting(db, o, name))


def _value(key, value):
    """她寫的值換成那個設定的選項（開／關 和 on／off 互通）；不是選項回 None。"""
    options = spec(key)[1]
    text = unicodedata.normalize("NFKC", str(value)).strip()
    if isinstance(value, bool):
        text = "on" if value else "off"
    for cand in (text, {"開": "on", "關": "off", "on": "開", "off": "關"}.get(text.lower(), "")):
        if cand in options:
            return cand
    return None


def _deny(kind, reason):
    try:
        import guard_events  # noqa: PLC0415
        guard_events.note("SELFTUNE", f"{kind}:{reason}", "deny", where="xl_want")
    except Exception as exc:  # noqa: BLE001
        LOG.warning("xl_want deny not logged (%s)", type(exc).__name__)


def _no(text):
    return {"ok": False, "text": text}


def tune(db, owner, key, value, *, reason="", session="chat"):
    """她自己調一個設定：代號在名單裡、值是設定頁有的選項就改。擋下的留一筆 SELFTUNE。"""
    key = str(key or "").strip()
    if key not in WHITELIST:
        _deny("not_listed", "key")
        return _no("這個設定不是我能自己調的。")
    kind = WHITELIST[key][0]
    if setting(db, owner, "selftune") != "on":
        _deny(kind, "off")
        return _no("他把我自己調設定這件事關掉了。")
    label, options, _default, read = spec(key)
    new = _value(key, value)
    if new is None:
        _deny(kind, "range")
        return _no(f"「{label}」可以選的是：{'、'.join(options)}。")
    old = read(db, owner)
    if old == new:
        return {"ok": True, "text": f"「{label}」本來就是 {new}。"}
    import line_inner  # noqa: PLC0415
    line_inner.set_setting(db, owner, key, new, source="her:my_settings", session=session, reason=str(reason or ""))
    return {"ok": True, "text": f"「{label}」{old} → {new}。"}


def _last_changes(db, owner):
    """名單裡每個設定最近一次是誰改的：{鍵: {at, actor, old, new, why}}。"""
    import line_inner  # noqa: PLC0415
    head, out = f"{line_inner.CHANNEL}:{owner}:", {}
    try:
        rows = db.execute("SELECT at, item, actor, before, after, reason_her FROM self_change_log WHERE system='setting' AND item LIKE ? "
                          "ORDER BY id", (head + "%",)).fetchall()
    except sqlite3.Error:
        return {}
    for at, item, actor, before, after, why in rows:
        if (key := item[len(head):]) in WHITELIST:
            old = json.loads(before) if before else None
            out[key] = {"at": float(at), "actor": actor, "old": str(spec(key)[2] if old is None else old),
                        "new": str(json.loads(after)) if after else "", "why": why or ""}
    return out


def keys_text(db, owner):
    """給她看的：每個設定現在是多少、能選什麼、上次誰改的。"""
    last, rows = _last_changes(db, owner), []
    for key in WHITELIST:
        label, options, _default, read = spec(key)
        was = last.get(key)
        who = {"her": "我", "him": "他"}.get((was or {}).get("actor"), "程式")
        tail = (f"；{time.strftime('%m/%d', time.localtime(was['at']))} {who}從 {was['old']} 改成 {was['new']}"
                + (f"，因為{was['why']}" if was["why"] else "")) if was else ""
        rows.append(f"{key}：{label}（現在 {read(db, owner)}；可以選 {'、'.join(options)}{tail}）")
    return "\n".join(rows)


def hers(db, owner):
    """設定頁：她自己調過、現在還照她的那幾個（他改回去了就不再列），新的在前。"""
    out = []
    for key, was in _last_changes(db, owner).items():
        label, _options, _default, read = spec(key)
        if was["actor"] == "her" and read(db, owner) == was["new"] != was["old"]:
            out.append({"op": panel_op(key), "label": label, "old": was["old"], "new": was["new"], "why": was["why"], "at": was["at"]})
    return sorted(out, key=lambda r: -r["at"])


def change_label(item):
    """改變帳的設定項目（管道:主人:鍵）→ 看得懂的名字。"""
    key = str(item).rpartition(":")[2]
    return spec(key)[0] if key in WHITELIST else key


# ---------- 他說過的原話 ----------
def _plain(text):
    return "".join(unicodedata.normalize("NFKC", str(text or "")).casefold().split())


def own_lines(text):
    """他這一則拆成（他自己打的, 他引用別人的那幾行）。引用（>）不算他說的。"""
    own, others = [], []
    for line in str(text or "").splitlines():
        (others if line.lstrip().startswith((">", "＞")) else own).append(line)
    return "\n".join(own).strip(), "\n".join(others).strip()


def speaking(db, rid=None, text=""):
    """他這一輪說的原文：只在她回話的這一輪留著，給她的工具（另一個行程）核對原話；回完就清掉。"""
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS xl_now_said (rid TEXT PRIMARY KEY, text TEXT NOT NULL)")
        db.execute("DELETE FROM xl_now_said")
        if rid:
            db.execute("INSERT INTO xl_now_said VALUES (?, ?)", (str(rid), str(text or "")))


def he_said(db, owner, quote, archive=None, now=None):
    """這句真的是他自己說過的嗎：這一輪的，或以前聊過的原話（封存、交件匣）。他引用、轉貼的行不算。"""
    import xl_shared  # noqa: PLC0415
    want = _plain(quote)
    if len(want) < 2:
        return False
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='xl_now_said'").fetchone():
        for (text,) in db.execute("SELECT text FROM xl_now_said"):
            if want in _plain(own_lines(text)[0]):
                return True
    stamp = time.time() if now is None else float(now)
    return any(row.role == "user" and want in _plain(own_lines(row.text)[0])
               for row in xl_shared.said_rows(db, owner, 0, stamp + 1, archive, []))
