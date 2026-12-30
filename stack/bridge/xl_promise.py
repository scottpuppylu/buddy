"""還沒做到的約定：她答應他的、他交代她的、他答應她的、兩個人說好的。這裡不叫模型，也不看字猜哪件是約定。

- 哪件是約定、做到了沒，都是她自己標的：心裡掛著的事 kind=promise（xl_mind，含只在她的帳上的），和【我們】區有標 pact 的（xl_bond）。
- 結案用她原本就有的工具：mind_note 的 done／drop、bond_fix 的 promise；聊完整理那一次寫「有結果」加編號也可以。
- 沒有期限、不催、不淡化：做到或不算了才不列。
"""
from __future__ import annotations

import time

WHOSE = {"mine": "我答應他的", "asked": "他交代我的", "his": "他答應我的", "both": "我們說好的"}
HIS_KIND = "他答應的"  # xl_bond 的 kind：他說他會做的
SETTLED = {"done": "做到了", "dropped": "不算了", "always": "以後都照這樣"}


def _day(at, now):
    then, today = time.localtime(float(at)), time.localtime(float(now))
    return f"{then.tm_mon}/{then.tm_mday}" if then.tm_year == today.tm_year else f"{then.tm_year}/{then.tm_mon}/{then.tm_mday}"


def open_rows(db, owner, now):
    """[{key, id, whose, text, at（第一次說的時候）, due, row}]，先說的在前。id＝她結案用的編號（m12、b7）。"""
    import xl_bond  # noqa: PLC0415
    import xl_mind  # noqa: PLC0415
    out = []
    if xl_mind.setting(db, owner, "mind_on") == "on":
        for r in xl_mind.active(db, owner, kinds=("promise",), limit=xl_mind.EVERY, now=now):
            if r.get("ledger"):
                root, first = r["id"], r.get("opened") or r["at"]
            else:
                links = xl_mind.chain(db, r["id"]) or [r]
                root, first = links[0]["id"], links[0]["at"]
            out.append({"key": f"m{root}", "id": f"m{r['id']}", "whose": "asked" if r["domain"] == "work" else "mine",
                        "text": r["what"], "at": float(first), "due": r["due_at"], "row": r})
    for r in xl_bond.rows(db, owner):
        if r["pact"] == "open":
            due = xl_bond.day_words(r)
            out.append({"key": f"b{r['id']}", "id": f"b{r['id']}", "whose": "his" if r["kind"] == HIS_KIND else "both",
                        "text": r["text"] + xl_bond.then(r), "at": float(r["at"]), "due": None, "day": due, "row": r})
    return sorted(out, key=lambda p: (p["at"], p["key"]))


def line(item, now):
    """一件一行：說了什麼、誰答應的、什麼時候說的、說好哪天。"""
    due = f"，說好 {_day(item['due'], now)}" if item.get("due") else ""
    return f"・{item['text']}{item.get('day') or ''}（{WHOSE[item['whose']]}，{_day(item['at'], now)} 說的{due}）"


def settle(db, owner, ident, how, *, why="", refs=(), now=None, session="chat"):
    """她說這件做到了（done）或不算了（dropped）。ident＝清單上的編號（m12、b7）。真的是還沒做到的約定才動；回 True／False。"""
    import xl_bond  # noqa: PLC0415
    import xl_mind  # noqa: PLC0415
    ident = str(ident or "").strip().strip("#[]〔〕()").lower()
    if how not in ("done", "dropped") or not ident:
        return False
    now = time.time() if now is None else float(now)
    item = next((p for p in open_rows(db, owner, now) if p["id"] == ident), None)
    if item is None:
        return False
    if ident[0] == "b":
        return xl_bond.settle(db, owner, int(ident[1:]), how, session=session, now=now)
    return bool(xl_mind.transition(db, owner, int(ident[1:]), how, why=why or None, src="extract", refs=list(refs) or None, now=now,
                                   session=session))


def ended(db, key):
    """開頭放過、現在不在清單上的那件：（原本的字, 做到了／不算了）；查不到回 ("", "")。"""
    import xl_bond  # noqa: PLC0415
    import xl_mind  # noqa: PLC0415
    ident = int(key[1:])
    if key[0] == "b":
        row = xl_bond.get(db, ident)
        return (row["text"], SETTLED.get(row["pact"], "")) if row else ("", "")
    if ident >= xl_mind.LEDGER:
        import her_log  # noqa: PLC0415
        owner = db.execute("SELECT owner FROM her_log WHERE id=?", (ident - xl_mind.LEDGER,)).fetchone()
        item = next((m for m in her_log.matters(db, owner[0]) if m["matter"] == ident - xl_mind.LEDGER), None) if owner else None
        return (item["what"], "做到了" if item["last_kind"] in ("done", "did") else "不算了") if item else ("", "")
    links = xl_mind.chain(db, ident)
    last = links[-1] if links else None
    return (last["what"], SETTLED.get(last["state"], "")) if last else ("", "")
