"""測試用：把「他的事／我們的事／心裡掛著的」寫成她聊完整理時回的表（xl_sort.FORM），免得每個測試各寫一份格式。"""
import json

MIND = {"want": "想做的", "plan": "想做的", "ask": "想問他", "care": "牽掛", "worry": "牽掛", "promise": "我答應的"}


def row(k, t="", q="", **kw):
    return {"k": k, "t": t, "q": q, "me": None, "who": "他", "id": None, "day": None, "how": None, **kw}


def from_items(data):
    """{"add": [{kind, what}], "bond": [{zone, text, quote, asked, her_quote, fix_of, change_kind, subject}]} → 她回的 JSON。"""
    rows = [row(MIND[a["kind"]], a["what"], a.get("quote", "")) for a in data.get("add") or ()]
    for b in data.get("bond") or ():
        if not isinstance(b, dict):
            rows.append(b)
            continue
        zone, fix = b.get("zone"), b.get("fix_of")
        k = "改掉舊的" if fix else {"us": "說好的", "him": "他的事-暫時"}.get(zone, str(zone))
        rows.append(row(k, b.get("text", ""), b.get("quote", ""), me=b.get("her_quote") if zone == "us" else b.get("asked"),
                        id=f"b{fix}" if fix else None, who=b.get("who") or ("他朋友" if b.get("subject") == "other" else "他"),
                        how="記錯" if b.get("change_kind") == "correction_of_error" else "變了" if fix else None))
    return json.dumps({"rows": rows}, ensure_ascii=False)


def said_done(db, owner, reply, quote, tools=()):
    """她把自己這句標成「我沒做卻說做了」→ 留了幾筆抽查紀錄（程式只核對原話和工具紀錄）。"""
    from unittest import mock  # noqa: PLC0415

    import xl_sort  # noqa: PLC0415
    with mock.patch("guard_events.note") as seen:
        xl_sort.store(xl_sort.Turn(db, owner, "", reply, tools=tools, now=1.0), [row("我沒做卻說做了", "說了沒做", quote)])
    return sum(c.args[0] == "uncalled_check" for c in seen.call_args_list)
