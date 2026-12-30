"""選模型時看得到「換成它，一個月大概多少錢」。0 次 LLM，只讀用量表。

算法：拿最近真的用掉的 tokens（usage 表，每一步都有記），換成每個模型自己的價目重算一次。
- 聊天：最近幾輪的平均一輪多少錢 × 每天 20／50／100 則（不用最近的量：那時候聊得比平常少）。
- 她自己的事和背景：最近幾天的平均一天多少錢；超過「她的生活」每天上限的部分不會真的花（到了就停），另外標出來。
DeepSeek 沒有快取寫入費，寫進快取的部分照一般輸入算；
  尖峰／離峰照每一筆真的發生的時間（line_spend.time_rate，和每月上限的帳同一個算法）。
只是估算：換模型後她話多話少、想多深會變。
"""
from __future__ import annotations

import datetime
import sqlite3

import line_spend

CHAT = ("ob-chat", "ob-sub", "chat")
CHATS_PER_DAY = (20, 50, 100)
DAYS = 7
CHAT_DAYS = 30     # 聊天少的時候往前多看幾天，不拿兩三輪當平均
MIN_TURNS = 20
MONTH = 30
TESTED_UNTIL = datetime.date(2026, 12, 22)  # 這天以前的帳有測試時多出來的用量：用到就在標題寫明，過了自己不寫


def _usd(table, model, row):
    """這一筆用量換成 model 來跑要多少錢。"""
    _model, _purpose, prompt, cached, completion, writes, steps, ts = row
    acct = "deepseek" if "deepseek" in model else "claude"
    price = line_spend.price_of(table, model, acct)
    if "deepseek" in model:
        writes, steps = 0, [[p, c, 0, out] for p, c, _w, out, *_hour in line_spend.parse_steps(steps)]
    return line_spend.row_usd(price, prompt, cached, completion, writes, steps, model) * line_spend.time_rate(acct, ts, model)


def _rows(db, start, end):
    return [row for row in db.execute("SELECT model, purpose, prompt, cached, completion, cache_write, steps, ts FROM usage "
                                      "WHERE ts >= ? AND ts < ?", (int(start), int(end)))
            if not line_spend.is_eval(row[1])]


def estimate(target, models, now=None, cap_day=0.0):
    """{model: {"turn": 一輪, "life_day": 一天, "life_day_capped": 到上限後, "month": {每天幾則: 一個月}, "basis": 照什麼估的}}；沒有帳回 {}。

    target＝一般封存資料庫（或 Context）；cap_day＝「她的生活」每天上限（0＝不設）。"""
    db = line_spend._db(target)  # noqa: SLF001
    if db is None:
        return {}
    end = line_spend._local(now).timestamp()  # noqa: SLF001
    try:
        recent = _rows(db, end - DAYS * 86400, end + 1)
        turns = [r for r in recent if r[1] in CHAT]
        chat_days = DAYS
        if len(turns) < MIN_TURNS:
            chat_days = CHAT_DAYS
            turns = [r for r in _rows(db, end - CHAT_DAYS * 86400, end + 1) if r[1] in CHAT]
        first = db.execute("SELECT MIN(ts) FROM usage").fetchone()[0]
        table = line_spend.prices(db)
    except sqlite3.Error:
        return {}
    others = [r for r in recent if r[1] not in CHAT]
    if not (turns or others) or first is None:
        return {}
    days = max(1.0, min(float(DAYS), (end - float(first)) / 86400))
    basis = f"照最近 {DAYS} 天實際用量" + (f"、聊天看 {chat_days} 天" if chat_days != DAYS else "")
    if line_spend._local(now).date() - datetime.timedelta(days=DAYS) <= TESTED_UNTIL:  # noqa: SLF001
        basis += "，含測試期"
    out = {}
    for model in models:
        turn = sum(_usd(table, model, r) for r in turns) / len(turns) if turns else 0.0
        life = sum(_usd(table, model, r) for r in others) / days
        spent = min(life, cap_day) if cap_day else life
        out[model] = {"turn": turn, "turns": len(turns), "life_day": life, "life_day_capped": spent, "life_calls": len(others) / days, "basis": basis,
                      "month": {n: (turn * n + spent) * MONTH for n in CHATS_PER_DAY}}
    return out


def line(info):
    """選單旁邊那一句。"""
    if not info:
        return "還沒有用量紀錄，估不出每月花費。"
    month = "、".join(f"{n} 則約 US${usd:.0f}" if usd >= 10 else f"{n} 則約 US${usd:.1f}" for n, usd in info["month"].items())
    text = f"估一個月：每天聊 {month}（含她自己的事一天約 US${info['life_day_capped']:.2f}）。"
    if info["life_day"] > info["life_day_capped"] * 1.01:
        text += f"她自己的事照現在的次數一天要 US${info['life_day']:.2f}，會先碰到每天上限、當天就停；聊天和主動找你照常。"
    return text


def main():
    """唯讀看現在的估算：python brain_cost.py <封存資料庫> [每天上限]"""
    import sys  # noqa: PLC0415

    import ob_brain  # noqa: PLC0415
    db = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
    cap = float(sys.argv[2]) if len(sys.argv) > 2 else 0.0
    print(f"{datetime.datetime.now():%Y-%m-%d %H:%M}")
    for model, info in estimate(db, ob_brain.MODELS, cap_day=cap).items():
        print(f"{ob_brain.MODELS[model]['name']}：一輪 US${info['turn']:.4f}（{info['turns']} 輪平均）；"
              f"她自己的事一天 US${info['life_day']:.4f}（{info['life_calls']:.0f} 次）；{info['basis']}\n  {line(info)}")


if __name__ == "__main__":
    main()
