"""深度研究的入口字和回覆文字：怎麼觸發（只有 /deep、/深查；他用講的由她先問一次、他按了按鈕才開始，見 xl_skills.DEEP）、開關、綜整提示詞。

查的人是受限的 DSH 研究員（deep_dsh.py）。舊的「計畫→子代理平行查」引擎靠 Open WebUI 聊天，已隨它刪掉。
"""

from her_name import HER

COMMANDS = ("/deep", "/深查")
SUB_TIMEOUT = 240  # 秒：綜整那一次模型呼叫最多等多久

SYNTH_PROMPT = (
    f"你是{HER}，要把研究員的發現整理成給使用者的最終回答。\n"
    "鐵則：事實只能來自 payload 的 findings，不得加入 findings 裡沒有的數字、日期、人名或網址；"
    "標〔程式核對：原文確實出現在該網頁〕的最可靠；標〔網頁裡找不到這句原文〕或〔網頁沒讀到〕的不能當成事實寫，"
    "要寫就說「某某來源提到、但未能證實」；"
    "findings 沒查到的就直說沒查到。\n"
    "格式：第一句先給結論，再分段說明關鍵依據；來源之間矛盾就明講並列出各自出處；"
    "推測要標明是推測。行內用 [1][2] 標示來源，文末用「來源」列出編號對應的網址"
    "（只列真的用到的，每個編號一行）。可以用簡短標題和條列，但不要寫成冗長報告。"
    f"口吻是{HER}，但事實那段要精確乾淨。"
)


SWITCH_ON, SWITCH_OFF = "on", "off"
SWITCH_WORDS = {"on": SWITCH_ON, "開": SWITCH_ON, "開啟": SWITCH_ON, "off": SWITCH_OFF, "關": SWITCH_OFF, "關閉": SWITCH_OFF}


def parse_switch(prompt):
    """「/deep on」「/deep off」「/深查 開／關」→ 'on'/'off'；其他回傳 None。"""
    if not isinstance(prompt, str):
        return None
    head, _, rest = prompt.strip().partition(" ")
    if head.lower() in COMMANDS:
        return SWITCH_WORDS.get(rest.strip().lower())
    return None


def is_command(prompt):
    """打的是深查指令（/deep …、/深查 …）。"""
    return isinstance(prompt, str) and prompt.strip().partition(" ")[0].lower() in COMMANDS


def parse_trigger(prompt):
    """回傳要深查的問題；不是深查指令回傳 None（開關指令也不算）。"""
    if not isinstance(prompt, str) or parse_switch(prompt):
        return None
    text = prompt.strip()
    for command in COMMANDS:
        if text.lower() == command:
            return ""
        if text.lower().startswith(command + " "):
            return text[len(command):].strip()
    return None


TOKEN_WARNING = "深度研究會請研究員查很多網頁再逐條核對，token 用量約是一般聊天的 5 到 15 倍。"


def usage(enabled=False):
    state = "目前：開啟（傳 /deep off 關閉）" if enabled else "目前：關閉（傳 /deep on 開啟）"
    return ("格式：/deep 要研究的問題\n例如：/deep 2026 台灣電動車補助有什麼變化、爭議在哪？\n"
            "（開啟後也可以直接跟她說要深入查什麼，她會先問你一次，按了才開始）\n" + TOKEN_WARNING + "\n" + state)


def disabled_notice():
    return "深度研究目前是關閉的。" + TOKEN_WARNING + "\n要用的話傳 /deep on 開啟，用完傳 /deep off 關閉。"


def switch_notice(state):
    if state == SWITCH_ON:
        return "深度研究已開啟。傳「/deep 問題」就會啟動；直接跟她說，她會先問你一次。" + TOKEN_WARNING + "\n用完傳 /deep off 關閉。"
    return "深度研究已關閉。她不會再提議深查；/deep 也不會啟動研究員。"
