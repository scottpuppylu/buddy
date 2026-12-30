"""中文小數字（「3」「三」「十二」「廿五」）轉整數，line_context 和 line_memcheck 共用。

以前兩邊各寫一份（line_context._parse_cn_int、line_memcheck._cn_int），memcheck 那份空字串會丟 IndexError。
放在這個沒有相依的小檔，兩邊都 import，不會循環（line_context 本來就 import line_memcheck）。

"""

DIGITS = {"零": 0, "一": 1, "二": 2, "兩": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def cn_int(raw):
    """「3」「三」「十二」「廿」「卅一」→ 整數；空的、看不懂的回 0。"""
    raw = (raw or "").strip() if isinstance(raw, str) else ""
    if not raw:
        return 0
    if raw.isdigit():
        return int(raw)
    if raw in DIGITS:
        return DIGITS[raw]
    if raw[0] in "廿卅":
        base, tail = (20 if raw[0] == "廿" else 30), raw[1:]
        return base + DIGITS.get(tail, 0) if not tail or tail in DIGITS else 0
    if "十" in raw:
        head, _, tail = raw.partition("十")
        tens = 1 if not head else DIGITS.get(head, 0)
        ones = 0 if not tail else DIGITS.get(tail, -1)
        if 1 <= tens <= 9 and 0 <= ones <= 9:
            return tens * 10 + ones
    return 0
