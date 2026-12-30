"""他交代的事、她寄的明信片。這裡只有格式：手機來問的 work、work_act、postcards、postcard_act。
格式見 APP1_PROTOCOL.md「交代的事」「明信片」。"""

# 介面 → caps 裡的字（xl_app.ASKS 的做法）
ASKS = {"work": "work", "work_act": "work", "postcards": "postcards", "postcard_act": "postcards"}
ONCE = ("work_act", "postcard_act")   # 會改東西的：同一個 id 只做一次
STATES = ("doing", "waiting", "partial", "failed", "cancelled", "done")
WORK_OPS, CARD_OPS = ("cancel", "retry", "due", "stop"), ("keep", "unkeep", "read")
ID_MAX, REF_MAX, LIMIT, DUE_MAX = 64, 200, 20, 366 * 86400


def _words(body, name, most=REF_MAX, need=False):
    value = body.get(name)
    if value is None and not need:
        return ""
    if not isinstance(value, str) or len(value) > most or need and not value:
        raise ValueError(name)
    return value


def asked(op, body):
    """xl_app.asked 的一部分；格式不對丟 ValueError。"""
    if op in ("work", "postcards"):
        limit = body.get("limit", LIMIT)
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("limit")
        want = {"limit": min(limit, 50), "before": _words(body, "before")}
        return {**want, "kept": body.get("kept") is True} if op == "postcards" else want
    want = {"id": _words(body, "id", ID_MAX, True), "op": _words(body, "op", need=True)}
    if want["op"] not in (WORK_OPS if op == "work_act" else CARD_OPS):
        raise ValueError("op")
    if op == "postcard_act":
        return {**want, "card": _words(body, "card", need=True)}
    want["work"] = _words(body, "work", need=True)
    if want["op"] == "due":
        due = body.get("due")
        if due is not None and (type(due) not in (int, float) or not 0 <= due < 2 ** 40):
            raise ValueError("due")
        want["due"] = float(due or 0)
    elif want["op"] == "stop":
        want["helper"] = _words(body, "helper", need=True)
    return want
