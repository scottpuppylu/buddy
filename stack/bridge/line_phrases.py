"""提醒、到價通知的固定模板輪換（早報只有一行標題）。

為什麼：每次都是一模一樣的「⏰ 提醒你：…」「📣 到價通知：…」，讀起來像系統通知，不像夥伴。
做法：每種通知幾組固定句型輪流用，口氣像她；**數字、日期、名稱一律由程式先排好再填進去，不經過模型改寫**
（模型改寫可能把 2400 寫成 2,400 或抄錯價格）。第一組就是原本的句子。
開關在設定頁「回覆的送法」：關掉就一直用第一組（舊行為）。輪到哪一組存在 inner_settings。
"""
from __future__ import annotations

import string

import line_deliver
import line_inner

TEMPLATES = {
    "reminder": (
        "⏰ 提醒你：{text}{note}",
        "⏰ 時間到囉～{text}{note}",
        "⏰ 你叫我記得的：{text}{note}",
        "⏰ 來敲你一下：{text}{note}",
    ),
    "morning": ("☀️ {date}（{weekday}）早報",),  # 只是資料的標題；早安由她醒來自己說
    "price": (
        "📣 到價通知：{label} {verb} {target} 了！現在 {price} {currency}（{when}，Yahoo Finance）。這則通知用完就關了。",
        "📣 欸欸，到價通知：{label} {verb} {target} 了！現在 {price} {currency}（{when}，Yahoo Finance）。這則通知用完就關了。",
        "📣 跟你說，{label} 真的{verb} {target} 了（到價通知）：現在 {price} {currency}（{when}，Yahoo Finance）。這則通知用完就關囉。",
    ),
}


def fields(template):
    return {name for _, name, _, _ in string.Formatter().parse(template) if name}


def phrase(db, sender, kind, **values):
    """照輪換挑一組句型，把程式排好的值填進去。設定關掉、讀寫失敗都用第一組。"""
    options = TEMPLATES[kind]
    index = 0
    try:
        if line_deliver.setting(db, sender, "notice_vary") == "on":
            key = f"phrase_{kind}"
            index = int(line_inner.setting(db, sender, key, 0) or 0) % len(options)
            line_inner.set_setting(db, sender, key, (index + 1) % len(options))
    except Exception:  # noqa: BLE001 - 輪換只是口氣，通知一定要送
        index = 0
    return options[index].format(**values)
