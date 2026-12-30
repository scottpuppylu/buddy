"""她在房間裡（手機端）。這裡先放格式：手機來問的 moves、openers、widget 和表情名。格式見 APP1_PROTOCOL.md「房間」。"""
import re


# 介面 → caps 裡的字（xl_app.ASKS 的做法）
BLANK = {"state": "idle", "face": "", "doing": "", "text": "", "at": 0}   # 現在不能給看時的小工具
ASKS = {"moves": "moves", "openers": "openers", "widget": "widget"}
# 舞台的情緒名（DSH Go stage.js）；空的就是平常的臉
FACES = ("calm", "happy", "shy", "sad", "angry", "surprised", "confused", "smug", "sleepy", "worried", "dizzy")
WHAT_MAX, NAME_MAX, ID_MAX, LIST_MAX = 20, 20, 80, 60
_CONTROL = re.compile(r"[\x00-\x1f\x7f「」『』]+")


def clean(text, most):
    """手機給的名字：一行、不留控制字元和引號（會放進給她看的句子裡）。"""
    return _CONTROL.sub("", text).strip()[:most] if isinstance(text, str) else ""


def _rows(body, name):
    rows = body.get(name)
    if rows is None:
        return None
    if not isinstance(rows, list) or len(rows) > LIST_MAX or not all(
            isinstance(row, dict) and isinstance(row.get("id"), str) and 0 < len(row["id"]) <= ID_MAX for row in rows):
        raise ValueError(name)
    return rows


def asked(op, body):
    """xl_app.asked 的一部分；格式不對丟 ValueError。"""
    if op != "moves":
        return {}
    listed, changed = _rows(body, "list"), _rows(body, "set")
    if listed is not None:
        listed = list({row["id"]: {"id": row["id"], "name": clean(row.get("name"), ID_MAX) or clean(row["id"], ID_MAX),
                                   "kind": "face" if row.get("kind") == "face" else "move"} for row in listed}.values())
    for row in changed or ():
        if not isinstance(row.get("name", ""), str) or not isinstance(row.get("on", True), bool):
            raise ValueError("set")
    return {"list": listed, "set": [
        {"id": row["id"], **({"name": clean(row["name"], NAME_MAX)} if "name" in row else {}),
         **({"on": row["on"]} if "on" in row else {})} for row in changed or ()]}
