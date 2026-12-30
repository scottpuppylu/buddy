"""手機 App 的設定頁：和電腦上那一頁一樣，每一項都能改。

只比對設定的名字：設定頁沒有的名字不接受，不看值寫了什麼。
"""
# 關掉就連不上的那一個：按下去之前先說一句（app_pages 畫在頁面上；確定要關就照做）
LAST_DOOR = "xl_app_on"
LAST_DOOR_ASK = "關了手機就連不上她，要回電腦才能打開。要關嗎？"


def check(op, known=lambda op: True):
    """可以就回 None；不行回 (why, 一句話)。known(op)：設定頁有沒有這個名字。"""
    return None if known(op) else ("not_found", "")
