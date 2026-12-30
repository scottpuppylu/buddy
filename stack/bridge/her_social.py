"""她有沒有 IG 和 Threads（脆）可以滑：沒開、也沒滑過的，她的提示和工具說明裡就不提。

「有」＝設定頁「來源：登入滑」開著，或最近滑過（社群的帳留 30 天）。看不出來就當有：那些字和以前一樣。
聊天那段、醒來那段、工具清單、引擎的人設段分在幾個行程，都問這一支。"""
import contextlib
import json
import logging
import re
import sqlite3
from pathlib import Path

LOG = logging.getLogger(__name__)
TOOLS = ("scroll", "my_account", "feed_look")   # 沒有帳號就用不到的
# 工具說明裡提到的地方：(原本, 沒有帳號時)
CUT = (("（含筆記和滑 IG、Threads（脆））", "（含筆記）"), ("feed＝只看滑 IG、Threads（脆）的、", ""), ('"read", "feed", ', '"read", '),
       ("剛滑到的貼文、他傳來的", "他傳來的"), ("search_next 是下次滑 Threads（脆）想搜的。", ""), ("不是滑到的就寫這是什麼", "這是什麼"),
       ("。只記在筆記，不會在 IG、脆上按讚（那是 scroll 的 like）", ""), ("這次滑完整體的感想", "整體的感想"),
       ("：滑到、讀到、", "：讀到、"), ("剛滑到、點開看過的貼文用 feed_n；", ""), ("滑脆看到的", "文章裡看到的"))
FIELDS = {"look_note": ("search_next",), "send_card": ("feed_n", "feed_pic")}
# 人設段和醒來那段裡講 scroll 的那一條、那一句
SCROLL = re.compile(r"^- `scroll`：.*(?:\n|$)|`scroll` 用你自己的帳號[^；\n]*；", re.M)


def has(db, owner):
    """開著 db 的行程用。"""
    try:
        import line_ownlife  # noqa: PLC0415
        if line_ownlife.is_on(db, owner, "src_social_login") and any(line_ownlife.is_on(db, owner, f"login_{p}") for p in ("ig", "threads")):
            return True
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='social_feed_runs'").fetchone():
            return False
        return db.execute("SELECT 1 FROM social_feed_runs WHERE ig+threads>0 LIMIT 1").fetchone() is not None
    except Exception as exc:  # noqa: BLE001 - 看不出來就照以前那樣
        LOG.warning("social switch unreadable (%s)", type(exc).__name__)
        return True


def has_at(path):
    """只有資料庫路徑的行程用（引擎、工具）；唯讀。檔案還沒有、還沒有主人，就看不出來。"""
    path = Path(path or "")
    if not path.is_file():
        return True
    try:
        with contextlib.closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)) as db:
            row = db.execute("SELECT sender FROM owners").fetchone()
            return has(db, str(row[0])) if row and row[0] else True
    except sqlite3.Error as exc:
        LOG.warning("social switch unreadable (%s)", type(exc).__name__)
        return True


def without(text):
    """人設段、醒來那段：拿掉講 scroll 的那一句。"""
    return SCROLL.sub("", text)


def tools(rows):
    """工具清單：拿掉用不到的三個，其他的說明不提滑到的。原本那份不動。"""
    text = json.dumps([row for row in rows if row["name"] not in TOOLS], ensure_ascii=False)
    for old, new in CUT:
        text = text.replace(old, new)
    out = json.loads(text)
    for row in out:
        fields = row["inputSchema"]["properties"]
        for name in FIELDS.get(row["name"], ()):
            fields.pop(name, None)
        if row["name"] == "look_note":
            fields["posts"]["items"]["properties"].pop("n", None)
    return out
