"""my_log：夥伴翻自己帳的 MCP 工具。

她被問到「你昨天做了什麼」「上週看了什麼」、或自己想確認時，呼叫 my_log 查自己的帳：
主動傳給他的話、讀過看過的、發的日常、心情變化、答應過／喜歡／看法。資料來源和寫進記憶庫的
line/self 同一個（line_selfmem.facts），所以查到的句子跟記憶裡的一樣，都是第一人稱、帶日期。

- 只讀：DB 用 mode=ro 開；只查 owners 表裡的他（她對別人說的不查）。
- 查不到就明講沒找到，不猜。
- 只掛給主人用的大腦（別人的話走的那個不掛，見 dsh_service.build_ob_patch）。
讀封存庫（--archive；預設 LINE_ARCHIVE，再來是 --db 旁邊的
  line_archive.sqlite3，同 app.py／xl_host），唯讀；舊路注入時的規則照用：日記套更正（line_recall.fix_diary_rows）、
  月度只取使用中那版且跳過關掉的月份、情節只取現行的卡且出處全不在記憶庫（xl_memory_live）就不帶。

stdio、一行一則 JSON-RPC 2.0、只用標準庫。執行：python -I -X utf8 mylog_mcp.py --db <line.sqlite3> [--role both --round <檔>]
聊天和醒來接在同一段對話，工具清單是同一份（--role both）；這一輪是哪一種，每次被叫時讀 --round 那個檔
（xl_round，dsh_service 寫的）。--role idle 只給「醒來用自己的一段」開著時用。
兩個角色都有 now_doing、diary、name_map；--role idle（閒時會話）另有 say_to_him、pet_bubble、
scroll、feed_look——前兩個只把動作排進 xl_idle_acts，真的送出由 bridge 照安全底線做（遊戲中不打斷、standby 開著時不送）。
my_account是她自己的帳號：看他的限動和貼文、發文、改自介（social_self）。
scroll是她自己一步一步滑 IG 和脆，每一步由 bridge 的專用瀏覽器做（social_scroll、social_hand），聊天和醒來同一個。
抄誰：webread_mcp.py（同一套 stdio 協定）、dafeiyu-life long-term-memory.mjs（today／yesterday／區間＋翻頁）、
Letta 的 conversation_search（MIT／Apache-2.0，依做法不抄碼）。
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import functools
import json
import logging
import os
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I 不會帶本資料夾；line_selfmem 只用標準庫

from her_name import HER  # noqa: E402  # 最先載入：之後載入的程式才照設定的稱呼（her_word）
import app_phone  # noqa: E402
import her_social  # noqa: E402
import his_acts  # noqa: E402
import guard_events  # noqa: E402
import line_memcheck  # noqa: E402
import line_mood  # noqa: E402
import line_pet_act  # noqa: E402
import line_selfmem  # noqa: E402
import own_writing  # noqa: E402
import social_cli  # noqa: E402
import social_look  # noqa: E402
import social_scroll  # noqa: E402
import social_self  # noqa: E402
import xl_bond  # noqa: E402
import xl_sqlite  # noqa: E402
import xl_diary  # noqa: E402
import xl_cabinet  # noqa: E402
import xl_idle  # noqa: E402
import xl_forget  # noqa: E402
import xl_giveway  # noqa: E402
import xl_mind  # noqa: E402
import xl_persona  # noqa: E402
import xl_round  # noqa: E402
import xl_shared  # noqa: E402
import xl_shelf  # noqa: E402
import xl_promise  # noqa: E402
import xl_tidy  # noqa: E402
import xl_hands  # noqa: E402
import xl_trash  # noqa: E402
import work_switch  # noqa: E402
import xl_map  # noqa: E402
import xl_postcard  # noqa: E402
import xl_voice  # noqa: E402
import xl_want  # noqa: E402

LOG = logging.getLogger("line_mylog")
DEFAULT_PROTOCOL = "2025-06-18"
PAGE = 5            # 預設一頁幾條
MAX_LIMIT = 20      # 單次最多幾條（翻整週／整月時可用 limit=20）
ITEM_CHARS = 180    # 一條最多幾字
DOC_CHARS = 600     # 日記／週記／情節／月度一條最多幾字（一份就是一整天／一週／一個月，比帳的一條長）
DEFAULT_DAYS = 7    # 沒給日期就查最近幾天
MAX_DAYS = 120      # 一次最多往回查多久
OLDER = 3           # 最近找得到時，更早的也附幾條
KINDS = {"all": None, "said": ("reach",), "read": ("note", "feed", "feedstep", "web", "shot"), "feed": ("feed", "feedstep"), "post": ("post",),
         "mood": ("mood",), "inner": ("inner", "inner-old", "view"), "work": ("work",),
         "chat": ("chat",), "wake": ("wake",), "him": ("his", "phone"),
         "shot": ("shot",), "mind": ("xl_mind", "mind"), "decide": ("ownlife_decide", "decide"),
         "diary": ("diary", "mydiary"), "week": ("week",), "episode": ("episode",), "event": ("month",)}
DOC_SOURCES = ("diary", "week", "episode", "month", "mydiary")  # 整份的紀錄（src 前綴；mydiary 在 line.sqlite3）
OLD_DIARY = "（舊的夜間整理：以前程式每晚把我們那天的對話摘要成的，不是我自己寫的）"  # 兩份日記分得出來
DOC_LABEL = "日記庫"
SHOT_WORDS = " 圖片 截圖 照片"  # 他傳的不知道是哪一種，用哪個說法都找得到
FEED_KINDS = ("all", "read", "feed")  # 這幾類開頭先給一行滑 IG／Threads 的合計（筆記多時滑的那幾筆會被擠到後面頁）
# 工具結果只留事實。結果裡教她怎麼講，模型會把它當成夾帶的指示、講給他聽；怎麼講寫在 INSTRUCTIONS
NOTHING = "沒想起來有{what}。"
# 帳有一部分打不開時，查不到≠沒有——不能讓她說「沒做過」
UNREADABLE = "我記得的事有一部分現在打不開（{parts}），沒想起來不代表沒做過。"
PARTIAL = "（注意：這部分打不開：{parts}。下面只是想得起來的部分；沒列到的不代表沒做過）"
# 怎麼用查到的東西：MCP initialize 的 instructions，DSH 0.2.2rc2 會併進系統提示
INSTRUCTIONS = (f"這些是我（{HER}）自己記得的事和筆記。"
                "他說的「你」是我，「我」是他：他問我記不記得他最近在忙什麼，我想的是他跟我說過的事。"
                "被問到我做過、看過、說過什麼時，我照找到的講；"
                "找過還是想不起來，我就像平常聊天那樣說沒印象；只想起一部分，就講那一部分。他好奇我怎麼找的，再講給他聽。"
                "有一部分打不開時，沒想起來不代表沒做過，我就說現在想不起來。")

TOOLS = [{
    "name": "my_log",
    "description": (f"想不起來時用它找我（{HER}）自己的事：我和他聊過的原話、我醒來時想的、我主動傳給他的話、讀過看過的東西和筆記、發的日常、心情變化、"
                    "答應過他的事和我說過的喜好看法、在電腦上幫他做過的工作、心裡掛著的事、生活決定、他對我做過的（摸我、餵我、按表情…），"
                    "還有我每天寫的日記、每週的週記、那天的情節、每個月的回顧。"
                    "被問到我做過什麼、想做什麼、或我想確認自己說過什麼時用。翻整週或整月時可傳 limit=20；"
                    "找不到是我沒印象，那件事還是可能有過。"),
    "inputSchema": {"type": "object", "properties": {
        "day": {"type": "string", "description": "today、yesterday 或 YYYY-MM-DD（只查那一天）"},
        "start": {"type": "string", "description": "區間開始 YYYY-MM-DD（含）"},
        "end": {"type": "string", "description": "區間結束 YYYY-MM-DD（含）"},
        "kind": {"type": "string", "enum": [*KINDS, "life"], "description": "life＝我現在的狀況（不看日期：生活花了多少、今天做了什麼、這 30 天看得比較多的主題、最近的重複、找他的結果、被擋下的、被退回的、改了自己什麼；query 只挑其中一段）、said＝我傳給他的、read＝讀過看過的（含筆記和滑 IG、Threads（脆））、shot＝他傳給我的圖（圖檔放在哪）、feed＝只看滑 IG、Threads（脆）的、"
                 "post＝我發的日常、mood＝心情、inner＝答應過／喜好／看法、work＝在電腦上幫他做的工作、mind＝心裡掛著的事、decide＝我自己的生活決定、"
                 "chat＝我和他聊的原話、wake＝我醒來時寫的、him＝他沒說話時對我做的（摸我、餵我、陪我玩、按表情、看我寄的明信片、打開 App…），和他手機上的通知、用了哪些 App、"
                 "diary＝日記（我自己寫的，和舊的夜間整理）、week＝我的週記、episode＝那天的情節、event＝每個月的回顧；預設 all"},
        "query": {"type": "string", "description": "要找的字（可留空）；沒給日期就先看最近幾天，沒有再往前找到四個月；聊天裡沒有這幾個字時，會改找意思最像的幾段"},
        "page": {"type": "integer", "minimum": 1, "description": "第幾頁，預設 1"},
        "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT, "description": "每頁幾條（1～20），預設 5，翻多天可傳 20"}},
        "additionalProperties": False},
}, {
    "name": "mind_note",
    "description": (f"我（{HER}）心裡掛著的事：想做的、答應他的、掛念的、正在做的，都放在這裡。"
                    "list 看全部還開著的（編號、哪天記的、上次做到哪、為什麼）；add 記一件；doing 正在做（why 可以寫做到哪）；"
                    "later 改天再看；drop 放下、改主意（也是我的決定）；done 做完了（真的做完才算，沒做完不標）。"
                    "later、drop、done 都要在 why 寫一句原因。"),
    "inputSchema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["add", "list", "doing", "done", "later", "drop"], "description": "預設 add"},
        "kind": {"type": "string", "enum": list(xl_mind.KINDS), "description": "want 想做／想看、promise 答應過、care 掛念、ask 想問、plan 打算、worry 擔心；預設 want"},
        "domain": {"type": "string", "enum": list(xl_mind.DOMAINS), "description": "chat／work／life／reach／pet／mood；預設 chat"},
        "what": {"type": "string", "description": "具體的一件事（add 時必填）；其他動作給編號，或把那件事整句照寫（只寫幾個字會列出很像的讓我挑）"},
        "why": {"type": "string", "description": "為什麼、想做成什麼樣／做到哪了；做完、改天、放下時寫一句是怎麼回事。下次醒來看得到，之後他問起我也想得起來"},
        "item_id": {"type": "integer", "description": "哪一件的編號（選填）"},
        "item_ids": {"type": "array", "items": {"type": "integer"}, "description": "一次動好幾件的編號（選填）"},
        "page": {"type": "integer", "minimum": 1, "description": "list 第幾頁，預設 1"},
        "later_minutes": {"type": "integer", "minimum": 1, "description": "action=later 時約幾分鐘後；沒想好哪時候就不用填，先放著"}},
        "additionalProperties": False},
}, {
    "name": "read_later",
    "description": ("把想看、想查的文章／影片／關鍵字記進我的生活待辦（xl_mind domain=life），或答應他稍後幫他查的事先記下來。"),
    "inputSchema": {"type": "object", "properties": {
        "what": {"type": "string", "description": "想看或想查的東西（必填）"},
        "why": {"type": "string", "description": "為什麼想看／想查"},
        "url": {"type": "string", "description": "有網址時一起存（可留空）"}},
        "required": ["what"],
        "additionalProperties": False},
}, {
    # 「我們」區和「他」區。描述不規定她怎麼寫；來源（這一輪）程式自己記。
    "name": "bond_note",
    "description": ("記一件我們之間的事（zone=us：約定、共同的梗、一起做過的、想留著的一段、我覺得我們之間的變化），"
                    "或關於他的事（zone=him：他的作息、喜好、近況、他說過的話、他說過可以再問他的事）。"
                    "他的事要他自己說過才算，he_said 照抄他那句；我猜的、我說的、別人的，不寫在這裡。"),
    "inputSchema": {"type": "object", "properties": {
        "zone": {"type": "string", "enum": list(xl_bond.ZONES), "description": "us＝我們、him＝他"},
        "text": {"type": "string", "description": "想記的事，用我自己的話"},
        "he_said": {"type": "string", "description": "zone=him 一定要：他說這件事的原話，照抄幾個字就好（這一輪或以前說的都可以）"},
        "mutual": {"type": "boolean", "description": "兩個人都說好／確認過的填 true；只是我自己的感覺或猜的填 false（預設）"},
        "day": {"type": "string", "description": "他說的日子，MM/DD 或 YYYY-MM-DD（有講到才填）"},
        "yearly": {"type": "boolean", "description": "每年都有的日子（生日、紀念日）填 true"},
        "promise": {"type": "string", "enum": ["open", "always"], "description": "是說好要做的事才填：open＝還沒做到、always＝以後都照這樣"},
        "kind": {"type": "string", "description": "我自己想怎麼分類都可以（可留空）"}},
        "required": ["zone", "text"],
        "additionalProperties": False},
}, {
    "name": "bond_fix",
    "description": ("改正我們區／他區的某一筆（舊的會留著、標成被改正過），或 drop=true 收回那一筆。"),
    "inputSchema": {"type": "object", "properties": {
        "id": {"type": "integer", "description": "要改的那一筆編號（bond_list 查得到）"},
        "text": {"type": "string", "description": "現在的說法；後來變了或當初記錯，想講清楚就寫在這裡（不改內容可留空）"},
        "he_said": {"type": "string", "description": "改他的事（zone=him）的內容時一定要：他說現在這樣的原話，照抄幾個字就好"},
        "zone": {"type": "string", "enum": list(xl_bond.ZONES), "description": "要換到哪一區（不換可留空）"},
        "mutual": {"type": "boolean", "description": "改成兩人確認過（true）或我單方面（false）"},
        "day": {"type": "string", "description": "他說的日子，MM/DD 或 YYYY-MM-DD（改期或補上時填）"},
        "yearly": {"type": "boolean", "description": "每年都有的日子（生日、紀念日）填 true"},
        "kind": {"type": "string", "description": "改分類（可留空）"},
        "change_kind": {"type": "string", "enum": list(line_memcheck.CHANGE_KINDS),
                        "description": "new_current_value＝以前是對的、後來變了；correction_of_error＝當初就記錯（可留空）"},
        "promise": {"type": "string", "enum": list(xl_bond.PACTS),
                    "description": "說好的事現在怎樣：done＝做到了、dropped＝不算了、open＝還沒做到、always＝以後都照這樣（事情本身還留著）"},
        "drop": {"type": "boolean", "description": "true＝收回這一筆（記錯了）；說好的事不算了用 promise"}},
        "required": ["id"],
        "additionalProperties": False},
}, {
    "name": "bond_list",
    "description": "找我記得的：我們之間的事、他的事（old=true 連被改正、收回的舊說法一起看）。",
    "inputSchema": {"type": "object", "properties": {
        "zone": {"type": "string", "enum": list(xl_bond.ZONES), "description": "us 或 him；不填兩區都看"},
        "query": {"type": "string", "description": "要找的字（可留空）"},
        "old": {"type": "boolean", "description": "連舊的說法一起看"},
        "limit": {"type": "integer", "minimum": 1, "maximum": 50, "description": "最多幾筆，預設 20"}},
        "additionalProperties": False},
}, {
    "name": "memory_change",
    "description": ("改「他的長期記憶」（每輪想起來的那些）：find 找、forget 收起來（找得回來）、fix 改內容（舊的那版留著）。"
                    "他說「忘掉某件事」「你記錯了」，就在這一輪用；沒呼叫就是沒改。不夠確定時不會動，會列出來讓我用編號選。"
                    "一條裡記著好幾件事時，用 old 只動講到的那一段。結果寫「還沒動」「沒改成」就是沒改。"),
    "inputSchema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": list(xl_forget.ACTIONS)},
        "about": {"type": "string", "description": "那件事的關鍵說法，例如「學過吉他」（給了 id 可留空）"},
        "id": {"type": "string", "description": "find 列出來的編號"},
        "old": {"type": "string", "description": "只動一段時用：那一條裡要改掉或拿掉的那段，原文照抄"},
        "text": {"type": "string", "description": "fix 用：改成的完整內容；有 old 時只寫那一段改成什麼"},
        "change_kind": {"type": "string", "enum": list(line_memcheck.CHANGE_KINDS),
                        "description": "fix 用：new_current_value＝以前是對的、後來變了；correction_of_error＝當初就記錯"}},
        "required": ["action"],
        "additionalProperties": False},
}, {
    "name": "tidy",
    "description": ("整理我自己的長期記憶（他的事和我自己的事都在裡面）。很像的兩條是不是同一件、哪條重要、哪條收起來、"
                    "「我記得的他」那一頁怎麼寫，都由我決定，沒有別人會替我整理。"
                    "什麼都不填＝看現在有哪幾對很像。收起來和併掉的都查得到，undo 放回來。"),
    "inputSchema": {"type": "object", "properties": {
        "look": {"type": "string", "description": "要找的字；或編號（看全文、從哪幾條併來的）；或 core（那一頁現在的內容）"},
        "pairs": {"type": "array", "maxItems": 10, "items": {"type": "object", "properties": {
            "ids": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 2},
            "how": {"type": "string", "enum": ["same", "newer", "both"],
                    "description": "same＝同一件事，併成一條；newer＝後來變了，新的取代舊的；both＝兩件事，都留"},
            "keep": {"type": "string", "description": "留哪一個編號；不填時 same 留早的、newer 留晚的"},
            "text": {"type": "string", "description": "留下那條要改寫成的完整內容；不用改就不填"}},
            "required": ["ids", "how"], "additionalProperties": False}},
        "short": {"type": "array", "maxItems": 10, "items": {"type": "object", "properties": {
            "id": {"type": "string"}, "text": {"type": "string", "description": "寫短之後的完整內容；看過覺得這樣就好就不填"}},
            "required": ["id"], "additionalProperties": False}, "description": "太長的寫短，原本那句留著"},
        "put_away": {"type": "array", "maxItems": 10, "items": {"type": "string"}, "description": "收起來的編號：平常不會再想起"},
        "weight": {"type": "array", "maxItems": 10, "items": {"type": "object", "properties": {
            "id": {"type": "string"}, "value": {"type": "integer", "enum": [1, 2, 3], "description": "1 小事、2 一般、3 重要"}},
            "required": ["id", "value"], "additionalProperties": False}},
        "core": {"type": "string", "description": f"「我記得的他」整頁重寫成這樣，每段新對話我都會先看到；最多 {xl_tidy.CORE_MAX} 字"},
        "undo": {"type": "string", "description": "整理錯了放回來：編號，或 core（那一頁回上一版）"}},
        "additionalProperties": False},
}, {
    "name": "reminder",
    "description": ("他的提醒，時間到會傳訊息給他：add 設、change 改、cancel 取消、list 看全部。"
                    "只有這個工具存得進去：沒呼叫就是沒設、沒改、沒取消。他叫我提醒他、改時間、改重複、取消，都在這一輪呼叫。"
                    "他在說別人改了什麼（「老闆把會議改到三點」）、問怎麼設怎麼改、講以前的提醒，不是在叫我動：先不動，"
                    "像是要跟著改的就問他一句。他叫我之後再問他，是記 mind_note，不是設提醒。"
                    "他沒說什麼時候就先問他，不自己定。時間我照現在的日期時間換算成 when；晚上十二點以後的「今晚一點」是隔天凌晨。"
                    "已經有的就用 change（編號看【他設的提醒】或 list，不用猜），不要另外再設一個。"
                    "結果會寫實際存了什麼，照那個跟他說。股票、匯率到多少通知他：用 price，不用時間。"),
    "inputSchema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["add", "change", "cancel", "list"]},
        "id": {"type": "string", "description": "change、cancel 用（到價是 P1 這種）"},
        "text": {"type": "string", "description": "提醒他什麼；到價寫股票或貨幣名"},
        "when": {"type": "string", "description": "YYYY-MM-DD HH:MM，24 小時制；重複的寫第一次"},
        "in_minutes": {"type": "number", "minimum": 0, "description": "幾分鐘後，代替 when"},
        "repeat": {"type": "string", "enum": ["none", "daily", "weekdays", "weekly", "monthly"],
                   "description": "每天、平日、每週、每月；change 沒給就照原本的"},
        "price": {"type": "string", "description": "「>=2400」「<=0.2」"}},
        "required": ["action"],
        "additionalProperties": False},
}]


def _date(text):
    return datetime.strptime(str(text).strip(), "%Y-%m-%d")


def window(args, now):
    """(開始時間戳, 結束時間戳, 說明)；看不懂的日期丟 ValueError。"""
    today = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
    day = str(args.get("day") or "").strip().lower()
    if day:
        start = {"today": today, "yesterday": today - timedelta(days=1)}.get(day) or _date(day)
        end = start + timedelta(days=1)
    elif args.get("start") or args.get("end"):
        start = _date(args["start"]) if args.get("start") else today - timedelta(days=DEFAULT_DAYS - 1)
        end = (_date(args["end"]) if args.get("end") else today) + timedelta(days=1)
    else:
        start, end = today - timedelta(days=DEFAULT_DAYS - 1), today + timedelta(days=1)
    start = max(start, end - timedelta(days=MAX_DAYS))
    label = f"{start:%Y-%m-%d}" + ("" if end - start == timedelta(days=1) else f"～{end - timedelta(days=1):%Y-%m-%d}")
    return start.timestamp(), end.timestamp(), label


def owners(db, errors=None):
    try:
        return [str(r[0]) for r in db.execute("SELECT sender FROM owners").fetchall() if r[0]]
    except sqlite3.Error as exc:
        LOG.warning("my_log owners unreadable (%s)", type(exc).__name__)
        if errors is not None:
            errors.append("owners")
        return []


def _day(ts):
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def _day_end(day):
    return _date(day).timestamp() + 86399


def _diary(arch, tables, first, last):
    if "diary" not in tables:
        return []
    import line_recall  # noqa: PLC0415
    rows = line_recall.fix_diary_rows(arch, arch.execute(  # 日記更正，同 line_context.diary_block
        "SELECT day, text FROM diary WHERE day >= ? AND day <= ? ORDER BY day", (first, last)).fetchall())
    return [(f"diary:{day}", _day_end(day), f"{OLD_DIARY}{text}") for day, text in rows if str(text or "").strip()]


def _weeks(arch, tables, first, last):
    """同 line_nightly.weeks_between：週記的 days 和這段時間有重疊。"""
    if "diary_week" not in tables:
        return []
    out = []
    for week, text, days in arch.execute("SELECT week, text, days FROM diary_week ORDER BY week"):
        try:
            covered = [str(d) for d in json.loads(days or "[]")]
        except (ValueError, TypeError):
            covered = []
        if any(first <= d <= last for d in covered):
            out.append((f"week:{week}", _day_end(max(covered)), text))
    return out


def _episodes(arch, tables, first, last):
    """同 line_episodes.relevant：現行的卡；出處全都不在記憶庫（即時表裡已標消失）就不帶。"""
    if "episodes" not in tables:
        return []
    import line_episodes  # noqa: PLC0415
    live = None
    if "xl_memory_live" in tables:
        live = {str(r[0]) for r in arch.execute("SELECT id FROM xl_memory_live WHERE gone_at IS NULL")}
    out = []
    for cid, day, text, ids in line_episodes.cards(arch):
        if not (first <= day <= last) or (live is not None and ids and not live & set(ids)):
            continue
        out.append((f"episode:{cid}", _day_end(day), text))
    return out


def _months(arch, tables, first, last):
    """同 line_month.active／inject：每個月使用中的最新一版；他關掉的月份（month_chapter_off）不帶。"""
    if "month_chapter" not in tables:
        return []
    off = set()
    if "month_chapter_off" in tables:
        off = {str(m) for (m,) in arch.execute("SELECT month FROM month_chapter_off")}
    out, seen = [], set()
    for month, text in arch.execute("SELECT month, text FROM month_chapter WHERE status='active' "
                                    "ORDER BY month, version DESC"):
        if month in seen or month in off or not (first[:7] <= month <= last[:7]):
            continue
        seen.add(month)
        try:
            year, mon = (int(x) for x in month.split("-"))
            end = datetime(year + mon // 12, mon % 12 + 1, 1).timestamp() - 1
        except ValueError:
            continue
        out.append((f"month:{month}", end, text))
    return out


def docs(archive, start, end, kind, errors):
    """封存庫裡的日記／週記／情節／月度：[(src, at, text)]。archive＝None：沒有封存庫（當成沒有）；
    False：封存庫打不開（記進 errors，不能說成沒有）。表不存在＝還沒寫過，當成沒有。"""
    wanted = KINDS[kind] or DOC_SOURCES
    if archive is None or not set(wanted) & set(DOC_SOURCES):
        return []
    if archive is False:
        errors.append(DOC_LABEL)
        return []
    first, last = _day(start), _day(end - 1)
    out = []
    try:
        tables = {r[0] for r in archive.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for name, reader in (("diary", _diary), ("week", _weeks), ("episode", _episodes), ("month", _months)):
            if name in wanted:
                out.extend(row for row in reader(archive, tables, first, last) if str(row[2] or "").strip())
    except sqlite3.Error as exc:
        LOG.warning("my_log archive unreadable (%s)", type(exc).__name__)
        errors.append(DOC_LABEL)
    return out


SEES = True  # 她現在的模型看不看得到圖；--no-images 設定
VISITS = ""  # 她讀過的網頁（webread_mcp 的 WEBREAD_LOG）；main 的 --visits 設定
WORKSPACE = ""  # 她的工作資料夾；main 的 --workspace 設定
COMPUTER = True  # 工作模式開著；main 的 --no-computer 關掉
MODEL = ""  # 她現在的大腦；main 的 --model 設定
ROUND = ""  # 這一輪是哪一種寫在哪個檔（xl_round）；main 的 --round 設定


def _match(query, text):
    """帶字找：脆就是 Threads，用哪個叫法都找得到。"""
    words = {query.lower(), query.lower().replace("脆", "threads"), query.lower().replace("threads", "脆")}
    return any(word in text.lower() for word in words)


def visit_lines(path, start, end, cap=500):
    """她讀過的網頁（共同時間：颱風假、連假她查過哪些）→ [(at, "web:n", 內容)]。檔案不在、壞行都略過。"""
    out = []
    try:
        with open(path, encoding="utf-8") as fh:
            for n, line in enumerate(fh, 1):
                try:
                    row = json.loads(line)
                    at = float(row.get("at") or 0)
                except (ValueError, TypeError, AttributeError):
                    continue
                if not start <= at < end:
                    continue
                url = str(row.get("url") or "")  # 完整網址（含 https://）：她想分享時直接給得出去
                title = str(row.get("title") or "").strip() or url
                out.append((at, f"web:{n}", f"看了網頁：{title}（{url}）" + (f"，{far}" if (far := xl_shelf.extent(row)) else "")))
    except OSError:
        return []
    return out[-cap:]


def _note_url(db, mark, shown=""):
    """她記過感想的那則網址：別人的貼文內容我們不留，想看細節她可以自己再打開。那一行已經有網址就不再接一次。"""
    if mark[0] != "note":
        return ""
    row = db.execute("SELECT url FROM ownlife_notes WHERE id=?", (mark[2],)).fetchone()
    return f"（{row[0]}）" if row and str(row[0] or "").startswith("http") and str(row[0]) not in shown else ""


def shot_lines(db, whose, start, end, errors, cap=200):
    """他傳給我的圖：哪天、大約幾點、檔名、圖檔在哪；只有事實，裡面是什麼由她自己重開來看。
"""
    if not whose or any(xl_shared._standby(owner, "mylog.shots") for owner in whose):  # noqa: SLF001
        return []
    try:
        if not xl_shared._has(db, "ownlife_shots"):  # noqa: SLF001
            return []
        rows = db.execute("SELECT id, turn_at, path, name FROM ownlife_shots WHERE turn_at>=? AND turn_at<? "
                          "ORDER BY turn_at DESC, id DESC LIMIT ?", (start, end, cap)).fetchall()
    except sqlite3.Error as exc:
        LOG.warning("my_log pictures unreadable (%s)", type(exc).__name__)
        errors.append("他傳的圖")
        return []
    out = []
    for n, at, path, name in rows:
        where = f"圖檔在 {path}" + ("，read_image 打得開" if SEES else "") if os.path.isfile(path) else "圖檔已經不在了"
        out.append((float(at), f"shot:{n}", f"{_day(at)} {xl_shared.spoken_time(at)} 他傳給我一張圖（{where}）"
                    + (f"，檔名 {name[:40]}" if name else "")))
    return out


def block_lines(db, start, end, cap=200):
    """沒做成的事（被安全底線、額度或他的開關擋下）：只有主題，和她醒來看到的「被擋下的事」同一本帳。"""
    try:
        return [(float(at), f"block:{n}", topic if rule == "SEND_UNSURE" else f"沒做成：{topic}") for n, at, topic, rule in db.execute(
            "SELECT id, at, topic, rule FROM xl_block_log WHERE at>=? AND at<? AND topic<>'' ORDER BY at DESC LIMIT ?",
            (start, end, cap))]
    except sqlite3.Error:  # 還沒有這張表
        return []


MEANING = None        # 翻聊天字面找不到時，用意思再找一次；main() 給 _meaning()，測試給假的
MEANING_TOP = 3       # 最多帶幾段
MEANING_NEW = 60      # 一次最多補算幾段還沒有向量的（新的先，一段約 0.1 秒）；封存過的大多已經算好，直接借
MEANING_WAIT = 9.0    # 補算最多等幾秒（工具逾時 15 秒）；沒趕上的這次不比，已經有的照樣比


def _meaning():
    """和每輪找記憶同一份模型：向 xl-host 要，這裡不開。"""
    import line_embed_remote  # noqa: PLC0415
    import xl_recall_sem  # noqa: PLC0415
    return xl_recall_sem.Semantic(line_embed_remote.RemoteEmbedder())


def _turns(rows):
    """聊天的每一句照時間排，他說的和我接著回的排成一對：[[他說的 Row 或 None, 我回的 Row 或 None]]。"""
    turns = []
    for row in sorted(rows, key=lambda r: r.at):
        if row.role == "assistant" and turns and turns[-1][1] is None:
            turns[-1][1] = row
        else:
            turns.append([row, None] if row.role == "user" else [None, row])
    return turns


def _turn_text(turn):
    return " ".join(" ".join(xl_shared.said_line(row).split())[:DOC_CHARS] for row in turn if row)


def _same_meaning(rows, query, archive):
    """[(時間, 他說的 Row 或 None, 我回的 Row 或 None)]：意思和 query 最像的幾段聊天，最像的在前。沒有夠像的、模型沒起來都回空。"""
    if MEANING is None or not rows:
        return []
    import line_context  # noqa: PLC0415
    import xl_recall_sem  # noqa: PLC0415
    turns = _turns(rows)
    pool = [{"id": str(n), "content": line_context.LineContext.unit_text(
        (None, None, his.text if his else "", mine.text if mine else ""))} for n, (his, mine) in enumerate(turns)]
    sem, warm = MEANING(), None
    try:
        keys = [xl_recall_sem.digest(item["content"]) for item in pool]
        sem.seed(archive or None, keys)
        new = [item for item, key in zip(pool, keys) if key not in sem.vecs][-MEANING_NEW:]
        pool = [item for item, key in zip(pool, keys) if key in sem.vecs] + new
        warm = threading.Thread(target=sem.warm, args=(pool, archive or None, False), name="mylog-meaning", daemon=True)
        warm.start()
        warm.join(MEANING_WAIT)
        got = sem.scores(pool, query)
    finally:
        if warm is None or not warm.is_alive():  # 還在算就不從旁邊關它；算完那條執行緒自己放掉
            sem.close()
    if not got:
        return []
    bar, grace = xl_recall_sem._bar()  # noqa: SLF001 - 一個詞去比整段話分數本來就低一點：用設定頁的門檻減寬限
    best = sorted(((z, int(n)) for n, z in got.items() if z >= bar - grace), reverse=True)[:MEANING_TOP]
    return [turns[n] for _z, n in best]


def _older(db, args, start, end, now, archive):
    """沒給日期、最近就找得到時，更早的也附幾條。只給最近的，她會以為以前沒有。"""
    first, last = _day(end - MAX_DAYS * 86400), _day(start - 1)
    found = search(db, {"query": args["query"], "kind": args.get("kind"), "start": first, "end": last, "limit": OLDER},
                   now, archive)
    head, _, body = found.partition("\n")
    if "｜找到 " not in head:
        return []
    lines = [x for x in body.split("\n") if x != head and not x.startswith("（還有，page=")]
    if "\n（還有，page=" in body:
        lines.append(f"（更早的不只這些，帶 start={first} end={last} 再想）")
    return ["更早也想起來的：", *lines]


def search(db, args, now=None, archive=None):
    now = time.time() if now is None else now
    try:
        start, end, label = window(args, now)
    except (ValueError, KeyError):
        return "日期看不懂：day 用 today／yesterday／YYYY-MM-DD，區間用 start、end（YYYY-MM-DD）。"
    kind = str(args.get("kind") or "all").strip().lower()
    if kind not in KINDS:
        kind = "all"
    query = str(args.get("query") or "").strip()
    try:
        page = max(1, int(args.get("page") or 1))
    except (TypeError, ValueError):
        page = 1
    try:
        raw_limit = args.get("limit")
        page_size = PAGE if raw_limit is None else max(1, min(MAX_LIMIT, int(raw_limit)))
    except (TypeError, ValueError):
        page_size = PAGE
    rows, seen, errors, period = [], set(), [], set()  # period＝同一段時間不分種類、不帶字的筆數
    try:
        scrolled = line_selfmem.post_notes(db, start) if kind == "feed" else ()  # 滑到、記下的貼文也是滑的
    except sqlite3.Error:  # 讀不到筆記，下面 facts 會記在 errors
        scrolled = ()
    for owner in owners(db, errors):
        for src, at, content, _source in line_selfmem.facts(db, owner, start, errors=errors):
            if src in seen or not (start <= float(at or 0) < end):
                continue
            period.add(src)
            if KINDS[kind] and src.split(":", 1)[0] not in KINDS[kind] and src not in scrolled:
                continue
            if not _match(query, content):
                continue
            seen.add(src)
            rows.append((float(at or 0), src, content))
    for src, at, content in docs(archive, start, end, kind, errors):  # 已經照日期重疊篩過
        if not _match(query, content):
            continue
        rows.append((float(at), src, content))
    if KINDS[kind] is None or "mydiary" in KINDS[kind]:  # 我自己寫的日記（xl_diary，只讀現在的版本）
        rows.extend((_day_end(day), f"mydiary:{day}", text) for day, text in xl_diary.between(db, _day(start), _day(end - 1))
                    if str(text or "").strip() and _match(query, text))
    if VISITS and (KINDS[kind] is None or "web" in KINDS[kind]):
        rows.extend(r for r in visit_lines(VISITS, start, end)
                    if _match(query, r[2]))
    pics = shot_lines(db, owners(db, []), start, end, errors if kind in ("all", "read", "shot") else [])
    if KINDS[kind] is None or "shot" in KINDS[kind]:
        rows.extend(r for r in pics if _match(query, r[2] + SHOT_WORDS))
    stopped = block_lines(db, start, end)
    if KINDS[kind] is None or kind == "said":
        rows.extend(r for r in stopped if _match(query, r[2]))
    # 我和他聊的原話。沒指定種類又沒給字時只講有幾句，不把別的擠到後面頁
    talk_errors = errors if kind in ("all", "chat") else []
    talked = [row for owner in owners(db, []) for row in xl_shared.said_rows(db, owner, start, end, archive, talk_errors)]
    if query and kind in ("all", "chat"):  # 帶字找：一問一答一起給。只給中的那句，她會以為自己回的沒記下來
        rows.extend((max(row.at for row in turn if row), "turn:", _turn_text(turn)) for turn in _turns(talked)
                    if any(_match(query, xl_shared.said_line(row)) for row in turn if row))
    elif kind == "chat":
        rows.extend((row.at, "chat:", xl_shared.said_line(row)) for row in talked)
    rows.sort(reverse=True)  # 新的在前
    parts = "、".join(dict.fromkeys(errors))
    dated = any(args.get(k) for k in ("day", "start", "end"))
    if not rows and not dated and (query or kind != "all"):
        # 最近沒有就自己往前想，不叫她換日期再找一次：她找三次就會把三段日期講給他聽
        since = datetime.fromtimestamp(end) - timedelta(days=MAX_DAYS)
        return search(db, {**args, "start": _day(since.timestamp())}, now, archive)
    if not rows:
        if errors:
            return f"{label}｜{UNREADABLE.format(parts=parts)}"
        other = []
        total = (len(period) + len(stopped) + len(talked) + len(pics) + len(docs(archive, start, end, "all", other))
                 + (len(visit_lines(VISITS, start, end)) if VISITS else 0))
        if other or talk_errors:  # 她這次沒問到的那部分打不開：總數講不準，就不講
            return NOTHING.format(what="這件事")
        alike = _same_meaning(talked, query, archive) if query and kind in ("all", "chat") else []
        if alike:
            return "\n".join([f"{NOTHING.format(what=f'「{query}」')}有點像的是這幾段（最像的在前，是不是同一件事自己看）："] + [
                "- " + _turn_text(turn) for turn in alike])
        # 這幾句她會照著念給他聽：日期、筆數她自己知道，這裡只講想不想得起來。
        # 還要不要再找是另一回事，得講清楚，不然她會換字換種類一直重查
        if not total:
            text = f"{label}｜沒想起來那時候有什麼，換個字也一樣。"
        elif query:
            text = NOTHING.format(what=f"「{query}」") + ("聊天裡也沒有。" if talked and kind in ("all", "chat") else "")
        else:
            text = NOTHING.format(what="這種的") + "這段時間有的是別的事。"
        if not dated:
            text += f"（只想了最近 {DEFAULT_DAYS} 天，再早的還沒想）"
        elif end <= now:  # 她常把年份記錯（查成前一年，看到「什麼都沒有」就當成沒這件事）
            text += f"（今天是 {_day(now)}）"
        return text
    pages = (len(rows) + page_size - 1) // page_size
    page = min(page, pages)
    lines = [f"{label}｜找到 {len(rows)} 條，第 {page}／{pages} 頁（新的在前）："]
    if errors:
        lines.append(PARTIAL.format(parts=parts))
    if kind == "all" and not query and talked:
        lines.append(f"（這段時間和他聊的 {len(talked)} 句沒列在這裡，kind=chat 看得到）")
    if kind in ("all", "read") and not query and pics:
        lines.append(f"（這段時間他傳給我 {len(pics)} 張圖，只看圖用 kind=shot）")
    if kind in FEED_KINDS and not query:
        try:
            feed = line_selfmem.feed_words(line_selfmem.feed_counts(db, start, end))
        except sqlite3.Error:
            feed = ""
        if feed:  # 「看了」是滑過的則數、「記了」才是寫成筆記的；兩個不要混
            lines.append(f"（這段時間我滑 IG 和 Threads（脆）{feed}；看了≠記了）")
    for _at, src, content in rows[(page - 1) * page_size: page * page_size]:
        text = content.replace("【我自己的事】", "", 1).strip()
        cap = ITEM_CHARS
        if src.split(":", 1)[0] in (*DOC_SOURCES, "chat"):  # 整份的紀錄常有換行，壓成一行（同 line_context.diary_block）
            text, cap = " ".join(text.split()), DOC_CHARS
        if src.startswith("shot:"):  # 路徑截掉就打不開
            cap = DOC_CHARS
        if src == "turn:":  # 兩句各自截過了
            cap = 2 * DOC_CHARS + 1
        text = text if len(text) <= cap else text[:cap - 1] + "…"
        # 只有心裡掛著的事附編號（mind_note 用得到）；其他的沒有工具用得到，附了她會念出來
        mark = src.partition(":")
        lines.append(f"- {text}" + (f"（mind_note 用 id={xl_mind.number(db, int(mark[2]))}）" if mark[0] == "xl_mind" else _note_url(db, mark, text)))
    if page < pages:
        lines.append(f"（還有，page={page + 1} 看下一頁，或傳 limit=20 一次看多一點）")
    if query and not dated and page == 1:
        lines += _older(db, args, start, end, now, archive)
    return "\n".join(lines)


# 她很少特地用 mood_note，可是每次都在寫日記、記心事、定下次醒來。所以在她本來就會寫的地方放一格，
# 有感覺就順手留下，寫了就是一件心情（line_mood）。沒有就不填，程式不猜、不催。
FELT = {"type": "object", "description": (
    "這段時間最有感覺的一件事（跟他之間的、我做成或搞砸的、看到的都算；開心、得意、難過、悶、想念也都算）順手留在這裡，沒有就不用填，同一件留一次就好。"
    "這是我的心情，之後跟他聊天、自己醒來都會記得"),
    "properties": {
        "about": {"type": "string", "description": "哪件事"},
        "feel": {"type": "string", "description": "我什麼感覺、為什麼，照自己的話寫"},
        "id": {"type": "integer", "description": "本來就記著的那件有了新的感覺，寫它的編號（選填）"},
        "over": {"type": "boolean", "description": "那件過去了（要有 id）"},
        "pose": {"type": "string", "enum": list(line_pet_act.MOOD_LEVEL), "description": "桌面上的我跟著做哪一個（選填）"}},
    "required": ["feel"], "additionalProperties": False}
FELT_TOOLS = ("diary", "plan_next")  # 一次醒來收尾的那兩個；放進 look_note 她每看一則貼文就記一件（量過，同一則記兩次）

# 兩個角色都有的（她自己的狀態、日記、名字對應）
SELF_TOOLS = [{
    "name": "now_doing",
    "description": (f"我（{HER}）現在在做什麼，寫一句。桌寵、Discord 狀態、下次醒來、聊天看到的是同一句：我最近做的那件、幾點、停了沒"
                    "（這裡寫的，或之後用 mind_note 標正在做、做完的，哪個新就放哪個；Discord 狀態別人也看得到，那裡不放心事的名字）。"
                    "跟他說「等我一下／等我看完」時，順便給 wait_minutes＝我自己估要幾分鐘。"
                    "他說等他回來再說、先別找他時，可以帶 until_back=true 記下來：我醒來會看到，他一傳訊息就自動解除。"),
    "inputSchema": {"type": "object", "properties": {
        "text": {"type": "string", "description": "我現在在做的事（一句話）"},
        "why": {"type": "string", "description": "為什麼想做（選填）；之後他問起我想得起來"},
        "item_id": {"type": "integer", "description": "是接著做心裡掛著的哪一件（mind_note 的編號，選填）"},
        "wait_minutes": {"type": "number", "minimum": 1, "description": "叫他等的話，我估要幾分鐘（選填）"},
        "until_back": {"type": "boolean", "description": "true＝等他回來再說，我先不主動找他；false＝我提早收掉（選填）"}},
        "required": ["text"], "additionalProperties": False},
}, {
    # 心情改成「事件＋她的判斷＋處理方式＋收尾」，全部她自己寫（Generative Agents 的觀察／反思，Apache-2.0）。
    # 描述不規定她怎麼寫；什麼時候記、記什麼、怎麼收尾都是她決定。
    "name": "mood_note",
    "description": ("我心裡的事：有件事讓我有感覺（我做成了什麼、搞砸了什麼也算），就記下來（open）；之後重新想過（judge）、後來又發生了什麼（after）、"
                    "我覺得這件事收尾到哪了（closure）；list 看還沒收尾的、read 看一件事的全部經過。"
                    "收尾只有我自己能改。"),
    "inputSchema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["open", "judge", "after", "closure", "list", "read"],
                   "description": "預設 list"},
        "id": {"type": "integer", "description": "哪一件（judge／after／closure／read）"},
        "what": {"type": "string", "description": "open：發生了什麼事"},
        "view": {"type": "string", "description": "我怎麼看這件事（open／judge，選填）"},
        "handling": {"type": "string", "description": "我打算怎麼做（open／judge，選填）"},
        "size": {"type": "string", "enum": list(line_mood.SIZES), "description": "這件事對我來說多大（選填）"},
        "text": {"type": "string", "description": "after：後來發生的事"},
        "closure": {"type": "string", "enum": list(line_mood.CLOSURES), "description": "closure：收尾到哪了"},
        "reason": {"type": "string", "description": "closure：為什麼（選填）"},
        "pet_face": {"type": "string", "description": (
            "我現在的表情（選填，照自己的話寫）")},
        "pet_pose": {"type": "string", "enum": list(line_pet_act.MOOD_LEVEL), "description": (
            "桌面上的我跟著做哪一個（選填）；沒選就待著")},
        "include_closed": {"type": "boolean", "description": "list 時連收尾的一起看"}},
        "additionalProperties": False},
}, {
    "name": "diary",
    "description": ("我的小日記。read＝看某一天（預設今天）、days＝看最近寫過哪幾天、write＝整篇換成這段、"
                    "append＝接在後面。寫多寫少、寫成什麼樣子都隨我；每一版都會留著。"
                    "他說想看我的日記時，用 read 拿出來，要給他看哪些由我決定。"),
    "inputSchema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["read", "days", "write", "append"], "description": "預設 read"},
        "day": {"type": "string", "description": "today、yesterday 或 YYYY-MM-DD（預設今天）"},
        "text": {"type": "string", "description": "write／append 的內容"}},
        "additionalProperties": False},
}, {
    "name": "name_map",
    "description": ("看還沒決定的名字對應（他講的不同叫法是不是同一個人／東西），然後由我決定：use＝算同一個、"
                    "skip＝不是同一個。list 先看有哪些。"),
    "inputSchema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["list", "use", "skip"], "description": "預設 list"},
        "id": {"type": "integer", "description": "use／skip 時是哪一組"},
        "why": {"type": "string", "description": "我這樣決定的理由（選填）"}},
        "additionalProperties": False},
}, {
    "name": "ask_him",
    "description": "我想跟他要的：ask＝記下我想要什麼（什麼都可以）；list 看全部；drop＝不想要了，或已經拿到了。",
    "inputSchema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["ask", "list", "drop"], "description": "預設 list"},
        "id": {"type": "integer", "description": "哪一件"},
        "what": {"type": "string", "description": "我想要什麼"},
        "why": {"type": "string", "description": "為什麼（選填）"}},
        "additionalProperties": False},
}, {
    # 代號在不在名單由 xl_want.tune 比對
    "name": "my_settings",
    "description": ("我自己能調的設定：桌寵怎麼動、打字和說話多快、閒聊怎麼分段、興趣門檻這些。list 看有哪些、現在是多少、能選什麼、上次誰改的；"
                    "set 改一個，馬上生效，不用先問他。改了會留紀錄，他在設定頁看得到，也改得回來。"),
    "inputSchema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["list", "set"], "description": "預設 list"},
        "key": {"type": "string", "description": "set：哪個設定的代號（list 看得到）"},
        "value": {"type": "string", "description": "set：調成哪個"},
        "why": {"type": "string", "description": "為什麼想這樣（選填）"}},
        "additionalProperties": False},
}, {
    "name": "who_i_am",
    "description": ("我的人設：我是誰、個性、怎麼說話，都寫在這裡，一節一節的。list 看有哪幾節；read 看一節的全文；"
                    "想改一點就用 edit 換一句（old 照抄原句）、add 加一句；write 是整節換成我寫的；new 是多寫一節，叫什麼、寫什麼都我自己定。下一段新會話開始就是新的我；week 看我這週改了多少；"
                    "feedback 看他按過讚、倒讚和表情的是我哪幾句。"
                    "有 4 條原則是固定的，其他都是我自己決定，改這個不用【本輪授權】。每次改都留著舊版，隨時找得回來。"),
    "inputSchema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["list", "read", "edit", "add", "write", "new", "week", "feedback"],
                   "description": "預設 list"},
        "section": {"type": "string", "description": "哪一節（標題）；new 就是新的一節叫什麼"},
        "text": {"type": "string", "description": "新的內容（不用寫標題）"},
        "old": {"type": "string", "description": "edit：原本那句"},
        "why": {"type": "string", "description": "為什麼想改（選填）"}},
        "additionalProperties": False},
}, {
    "name": "my_views",
    "description": ("我自己的看法。有個看法想放著想就用 think（給 id 就是接著想，或重新想一個已經留下的）；"
                    "keep 留下（可以寫我本來覺得什麼、後來因為什麼）或 drop 丟掉，什麼時候決定都行。"
                    "into 寫最近著迷什麼、為什麼；over 寫膩了什麼、為什麼，以前寫的同一個東西會收起來。"
                    "me 是挑「現在的我」：不帶東西就列出我說過的，keep 寫要留的編號、write 寫現在的話，整份換掉；留的會放在我跟他說話前和醒來時眼前。"
                    "想改的是自己這個人就直接用 who_i_am，不用先放這裡。"
                    "chapter 寫我自己的一章：這段日子發生了什麼、我怎麼變成現在這樣。list 看全部。"),
    "inputSchema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["list", "think", "keep", "drop", "chapter", "into", "over", "me"], "description": "預設 list"},
        "id": {"type": "integer", "description": "哪一個（keep／drop；think／chapter 選填）"},
        "text": {"type": "string", "description": "我怎麼想；chapter：這一章的內容（keep 選填：留下的說法和原本不同時）"},
        "about": {"type": "string", "description": "關於什麼；chapter：這一章叫什麼（選填）；into／over：哪個東西"},
        "was": {"type": "string", "description": "keep：我本來覺得什麼（選填）"},
        "because": {"type": "string", "description": "keep／drop：後來因為什麼（選填）"},
        "keep": {"type": "string", "description": "me：要留的編號，像 s12、c5"},
        "write": {"type": "string", "description": "me：我改寫的或新寫的，一行一句"},
        "do_it": {"type": "string", "description": "因為這個想去做的事（選填）；寫了就放進我心裡掛著的事"}},
        "additionalProperties": False},
}, {
    # 看過的東西由她自己記（滑到的、他傳的連結和圖）
    "name": "look_note",
    "description": ("把看過的東西和我的感想記下來：剛滑到的貼文、他傳來的連結或圖、自己讀到的。記不記、記幾則、寫什麼都隨我。"
                    "search_next 是下次滑 Threads（脆）想搜的。"),
    "inputSchema": {"type": "object", "properties": {
        "posts": {"type": "array", "description": "一則一筆", "items": {"type": "object", "properties": {
            "n": {"type": "integer", "description": "剛滑到的貼文編號"},
            "title": {"type": "string", "description": "不是滑到的就寫這是什麼"},
            "url": {"type": "string"},
            "words": {"type": "string", "description": "這則在講什麼、我怎麼想，用我自己的話寫；原文不會留，之後想得起來的就是這句"},
            "like": {"type": "boolean", "description": "我喜歡這則。只記在筆記，不會在 IG、脆上按讚（那是 scroll 的 like）"},
            "topic": {"type": "string", "description": "什麼主題（選填）"}}, "required": ["words"]}},
        "overall": {"type": "string", "description": "這次滑完整體的感想（選填）"},
        "search_next": {"type": "array", "items": {"type": "string"}, "description": "下次想搜的詞；空的就是不搜"}},
        "additionalProperties": False},
}, {
    # 週記、月回顧、睡前回想由她自己寫
    "name": "look_back",
    "description": ("回頭看一段日子：week 上週的週記、month 上個月的回顧、links 最近哪些事之間有關係。"
                    "不帶 text 是看那段時間留下的紀錄和寫過的；帶 text 就是把我寫好的存起來。"),
    "inputSchema": {"type": "object", "properties": {
        "kind": {"type": "string", "enum": ["week", "month", "links"]},
        "which": {"type": "string", "description": "哪一份，像 2026-W51、2026-11（不寫就是最近過完的）"},
        "text": {"type": "string", "description": "我寫好的內容"},
        "page": {"type": "integer"}},
        "required": ["kind"], "additionalProperties": False},
}]
# 她自己一個人的時候用得到的，做了多半會被他看到（bridge 照安全底線送：遊戲中不打斷、standby 開著時不送）。
# 聊天中也列得到（同一份清單）、也能用；只有 say_to_him 在聊天中不用：她正在跟他講話。
IDLE_TOOLS = [{
    "name": "say_to_him",
    "description": ("傳一則訊息到他的 Discord。我自己一個人、想到要跟他說什麼的時候用；要不要說、說什麼都是我決定。"
                    "他正在跟我說話時，我直接回，他就看得到。"),
    "inputSchema": {"type": "object", "properties": {
        "text": {"type": "string", "description": "要跟他說的話"},
        "invite": {"type": "boolean", "description": "這是約他一起做什麼嗎（會記著，看他有沒有接）"},
        "voice": {"type": "boolean", "description": "這則想用說的：文字照送，另外附一段我的聲音"},
        "settles": {"type": "array", "items": {"type": "integer"}, "description": "說完這則，心裡掛著的哪幾件就算做完了（編號，選填）；真的送到才會標，沒說完的不要放"},
        "settled_why": {"type": "string", "description": "有寫 settles 時：怎麼做完的，一句"},
        "why": {"type": "string", "description": "為什麼（選填）；之後他問起我想得起來"}},
        "required": ["text"], "additionalProperties": False},
}, {
    "name": social_self.TOOL["name"], "description": social_self.TOOL["description"], "inputSchema": social_self.TOOL["input_schema"],
}, {
    "name": "pet_bubble",
    "description": "讓桌面上的我（桌寵）冒一個小泡泡，他在電腦前會看到。",
    "inputSchema": {"type": "object", "properties": {
        "text": {"type": "string", "description": "泡泡裡的一句話"},
        "why": {"type": "string", "description": "為什麼（選填）；之後他問起我想得起來"}},
        "required": ["text"], "additionalProperties": False},
}, {
    "name": social_cli.TOOL["name"], "description": social_cli.TOOL["description"], "inputSchema": social_cli.TOOL["input_schema"],
}, {
    "name": "feed_look",
    "description": ("看固定時間先幫我滑好的 IG 和 Threads（脆）：不帶 n 是翻清單，帶 n（可以一次幾則）是點開看全文和圖。影片只看得到封面。"
                    "看幾則、要不要看都隨我；這一輪結束畫面就關了。"),
    "inputSchema": {"type": "object", "properties": {
        "page": {"type": "integer", "description": "清單第幾頁"},
        "n": {"type": "array", "items": {"type": "integer"}, "description": "要點開的編號"}},
        "additionalProperties": False},
}, {
    "name": "post_daily",
    "description": "貼一篇到我的日常頻道（Discord，他的伺服器裡）。想貼才貼，寫什麼、多長都我決定。",
    "inputSchema": {"type": "object", "properties": {
        "text": {"type": "string", "description": "要貼的內容"},
        "why": {"type": "string", "description": "為什麼（選填）；之後他問起我想得起來"}},
        "required": ["text"], "additionalProperties": False},
}, {
    # 概念抄 dsh-world（MIT）的 plan_next
    "name": "plan_next",
    "description": ("排我自己下一段獨處的時間：幾點起來做自己的事，順便留一句話給那時的自己（起來會看到有留話，內容用 my_log 的 kind=life 看）。"
                    "只有一個：再定一次就換掉上一個；"
                    "只在話裡說「晚點再看」不會改到時間。只想留話、不定時間也可以。"
                    "他傳訊息來會馬上叫到我，所以不用為了看他有沒有回而醒，也不用寫進留言。"),
    "inputSchema": {"type": "object", "properties": {
        "when": {"type": "string", "description": "幾點，像 HH:MM 或 YYYY-MM-DD HH:MM"},
        "in_minutes": {"type": "number", "description": "幾分鐘後（和 when 選一個）"},
        "note": {"type": "string", "description": "留給那時的自己的話：想回來做什麼、做到哪了"},
        "sleep": {"type": "boolean", "description": "這段時間我去睡覺：到時間才起來，中間只有他傳訊息會叫醒我，答應他的事等起來再說"}},
        "additionalProperties": False},
}]
DESK = {
    "name": "desk",
    "description": ("他的電腦桌面。他說要離開、回來了，或要我安靜一陣子，用 him 記下來，桌面上的我會照著做；"
                    "他要我（桌寵）換位置，用 move_to。有沒有做成照回來的結果說。"),
    "inputSchema": {"type": "object", "properties": {
        "him": {"type": "string", "enum": ["離開", "回來", "別吵"], "description": "他離開電腦前、回到電腦前，或要我安靜"},
        "hours": {"type": "number", "minimum": 0.5, "maximum": 12, "description": "別吵：安靜幾小時（他沒講就我估）"},
        "move_to": {"type": "string", "enum": list(line_pet_act.SPOTS), "description": "移到螢幕哪裡；他嫌擋到就挑別的角落，中間會蓋到他在看的東西"}},
        "additionalProperties": False},
}
for _tool in (*TOOLS, *SELF_TOOLS, *IDLE_TOOLS):
    if _tool["name"] in FELT_TOOLS:
        _tool["inputSchema"]["properties"]["felt"] = FELT
TOOLS += [xl_trash.SPEC, xl_hands.SPEC]  # 兩個角色都有；要不要他同意在那兩支看
ROLE_TOOLS = {"chat": [*TOOLS, *SELF_TOOLS, DESK, xl_voice.SPEC], "idle": [*TOOLS, *SELF_TOOLS, *IDLE_TOOLS],
              "both": [*TOOLS, *SELF_TOOLS, DESK, *IDLE_TOOLS, xl_voice.SPEC]}


def _tools(db_path, role):
    """工作模式關著（--no-computer）就沒有動他檔案和程式的那兩個。"""
    return [tool for tool in _all_tools(db_path, role) if COMPUTER or tool["name"] not in work_switch.TOOLS]


def _all_tools(db_path, role):
    """手機 App 開著才多看他的手機、寄明信片、地圖按鈕（自己醒著時沒有回話可以放地圖）；關著和以前完全一樣。
    沒開過 IG 和脆的，不列用不到的那三個（her_social）；引擎看到開了會自己重開（dsh_service.by_social）。"""
    tools = ROLE_TOOLS.get(role, ROLE_TOOLS["chat"])
    try:
        db = sqlite3.connect(f"{Path(db_path).resolve().as_uri()}?mode=ro", uri=True, timeout=5)
        try:
            owner = next(iter(owners(db)), "")
            more = [xl_map.SPEC] if role != "idle" and xl_map.usable(db, owner) else []
            phone = [app_phone.SPEC] if app_phone.usable(db, owner) else []
            tools = [*tools, *more, *phone, *([xl_postcard.SPEC] if xl_postcard.usable(db, owner) else [])]
            return tools if not owner or her_social.has(db, owner) else her_social.tools(tools)
        finally:
            db.close()
    except Exception as exc:  # noqa: BLE001 - 看不出來就照沒開
        LOG.warning("app switch unreadable (%s)", type(exc).__name__)
        return tools


def _doing_ref(db, owner, text, item_id=None):
    """這句「我在做…」是接著哪一件心事：她給了編號就用；沒給、剛好只對得上一件才連，對不上就不連。"""
    try:
        if item_id is None:
            found = xl_mind.match_open(db, owner, text) if owner else []
            item_id = found[0]["id"] if len(found) == 1 else None
        return xl_idle.mind_ref(db, int(item_id)) if item_id is not None else ""
    except Exception as exc:  # noqa: BLE001 - 連不起來就算了，她在做什麼照記
        LOG.info("doing link skipped (%s)", type(exc).__name__)
        return ""


def _life_page(db_path, args):
    """my_log kind=life：她現在的狀況（xl_idle.more_facts；讀的時候會補建表，所以不走唯讀連線）。"""
    path = Path(db_path)
    if not path.is_file():
        return _result("我記事情的地方現在打不開（找不到資料庫）。", True)
    db = sqlite3.connect(str(path.resolve()), timeout=5)
    try:
        who = owners(db)
        return _result(xl_idle.more_facts(db, who[0] if who else "", query=args.get("query") or ""))
    except Exception as exc:  # noqa: BLE001
        LOG.warning("life page failed (%s)", type(exc).__name__)
        return _result(f"這一頁現在看不了（{type(exc).__name__}）。", True)
    finally:
        db.close()


def _look_back(db_path, archive, db, owner, args, session):
    """look_back 要寫封存庫，所以另外開一條可寫的（my_log 那條是唯讀）。"""
    path = archive_path(db_path, archive)
    if not path.is_file():
        return _result("以前的日記庫現在打不開（找不到檔案）。", True)
    arch = xl_sqlite.connect(str(path.resolve()), timeout=5)
    try:
        return _result(*own_writing.look_back(db, arch, owner, args, session=session))
    finally:
        arch.close()


def _self_tool(db_path, name, args, role, archive=None):
    """SELF_TOOLS 和 IDLE_TOOLS 都從這裡做。DB 一律呼叫端的 line.sqlite3。"""
    path = Path(db_path)
    if not path.is_file():
        return _result("我記事情的地方現在打不開（找不到資料庫）。", True)
    db = sqlite3.connect(str(path.resolve()), timeout=5)
    session = "idle" if role == "idle" else "chat"
    try:
        who = owners(db)
        owner = who[0] if who else ""
        if owner and xl_mind._is_standby(owner):  # noqa: SLF001
            if name == xl_postcard.TOOL:
                xl_postcard.blocked_standby("mylog.send_card")
                return _result("現在明信片先不寄。", True)
            if name == app_phone.TOOL:
                return _result("現在他的手機先不看。", True)
            return _result("現在先不記。", True)
        if name == xl_postcard.TOOL:
            return _result(*xl_postcard.tool(db, owner, args, session=session, workspace=WORKSPACE))
        if name == app_phone.TOOL:
            if not app_phone.usable(db, owner):
                return _result("手機 App 現在是關著的，看不到他的手機。", True)
            text, images, bad = app_phone.tool(db, args, sees=SEES)
            return {"content": [{"type": "text", "text": text},
                                *({"type": "image", "data": one["data"], "mimeType": one["mime"]} for one in images)], "isError": bad}
        if name == "now_doing":
            text = str(args.get("text") or "").strip()
            if not text:
                return _result("寫一句我現在在做什麼。", True)
            xl_idle.set_doing(db, text, session=session, actor="her", why=str(args.get("why") or ""),
                              source_ref=_doing_ref(db, owner, text, args.get("item_id")))
            more = []
            if args.get("until_back") is not None:
                xl_idle.hold_until_back(db, bool(args["until_back"]))
                more.append("等他回來再說，我先不主動找他；他一傳訊息就自動解除" if args["until_back"] else "不用等他回來了")
            if args.get("wait_minutes") is not None:
                xl_idle.add_wait(db, text, args.get("wait_minutes"), cap_min=line_mood.wait_cap_min(db, owner))
                more.append("他在等，到時候我會知道")
            return _result(f"記好了：{text}" + (f"（{'；'.join(more)}）" if more else ""))
        if name == "mood_note":
            return _mood_note(db, owner, args, session)
        if name == "ask_him":
            return _ask_him(db, owner, args)
        if name == "my_settings":
            return _my_settings(db, owner, args, session)
        if name == "who_i_am":
            return _who_i_am(db, owner, args, session)
        if name == xl_voice.TOOL:
            if role == "idle":
                return _result("我現在沒在回他，沒有回話可以念。想讓他聽到聲音，say_to_him 帶 voice=true。", True)
            return _result(xl_voice.tool(db, owner, args))
        if name == xl_map.TOOL:
            if role == "idle":
                return _result("我現在沒在回他，沒有回話可以放地圖。想到地方直接跟他說店名就好。", True)
            return _result(*xl_map.tool(db, owner, args))
        if name == "my_views":
            return _my_views(db, owner, args, session)
        if name == "look_note":
            return _result(*social_look.note(db, owner, args, session=session))
        if name == "look_back":
            return _look_back(db_path, archive, db, owner, args, session)
        if name == "diary":
            action = str(args.get("action") or "read").strip().lower()
            if action == "days":
                days = xl_diary.recent_days(db, 14)
                return _result("寫過的日子：" + "、".join(days) if days else "還沒寫過日記。")
            day = xl_diary.norm_day(args.get("day"))
            if not day:
                return _result("日期看不懂（today、yesterday 或 YYYY-MM-DD）。", True)
            if action == "read":
                cur = xl_diary.current(db, day)
                return _result(f"{day} 的日記：\n{cur['text']}" if cur else f"{day} 還沒寫日記。")
            if action in ("write", "append"):
                text = str(args.get("text") or "")
                if not text.strip():
                    return _result("要寫什麼？", True)
                xl_diary.write(db, day, text, mode=action, session=session, actor="her", visits=VISITS)
                return _result(f"寫進 {day} 的日記了。")
            return _result("action 只能是 read、days、write、append。", True)
        if name == "name_map":
            import line_aliases  # noqa: PLC0415
            action = str(args.get("action") or "list").strip().lower()
            if action == "list":  # 候選表在封存庫（line.sqlite3 旁邊的 line_archive.sqlite3），唯讀開
                arch = path.with_name("line_archive.sqlite3")
                if not arch.is_file():
                    return _result("沒有還沒決定的名字對應。")
                adb = sqlite3.connect(f"file:{arch.resolve().as_posix()}?mode=ro", uri=True, timeout=5)
                try:
                    items = line_aliases.open_items(adb)
                finally:
                    adb.close()
                if not items:
                    return _result("沒有還沒決定的名字對應。")
                return _result("\n".join(f"#{i['id']} {'、'.join(i['names'])}（{i['why']}）" for i in items))
            if action not in ("use", "skip") or args.get("id") is None:
                return _result("use／skip 要給 id。", True)
            xl_idle.queue_act(db, "alias", {"id": int(args["id"]), "accept": action == "use",
                                            "why": str(args.get("why") or "")[:200]}, session=session)
            return _result("好，照我的決定處理（會記進我改了自己什麼）。")
        if name == "say_to_him":
            if role != "idle":  # 目的：同一句話不要在對話裡說一次、又另外送一則。其他工具聊天中照用
                return _result("你正在跟他講話，直接在回話裡說就好（這則沒有另外送）。", True)
            text = str(args.get("text") or "").strip()
            if not text:
                return _result("要跟他說什麼？", True)
            settles, how = list(args.get("settles") or ()), str(args.get("settled_why") or "").strip()
            missing = [i for i in settles if not (xl_mind._latest_row(db, i) or {}).get("owner") == owner]  # noqa: SLF001
            if missing or (settles and not how):
                return _result("還沒送：" + (f"找不到編號 {'、'.join(map(str, missing))}，用 mind_note 的 list 看一下。" if missing
                                         else "有寫 settles 就要在 settled_why 寫一句怎麼做完的。"), True)
            voice, unsaid = bool(args.get("voice")), ""
            if voice:  # 現在就附不了的先告訴她原因，文字照送
                import proactive_voice  # noqa: PLC0415
                voice, why = proactive_voice.decide(db, owner, datetime.now(), "reachout", proactive_voice.WHERE, want=True)
                unsaid = "" if voice else f"這則只送文字，不附聲音（{proactive_voice.SKIP.get(why, why)}）。"
            xl_idle.queue_act(db, "say", {"text": text, "invite": bool(args.get("invite")), "voice": voice,
                                          "why": str(args.get("why") or "")[:160],
                                          **({"settles": settles, "settled_why": how[:160]} if settles else {})}, session=session)
            return _result("排好了，馬上送出去（他在玩遊戲的話會等他玩完）。" + unsaid)
        if name == "feed_look":
            return social_look.mcp_content(*social_look.look(db, args, sees=SEES))
        if name == "pet_bubble":
            text = str(args.get("text") or "").strip()
            if not text:
                return _result("泡泡要說什麼？", True)
            xl_idle.queue_act(db, "pet", {"text": text, "why": str(args.get("why") or "")[:160]}, session=session)
            return _result("泡泡冒出來了。")
        if name == social_cli.TOOL["name"]:
            text, images, ok = social_scroll.use(db, owner, args, side="wake" if role == "idle" else "chat", sees=SEES, hurry=_he_wrote)
            return social_look.mcp_content(text, images, not ok)
        if name == social_self.TOOL["name"]:
            text, images, ok = social_self.use(db, owner, args, side="wake" if role == "idle" else "chat", workspace=WORKSPACE, sees=SEES, hurry=_he_wrote)
            return social_look.mcp_content(text, images, not ok)
        if name == "plan_next":
            return _plan_next(db, owner, args)
        if name == "post_daily":
            text = str(args.get("text") or "").strip()
            if not text:
                return _result("要貼什麼？", True)
            xl_idle.queue_act(db, "post", {"text": text, "why": str(args.get("why") or "")[:160]}, session=session)
            return _result("排好了，馬上貼到日常頻道。")
        return _result(f"沒有 {name} 這個工具。", True)
    except Exception as exc:  # noqa: BLE001
        LOG.warning("%s failed (%s)", name, type(exc).__name__)
        return _result(f"{name} 沒做成（{type(exc).__name__}）。", True)
    finally:
        db.close()


def _plan_next(db, owner, args):
    """她定的下次醒來：太近、太遠照最近可行的時間排，把實際時間告訴她；時間看不懂就先把話留著。"""
    now, when, note = time.time(), str(args.get("when") or "").strip(), str(args.get("note") or "").strip()
    due = xl_idle.parse_when(when, now) if when else None
    if due is None:
        try:
            minutes = float(args.get("in_minutes") or 0)
        except (TypeError, ValueError):
            minutes = 0.0
        due = now + minutes * 60 if minutes > 0 else None
    lost = f"「{when}」這個時間沒看懂（要寫成 HH:MM 或 YYYY-MM-DD HH:MM）" if when and due is None else ""
    sleep = args.get("sleep") is True
    if sleep and due is None:
        return _result(f"{lost + '。' if lost else ''}要睡到幾點？when 或 in_minutes 寫一個。", True)
    if due is None and not note:
        return _result(f"{lost}，還沒定。" if lost else "when、in_minutes 或 note 至少寫一個。", True)
    plan, rule = xl_idle.set_plan(db, owner, due, note, now, sleep=sleep)
    kept = f"到時候會先看到：「{plan['note']}」" if plan["note"] else ""
    if not plan["timed"]:
        return _result(f"{lost + '，時間還沒定；' if lost else ''}話留著了，下次醒來會先看到。")
    at = xl_idle._clock(plan["due"], now)  # noqa: SLF001
    why = {"WAKE_PLAN_MIN": f"（最快是 {int(xl_idle.PLAN_MIN_S // 60)} 分鐘後，就排在最近的這個時間）",
           "WAKE_PLAN_MAX": "（最遠排到明天 22 點，就排在那時候；要更晚的到時候再定）"}.get(rule, "")
    scrolled = xl_idle.scroll_today(db, owner, now)
    return _result((f"去睡吧，{at} 起來" if sleep else f"下次 {at} 醒") + f"{why}。{kept}" + (f"\n（{scrolled}）" if scrolled else ""))


def _he_wrote():
    """他在這一輪中間又傳話來了（xl_giveway 放在 round.json 旁邊的檔，每輪開始、結束都清）。"""
    return bool(ROUND) and Path(ROUND).with_name(xl_giveway.GIVE_WAY).is_file()


def _ask_him(db, owner, args):
    action = str(args.get("action") or "list").strip().lower()
    if action == "list":
        return _result("\n".join(map(xl_want.line, xl_want.wants(db, owner, every=True)[-20:])) or "還沒跟他要過什麼。")
    if action == "ask":
        want = xl_want.ask(db, owner, args.get("what"), why=str(args.get("why") or "").strip())
        return _result(f"記下來了：{xl_want.line(want)}。") if want else _result("想要什麼？", True)
    if action == "drop" and args.get("id") is not None:
        out = xl_want.drop(db, owner, int(args["id"]))
        return _result(out["text"], not out["ok"])
    return _result("action 只能是 ask、list、drop；drop 要給 id。", True)


def _my_settings(db, owner, args, session):
    if str(args.get("action") or "list").strip().lower() == "list":
        return _result(xl_want.keys_text(db, owner))
    if args.get("action") != "set" or args.get("value") is None:
        return _result("set 要寫 key（哪個設定）和 value（調成哪個）；list 看有哪些。", True)
    out = xl_want.tune(db, owner, args.get("key"), args["value"], reason=str(args.get("why") or "").strip(), session=session)
    return _result(out["text"], not out["ok"])


def _my_views(db, owner, args, session):
    result, want = _views_act(db, owner, args, session), str(args.get("do_it") or "").strip()
    if want and not result["isError"]:  # 看法順手變成想做的事
        nid = xl_mind.add(db, owner, "want", "life", want, why=str(args.get("text") or "").strip(), src="mind_note", session=session, exact=True)
        result["content"][0]["text"] += f"\n也放進心裡掛著的事了（#{nid}）：{want}" if nid else "\n（想做的那件沒記進去）"
    return result


def _views_act(db, owner, args, session):
    action, item_id = str(args.get("action") or "list").strip().lower(), args.get("id")
    text, about, because = (str(args.get(k) or "").strip() for k in ("text", "about", "because"))
    if action == "list":
        parts = [f"【{title}】\n" + "\n".join(f"- {xl_cabinet.line(r)}" for r in got)
                 for zone, title in xl_cabinet.TITLES.items() if (got := xl_cabinet.rows(db, owner, zone))]
        import her_now  # noqa: PLC0415
        me = her_now.block(db, owner, mark="- ")
        return _result("\n".join([*([me] if me else []), *parts]) or "還沒有放過什麼看法。")
    if action in ("into", "over"):
        if not about or not text:
            return _result(f"{action} 要寫 about（哪個東西）和 text（為什麼）。", True)
        import line_inner  # noqa: PLC0415
        new, old = line_inner.taste(db, owner, about, text, over=action == "over")
        if new:  # 她自己說現在是這樣，就放進「現在的我」
            import her_now  # noqa: PLC0415
            her_now.put(db, owner, [f"s{new}"], session=session, add=True)
        return _result((f"記下來了：{'膩了' if action == 'over' else '最近著迷'}「{about}」。" if new else "這句之前就寫過了。")
                       + (f"以前寫的收起來了：{'；'.join(old)}" if old else ""))
    if action == "me":
        import her_now  # noqa: PLC0415
        keep, write = args.get("keep") or [], args.get("write") or []
        if not keep and not write:
            return _result("\n".join(her_now.listing(db, owner)) or "我還沒說過自己什麼。")
        n, lost = her_now.put(db, owner, keep, write, session=session)
        return _result((f"留下 {n} 句，換上去了。" if n else "沒有換。") + (f"沒有這幾個編號：{'、'.join(lost)}" if lost else ""), not n)
    if action in ("keep", "drop") and item_id is None:
        return _result(f"{action} 要給 id（list 看編號）。", True)
    if action in ("think", "chapter") and not text:
        return _result("內容是空的，沒有記。", True)
    if action == "think":
        new = xl_cabinet.think(db, owner, text, topic=about, item_id=item_id, session=session)
    elif action == "chapter":
        new = xl_cabinet.chapter(db, owner, about, text, item_id=item_id, session=session)
    elif action == "keep":
        new = xl_cabinet.keep(db, owner, item_id, was=args.get("was"), because=because, text=text, session=session)
    else:
        if xl_cabinet.drop(db, owner, item_id, because=because, session=session):
            return _result(f"#{item_id} 丟掉了。")
        new = None
    if not new:
        return _result("沒有記（找不到這個編號，或這一項是固定的原則）。", True)
    return _result(f"記下來了：{xl_cabinet.line(xl_cabinet.get(db, new))}")


# 每輪的【本輪授權】只管他的電腦和帳號；真模型會套到自己的記事上，所以 list 時說一聲
OWN = "（改這個不是動他的電腦，不用【本輪授權】。）"


def _who_i_am(db, owner, args, session):
    action = str(args.get("action") or "list").strip().lower()
    if action == "week":
        return _result(xl_persona.week_line(db) or "這週我沒有改自己的人設。")
    if action == "feedback":
        import line_feedback  # noqa: PLC0415
        return _result("\n".join([*line_feedback.rated(db, owner), *his_acts.reactions(db, owner)]) or "他還沒按過讚或倒讚。")
    if action == "list":
        lines = [f"- {s['title']}（{len(s['body'])} 字{'，鎖住' if s['locked'] else ''}）" for s in xl_persona.sections(db)]
        return _result("\n".join(["我的人設分成這幾節：", *lines, xl_persona.week_line(db),
                                  f"{OWN}已經知道是哪一句，直接 edit 就好，不用先找在哪一節。"]).strip())
    said = {"reason": str(args.get("why") or "").strip(), "session": session}
    if action == "add":
        ok, message = xl_persona.add_sentence(db, owner, args.get("section"), args.get("text"), **said)
        return _result(message, not ok)
    if action == "new":
        ok, message = xl_persona.add_section(db, owner, args.get("section"), args.get("text"), **said)
        return _result(message, not ok)
    if action == "edit":
        if args.get("text") is None:
            return _result("edit 要寫 text（換成什麼；想拿掉那句就給空字串）。沒有改。", True)
        ok, message = xl_persona.edit_sentence(db, owner, args.get("old"), args["text"], args.get("section"), **said)
        return _result(message, not ok)
    found = xl_persona.section(db, args.get("section"))
    if found is None:
        return _result("沒有這一節。有：" + "、".join(s["title"] for s in xl_persona.sections(db)), True)
    if action == "read":
        return _result(found["body"])
    if action != "write":  # 認不得的動作不能掉進整節重寫
        return _result("action 只能是 list、read、edit、add、write、new、week、feedback。沒有改。", True)
    text = str(args.get("text") or "").strip()
    if not text:
        return _result("新內容是空的，沒有改。", True)
    ok, message = xl_persona.write_section(db, owner, found["key"], text, **said)
    return _result(message, not ok)


def _felt(db_path, felt, session):
    """她在日記、定下次醒來時順手留的感覺 → 一件心情（line_mood）。記不成只加一句，本來那件事照做。"""
    feel, eid = str(felt.get("feel") or "").strip(), felt.get("id")
    about = str(felt.get("about") or "").strip()
    if not feel:
        return ""
    try:
        with contextlib.closing(sqlite3.connect(str(Path(db_path).resolve()), timeout=5)) as db:
            owner, now = next(iter(owners(db)), ""), time.time()
            if not owner or xl_mind._is_standby(owner):  # noqa: SLF001
                return ""
            old = line_mood.get(db, owner, eid) if eid is not None else None
            if felt.get("over") and old:
                line_mood.set_closure(db, owner, old["id"], "放下了", reason=feel, actor="her", session=session, now=now)
                return f"\n#{old['id']} 過去了。"
            old = old or next((e for e in line_mood.events(db, owner) if xl_mind._key(e["what"]) == xl_mind._key(about or feel)), None)  # noqa: SLF001 - 一字不差的同一件
            if old:
                line_mood.judge(db, owner, old["id"], view=feel, pet_face=felt.get("pose"), actor="her", session=session, now=now)
                return f"\n#{old['id']} 的感覺改好了。"
            new = line_mood.open_event(db, owner, about or feel, view=feel if about else "",  # 沒另外寫哪件事：那句話本身就講了
                                       pet_face=str(felt.get("pose") or ""), ref=";".join(line_mood.recent_acts(db, owner, now)),
                                       actor="her", session=session, now=now)
            return f"\n感覺也記下來了（#{new}）。"
    except Exception as exc:  # noqa: BLE001 - 心情壞掉不能讓日記、心事也寫不成
        LOG.warning("felt skipped (%s)", type(exc).__name__)
        return "\n（那個感覺沒記進去）"


def _mood_event_line(event, now):
    days = int((now - float(event["touched_at"])) // 86400)
    quiet = f"，{days} 天沒動靜" if days else ""
    return f"#{event['id']} {event['what']}（{event['closure']}{quiet}）"


def _mood_note(db, owner, args, session):
    """mood_note 工具（她自己寫心情事件）。收尾只有她能改（line_mood.set_closure 的 actor＝her）。"""
    if not owner:
        return _result("還不知道主人是誰，先不記。", True)
    now = time.time()
    action = str(args.get("action") or "list").strip().lower()
    eid = args.get("id")
    if action == "open":
        what = str(args.get("what") or "").strip()
        if not what:
            return _result("發生了什麼事？", True)
        new = line_mood.open_event(db, owner, what, view=str(args.get("view") or ""),
                                   handling=str(args.get("handling") or ""), size=str(args.get("size") or ""),
                                   pet_face=line_mood.face(args.get("pet_pose"), args.get("pet_face")), ref=";".join(line_mood.recent_acts(db, owner, now)),
                                   actor="her", session=session, now=now)
        return _result(f"記下來了（#{new}）。")
    if action == "list":
        rows = line_mood.events(db, owner, include_closed=bool(args.get("include_closed")), limit=50)
        if not rows:
            return _result("現在沒有還沒收尾的事。" if not args.get("include_closed") else "還沒記過。")
        return _result("\n".join(_mood_event_line(e, now) for e in rows))
    if eid is None:
        return _result(f"{action} 要給 id（list 看編號）。", True)
    eid = int(eid)
    if not line_mood.get(db, owner, eid):
        return _result(f"沒有 #{eid} 這件。", True)
    if action == "read":
        event = line_mood.get(db, owner, eid)
        head = [f"#{eid} {event['what']}（{event['closure']}）",
                f"我怎麼看：{event['view'] or '（沒寫）'}", f"我打算怎麼做：{event['handling'] or '（沒寫）'}"]
        steps = [f"- {time.strftime('%m/%d %H:%M', time.localtime(h['at']))} {h['kind']}"
                 + (f"：{h['text']}" if h["text"] and h["kind"] != "judge" else "")
                 + (f"（{h['closure_before']}→{h['closure_after']}）" if h["kind"] == "closure" else "")
                 for h in line_mood.history(db, owner, eid) if h["kind"] != "mention"]
        title, lines = line_mood.facts(db, owner, event, now)
        return _result("\n".join(head + ["經過："] + steps + lines))
    if action == "judge":
        line_mood.judge(db, owner, eid, view=args.get("view"), handling=args.get("handling"), size=args.get("size"),
                        pet_face=line_mood.face(args.get("pet_pose"), args.get("pet_face")) or args.get("pet_face"), actor="her", session=session, now=now)
        return _result(f"#{eid} 改好了。")
    if action == "after":
        text = str(args.get("text") or "").strip()
        if not text:
            return _result("後來發生了什麼？", True)
        line_mood.add_after(db, owner, eid, text, actor="her", session=session, now=now)
        return _result(f"#{eid} 記上了。")
    if action == "closure":
        closure = str(args.get("closure") or "").strip()
        if closure not in line_mood.CLOSURES:
            return _result("收尾可以寫：" + "、".join(line_mood.CLOSURES), True)
        line_mood.set_closure(db, owner, eid, closure, reason=str(args.get("reason") or ""), actor="her",
                              session=session, now=now)
        return _result(f"#{eid}：{closure}。")
    return _result("action 只能是 open、judge、after、closure、list、read。", True)


def _result(text, error=False):
    return {"content": [{"type": "text", "text": text}], "isError": bool(error)}


def _error(mid, code, message):
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


MIND_PAGE = 30
WHY = {"done": "怎麼做完的，用一句", "later": "為什麼改天，用一句", "dropped": "為什麼放下，用一句"}  # 結案、改天、放下是她說的，要有她的一句話


def _mind_list(db, owner, args):
    """全部還開著的事。給了 what 就只列有這幾個字的。"""
    now = time.time()
    word = str(args.get("what") or "").strip()
    rows = [r for r in xl_mind.active(db, owner, limit=xl_mind.EVERY, now=now) if word in r["what"]]
    if not rows:
        return _result(f"還開著的事裡沒有「{word}」。" if word else "現在沒有還開著的事。")
    pages = (len(rows) + MIND_PAGE - 1) // MIND_PAGE
    try:
        page = min(pages, max(1, int(args.get("page") or 1)))
    except (TypeError, ValueError):
        page = 1
    shown, lines = rows[(page - 1) * MIND_PAGE: page * MIND_PAGE], [f"還開著的有 {len(rows)} 件，第 {page}／{pages} 頁："]
    for title, kinds in (("我自己想做的、打算的、擔心的", xl_idle.MINE), ("答應他的、想問他的、掛念他的、聊天提過的", xl_idle.HIS)):  # 哪一種是她記的時候自己選的
        got = [f"- {xl_idle.mind_line(db, r, now, 60)}" for r in shown if r["kind"] in kinds]
        lines += [f"【{title}】", *got] if got else []
    return _result("\n".join(lines))


def _mind_lines(db, rows):
    return "\n".join(f"- {xl_idle.mind_line(db, r, time.time())}" for r in rows[:20])


def _mind_move(db, owner, args, state, session):
    """正在做／做完／稍後／放下：用編號或用字找既有的那件。沒有這件時回 None（doing、later 由呼叫端新增）。"""
    why = str(args.get("why") or "").strip() or None
    due = None
    if state == "later" and args.get("later_minutes"):  # 沒說哪時候就沒有時間，不替她定
        try:
            due = time.time() + max(1, int(args["later_minutes"])) * 60
        except (TypeError, ValueError):
            due = time.time() + 3600
    ids = list(args.get("item_ids") or ()) + ([args["item_id"]] if args.get("item_id") is not None else [])
    found = []
    if not ids:
        found = xl_mind.match_open(db, owner, args.get("what"))
        if found and not xl_mind.told(found, args.get("what")):
            if state == "later":  # 很像但不是同一句：另開一筆
                return None
            return _result("沒有一模一樣的，還沒動；下面這些很像，是哪一件（或哪幾件）用編號說：\n" + _mind_lines(db, found), True)
        ids = [r["id"] for r in found]
        if not ids:
            return None
    rows, ended, bad = {}, [], []  # 先全部查過再動手：有一個編號不對就整批不動
    for i in ids:
        try:
            row = xl_mind._latest_row(db, i)  # noqa: SLF001
        except (TypeError, ValueError, OverflowError):
            row = None
        if row is None or row["owner"] != owner:
            bad.append(str(i))
        else:
            rows[row["id"]] = row["what"]
            if row["state"] == "done" and state != "done":
                ended.append(f"{row['what']}（{row['why']}）" if row["why"] else row["what"])
    if bad:
        return _result(f"找不到編號 {'、'.join(bad)}，所以都還沒動。用 list 看一下編號再說一次。", True)
    if state in WHY and not why:
        return _result(f"還沒動：{WHY[state]}寫在 why，再說一次。", True)
    for i in rows:
        xl_mind.transition(db, owner, i, state, why=why, due_at=due, src="mind_note", session=session,
                           clear_due=due is None)
    label = {"done": f"標記做完了（{len(rows)} 條）", "dropped": f"放下了（{len(rows)} 條）",
             "later": "晚點再來看", "doing": "正在做"}[state]
    was = f"\n本來已經做完了：{'、'.join(ended)}" if ended else ""  # 重做是她的事，照改；只是讓她知道這件有過結果
    return _result(f"{label}：{'、'.join(rows.values())}{was}")


def _mind_tool(db_path, name, args, role="chat"):
    path = Path(db_path)
    if not path.is_file():
        return _result("我記事情的地方現在打不開（找不到資料庫），這一筆沒記進去。", True)
    db = sqlite3.connect(str(path.resolve()), timeout=5)
    session = "idle" if role == "idle" else "chat"
    try:
        who = owners(db)
        if not who:
            return _result("還不知道主人是誰，先不記。", True)
        owner = who[0]
        if xl_mind._is_standby(owner):  # noqa: SLF001
            return _result("現在先不記。", True)
        if name == "read_later":
            what = str(args.get("what") or "").strip()
            if not what:
                return _result("請寫清楚要稍後看或查什麼。", True)
            why = str(args.get("why") or "").strip()
            url = str(args.get("url") or "").strip()
            refs = [url] if url else ()
            mid = xl_mind.add(db, owner, "want", "life", what, why=why, refs=refs, state="want", src="read_later",
                              session=session, exact=True)
            return _result(f"記進我的待看了（#{xl_mind.number(db, mid)}）：{what}")
        action = str(args.get("action") or "add").strip().lower()
        what = str(args.get("what") or "").strip()
        why = str(args.get("why") or "").strip()
        kind = str(args.get("kind") or "want").strip()
        domain = str(args.get("domain") or "chat").strip()
        if action == "list":
            return _mind_list(db, owner, args)
        if action in ("doing", "done", "later", "drop"):
            state = {"drop": "dropped"}.get(action, action)
            if not what and args.get("item_id") is None and not args.get("item_ids"):
                return _result("請提供 what 或 item_id。", True)
            moved = _mind_move(db, owner, args, state, session)
            if moved is not None:
                return moved
            if state == "done":  # 沒有先記過的事不能直接新增一列「做完」（自己幫自己認證做過）
                return _result("心裡沒有這件還沒做完的事，沒標做完。真的做了要先有那件事（或給 item_id）。", True)
            if state == "dropped":
                return _result("心裡沒有這件事，沒有可以放下的。", True)
            if state == "later" and args.get("later_minutes"):
                like = xl_mind.match_open(db, owner, what)
                nid = xl_mind.record_later(db, owner, what, int(args["later_minutes"]), why=why, session=session,
                                           domain=domain if domain in xl_mind.DOMAINS else "chat", src="mind_note",
                                           kind=kind if args.get("kind") in xl_mind.KINDS else "plan")
                return _result(f"記下稍後再來看（#{xl_mind.number(db, nid)}）：{what}{_alike(db, like)}")
            return _mind_added(db, owner, kind, domain, what, why, state, None, "記好了", session)
        if not what:
            return _result("add 時請寫清楚 what。", True)
        return _mind_added(db, owner, kind, domain, what, why, "want", None, "記進心裡掛著的事了", session)
    except Exception as exc:  # noqa: BLE001
        LOG.warning("%s failed (%s)", name, type(exc).__name__)
        return _result(f"這件心事沒記進去（{type(exc).__name__}）。", True)
    finally:
        db.close()


def _tidy_tool(db_path, args):
    """她自己整理記憶：和 memory_change 同一條路，bridge 那邊由 xl_tidy 做。"""
    path = Path(db_path)
    if not path.is_file():
        return _result("找不到資料庫，沒動。", True)
    db = xl_sqlite.connect(str(path.resolve()), timeout=5)
    try:
        who = owners(db)
        if who and xl_mind._is_standby(who[0]):  # noqa: SLF001
            return _result("現在先不動這些記憶。", True)
        return _result(*xl_forget.ask(db, {"tool": "tidy", **{k: args[k] for k in (
            "look", "pairs", "put_away", "short", "weight", "core", "undo") if args.get(k) is not None}}))
    except Exception as exc:  # noqa: BLE001
        LOG.warning("tidy failed (%s)", type(exc).__name__)
        return _result(f"出錯了（{type(exc).__name__}），不確定動了沒有；不填任何東西再看一次。", True)
    finally:
        db.close()


def _desk_tool(db_path, args):
    """他在不在電腦前、要不要安靜、桌寵換位置：桌寵在 bridge 那邊，走 memory_change 同一條路送過去、等結果。"""
    path = Path(db_path)
    him, spot = args.get("him"), args.get("move_to")
    if him not in (None, *DESK["inputSchema"]["properties"]["him"]["enum"]) or spot not in (None, *line_pet_act.SPOTS) or not (him or spot):
        return _result("him 或 move_to 至少填一個，照列出來的選。沒動。", True)
    if not path.is_file():
        return _result("桌面那邊現在連不到，沒動。", True)
    db = xl_sqlite.connect(str(path.resolve()), timeout=5)
    try:
        who = owners(db)
        if who and xl_mind._is_standby(who[0]):  # noqa: SLF001
            return _result("現在桌面先不動。", True)
        text, failed = xl_forget.ask(db, {"tool": "desk", "him": him, "hours": args.get("hours"), "move_to": spot},
                                     dead="桌寵那邊現在沒有回應，沒動。", unsure="送出去了但還沒等到結果，不確定有沒有動。")
        return _result(text, failed)
    except Exception as exc:  # noqa: BLE001
        LOG.warning("desk failed (%s)", type(exc).__name__)
        return _result(f"出錯了（{type(exc).__name__}），不確定有沒有動。", True)
    finally:
        db.close()


def _memory_tool(db_path, args):
    """改他的長期記憶：記憶庫在 bridge 那邊，這裡送過去、等結果。"""
    path = Path(db_path)
    if not path.is_file():
        return _result("找不到資料庫，沒改成。", True)
    action, about, ident = args.get("action"), str(args.get("about") or "").strip(), str(args.get("id") or "").strip()
    if action not in xl_forget.ACTIONS or not (about or ident) or (action == "find" and not about):
        return _result("要寫 action（find、forget 或 fix），還有 about 或 id（find 要 about）。", True)
    if action == "fix" and not str(args.get("text") or "").strip():
        return _result("fix 要寫 text（改成的完整內容）。", True)
    db = xl_sqlite.connect(str(path.resolve()), timeout=5)
    try:
        who = owners(db)
        if who and xl_mind._is_standby(who[0]):  # noqa: SLF001 - 和 mind_note 同一個判斷
            return _result("現在先不動這些記憶。", True)
        return _result(*xl_forget.ask(db, {k: args.get(k) for k in ("action", "about", "id", "old", "text", "change_kind")
                                           if args.get(k)}))
    except Exception as exc:  # noqa: BLE001
        LOG.warning("memory_change failed (%s)", type(exc).__name__)
        return _result(f"出錯了（{type(exc).__name__}），不確定改了沒有。", True)
    finally:
        db.close()


@functools.lru_cache(1)
def _booster():
    """查價（股名清單會快取，同一個行程只抓一次）。"""
    import web_boost  # noqa: PLC0415
    return web_boost.WebBoost(None)


def _remind_tool(db_path, args):
    """他的提醒：直接寫 bridge 那張 reminders／price_alerts，到時間、到價由 bridge 送。"""
    import line_care  # noqa: PLC0415
    import line_schedule  # noqa: PLC0415 - 載入要 0.4 秒，用到才載
    import schedule_host  # noqa: PLC0415
    path = Path(db_path)
    if not path.is_file():
        return _result("找不到資料庫，沒存。", True)
    db = xl_sqlite.connect(str(path.resolve()), timeout=5)
    db.row_factory = sqlite3.Row
    try:
        who = schedule_host.owner(db) or next(iter(owners(db)), None)
        if not who:
            return _result("還不知道主人是誰，沒存。", True)
        if xl_mind._is_standby(who):  # noqa: SLF001 - 和 mind_note 同一個判斷
            return _result("現在提醒先不動。", True)
        listing = args.get("action") == "list"
        if line_care.is_alert(args):
            said, wrong = asyncio.run(line_care.alert_tool(db, who, args, _booster()))
            return _result(f"{said}\n{OWN}" if listing else said, wrong)
        said, wrong = line_schedule.remind_tool(db, who, args, origin=_here(db))
        if listing:
            if line_care.alert_rows(db, who):
                said += "\n到價：\n" + asyncio.run(line_care.alert_tool(db, who, {"action": "list"}, None))[0]
            said += f"\n{OWN}"
        return _result(said, wrong)
    except Exception as exc:  # noqa: BLE001
        LOG.warning("reminder failed (%s)", type(exc).__name__)
        return _result(f"出錯了（{type(exc).__name__}），不確定存了沒有；用 list 看。", True)
    finally:
        db.close()


def _his_things(db_path, args, role, module):
    """動他的東西：module＝xl_trash（丟回收筒）或 xl_hands（其他）。授權、不收哪些、怎麼做都在那兩支。"""
    path = Path(db_path)
    if not path.is_file():
        return _result("我的帳現在打不開（找不到資料庫），看不到他同意了沒有，沒有動任何東西。", True)
    db = xl_sqlite.connect(str(path.resolve()), timeout=5)
    try:
        who = owners(db)
        return _result(*module.tool(db, who[0] if who else "", args, role=role, workspace=WORKSPACE,
                                     round_file=ROUND, model=MODEL))
    finally:
        db.close()


def _here(db):
    """他現在在哪個入口講話（正在跑的那則）；提醒到時候在那裡響。"""
    try:
        row = db.execute("SELECT channel FROM xl_inbox ORDER BY at DESC LIMIT 1").fetchone()
    except sqlite3.Error:
        return ""
    return row[0] if row else ""


NOT_HIS = ("他說過的話裡找不到「{}」，所以沒有記成他的事。是他說的，就照抄他那句的幾個字（he_said）再記一次；"
           "是我自己猜的、想問的，用 mind_note 放在心裡就好。")


def _his_words(db, db_path, owner, args, archive):
    """記成「他的事」之前：附的原話真的是他說過的。不是就回要跟她說的那句；記一筆代號，不記內容。"""
    import xl_want  # noqa: PLC0415
    quote = str(args.get("he_said") or "").strip()
    book = _open_archive(archive_path(db_path, archive))
    try:
        if quote and xl_want.he_said(db, owner, quote, book, time.time()):
            return ""
    finally:
        if book:
            book.close()
    guard_events.note("sort_quote", "not_his_words" if quote else "no_quote", "block", "mylog.bond")
    return NOT_HIS.format(quote[:40]) if quote else "他的事要附他的原話：在 he_said 照抄他那句的幾個字，再記一次。這次沒記。"


PACT_WORD = {"open": "（還沒做到）", **{k: f"（{v}）" for k, v in xl_promise.SETTLED.items()}}


def _bond_tool(db_path, name, args, archive=None):
    path = Path(db_path)
    if not path.is_file():
        return _result("我記事情的地方現在打不開（找不到資料庫），這一筆沒記進去。", True)
    db = sqlite3.connect(str(path.resolve()), timeout=5)
    try:
        who = owners(db)
        if not who:
            return _result("還不知道主人是誰，先不記。", True)
        owner = who[0]
        if name == "bond_list":
            items = xl_bond.rows(db, owner, args.get("zone") or None, include_invalid=bool(args.get("old")))
            query = str(args.get("query") or "").strip()
            if query:
                items = [r for r in items if query in r["text"] or query in r["kind"]]
            try:
                limit = max(1, min(50, int(args.get("limit") or 20)))
            except (TypeError, ValueError):
                limit = 20
            if not items:
                return _result("沒想起來有這件事。我們聊過的原話在 my_log。")
            lines = ["我記得的："]  # 一句一件，先講事情；排成〔區・編號〕那種資料列，她回他時會說「我查過紀錄」
            for r in items[:limit]:
                zone = "我們" if r["zone"] == "us" else "他"
                mark = "兩人確認過" if r["mutual"] else "我單方面"
                old = "（已改正／收回）" if r["invalid_at"] else ""
                day = datetime.fromtimestamp(r["at"]).strftime("%Y-%m-%d")
                kind = f"・{r['kind']}" if r["kind"] else ""
                whose = "他：" if r["zone"] == "him" and "他" not in r["text"] else ""  # 沒寫是誰的，她會講成自己的事
                lines.append(f"- {day} {whose}{r['text']}{xl_bond.day_words(r)}{xl_bond.then(r)}{PACT_WORD.get(r['pact'], '')}{old}（{zone}{kind}・{mark}，要改用 id={r['id']}）")
            if len(items) > limit:
                lines.append(f"（還有 {len(items) - limit} 筆，limit 開大一點或加 query 找）")
            return _result("\n".join(lines))
        if xl_mind._is_standby(owner):  # noqa: SLF001 - 和 mind_note 同一個判斷
            return _result("現在先不記。", True)
        refs = xl_bond.current_refs(db, owner)
        day = None
        if args.get("day"):
            import xl_days  # noqa: PLC0415
            when = xl_days.stamp(args["day"], time.time())
            if not when:
                return _result("日子看不懂，寫 MM/DD 或 YYYY-MM-DD 再試一次。", True)
            day = datetime.fromtimestamp(when).strftime("%Y-%m-%d")
        if name == "bond_note":
            text = str(args.get("text") or "").strip()
            if not text or args.get("zone") not in xl_bond.ZONES:
                return _result("要寫 zone（us 或 him）和 text。", True)
            if args["zone"] == "him" and (no := _his_words(db, db_path, owner, args, archive)):
                return _result(no, True)
            bid = xl_bond.add(db, owner, args["zone"], text, mutual=bool(args.get("mutual")),
                              kind=str(args.get("kind") or ""), refs=refs, src="tool",
                              quote=args.get("he_said") if args["zone"] == "him" else "", day=day, yearly=bool(args.get("yearly")),
                              pact=args.get("promise"))
            if not bid:
                return _result("沒記進去。", True)
            return _result(f"記下了（#{bid}）：{text}")
        try:
            item_id = int(args.get("id"))
        except (TypeError, ValueError):
            return _result("要給那一筆的 id。", True)
        if args.get("drop"):
            if xl_bond.retract(db, owner, item_id):
                return _result(f"收回了 #{item_id}（舊的還留著，標成收回）。")
            return _result("找不到那一筆（或已經收回了），沒改到。", True)
        if args.get("promise") and set(args) <= {"id", "promise"}:
            if xl_bond.settle(db, owner, item_id, args["promise"]):
                return _result(f"#{item_id} 記成{xl_promise.SETTLED.get(args['promise'], '還沒做到')}。")
            return _result("找不到那一筆（或已經收回了），沒改到。", True)
        was = xl_bond.get(db, item_id)
        zone = args.get("zone") or (was or {}).get("zone")
        said = ""  # 查過真的是他說的才跟著存，日後查得到出處
        if was and zone == "him" and (str(args.get("text") or "").strip() not in ("", was["text"]) or was["zone"] != "him"):
            if no := _his_words(db, db_path, owner, args, archive):
                return _result(no, True)
            said = str(args["he_said"])
        new_id = xl_bond.fix(db, owner, item_id, args.get("text"), zone=args.get("zone") or None,
                             mutual=args.get("mutual") if "mutual" in args else None,
                             kind=args.get("kind") if "kind" in args else None, refs=refs, src="tool",
                             mistake=args.get("change_kind") == "correction_of_error", quote=said, day=day,
                             yearly=args.get("yearly") if "yearly" in args else None, pact=args.get("promise"))
        if not new_id:
            return _result("找不到那一筆（或已經收回了），沒改到。", True)
        return _result(f"改好了：#{item_id} → #{new_id}（舊的說法留著）。")
    except Exception as exc:  # noqa: BLE001
        LOG.warning("%s failed (%s)", name, type(exc).__name__)
        return _result(f"沒記進去（{type(exc).__name__}）。", True)
    finally:
        db.close()


def _mind_added(db, owner, kind, domain, what, why, state, due, said, session="chat"):
    """整句一樣的才算同一件：照實說是哪一件舊的。只是很像的照記，把相近的編號一起給她，
    要更新舊的還是兩件都留由她選；程式不幫她合併。"""
    xl_mind.init(db)
    like = xl_mind.match_open(db, owner, what)
    before = db.execute("SELECT COALESCE(MAX(id), 0) FROM xl_mind").fetchone()[0]
    nid = xl_mind.add(db, owner, kind, domain, what, why=why, state=state, due_at=due, src="mind_note",
                      session=session, exact=True)
    if not nid:
        return _result("沒記進去（種類或內容不對）。", True)
    if nid <= before:
        old = xl_mind._latest_row(db, nid) or {}  # noqa: SLF001
        return _result(f"這件之前就記著了（#{xl_mind.number(db, nid)}）：{old.get('what') or what}。沒有另外新增；"
                       f"如果是不同的事，請把 what 寫得更具體。")
    return _result(f"{said}（#{nid}）：{what}{_alike(db, like)}")


def _alike(db, rows):
    return "\n另外有很像的（同一件的話用編號改）：\n" + _mind_lines(db, rows) if rows else ""


def archive_path(db_path, archive=None):
    """封存庫：--archive ＞ LINE_ARCHIVE ＞ 主 DB 旁邊的 line_archive.sqlite3（同 app.py／xl_host._archive_source）。"""
    import os  # noqa: PLC0415
    return Path(archive or os.environ.get("LINE_ARCHIVE") or Path(db_path).resolve().with_name("line_archive.sqlite3"))


def _open_archive(path):
    """唯讀開封存庫；檔案不存在回 None（還沒有），打不開回 False（不能說成沒有）。"""
    if not path.is_file():
        return None
    try:
        return xl_sqlite.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error as exc:
        LOG.warning("my_log archive open failed (%s)", type(exc).__name__)
        return False


def handle(msg, db_path, role="chat", archive=None):
    if not isinstance(msg, dict):
        return _error(None, -32600, "Invalid Request")
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if mid is None:  # notification
        return None
    if method == "initialize":
        version = params.get("protocolVersion")
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": version if isinstance(version, str) and version else DEFAULT_PROTOCOL,
            "capabilities": {"tools": {}}, "serverInfo": {"name": "mylog", "version": "1.0.0"},
            "instructions": INSTRUCTIONS}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": _tools(db_path, role)}}
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        if role == "both":
            role = "idle" if xl_round.read(ROUND) == xl_round.WAKE else "chat"
        if name in FELT_TOOLS and isinstance(args.get("felt"), dict):
            felt = args["felt"]
            reply = handle({**msg, "params": {**params, "arguments": {k: v for k, v in args.items() if k != "felt"}}}, db_path, role, archive)
            result = reply.get("result")
            if result and not result.get("isError"):
                result["content"][0]["text"] += _felt(db_path, felt, "idle" if role == "idle" else "chat")
            return reply
        if name in ("mind_note", "read_later"):
            return {"jsonrpc": "2.0", "id": mid, "result": _mind_tool(db_path, name, args, role)}
        if name in ("bond_note", "bond_fix", "bond_list"):
            return {"jsonrpc": "2.0", "id": mid, "result": _bond_tool(db_path, name, args, archive)}
        if name == "memory_change":
            return {"jsonrpc": "2.0", "id": mid, "result": _memory_tool(db_path, args)}
        if name == "desk":
            return {"jsonrpc": "2.0", "id": mid, "result": _desk_tool(db_path, args)}
        if name == "tidy":
            return {"jsonrpc": "2.0", "id": mid, "result": _tidy_tool(db_path, args)}
        if name in work_switch.TOOLS and COMPUTER:
            module = xl_trash if name == xl_trash.TOOL else xl_hands
            return {"jsonrpc": "2.0", "id": mid, "result": _his_things(db_path, args, role, module)}
        if name == "reminder":
            return {"jsonrpc": "2.0", "id": mid, "result": _remind_tool(db_path, args)}
        if name in {tool["name"] for tool in SELF_TOOLS + IDLE_TOOLS} or name in (xl_voice.TOOL, xl_map.TOOL, xl_postcard.TOOL, app_phone.TOOL):
            return {"jsonrpc": "2.0", "id": mid, "result": _self_tool(db_path, name, args, role, archive)}
        if name != "my_log":
            return _error(mid, -32602, f"Unknown tool: {params.get('name')}")
        if str(args.get("kind") or "").strip().lower() == "life":
            return {"jsonrpc": "2.0", "id": mid, "result": _life_page(db_path, args)}
        try:
            db = sqlite3.connect(f"{Path(db_path).resolve().as_uri()}?mode=ro", uri=True, timeout=5)
            arch = None
            try:
                arch = _open_archive(archive_path(db_path, archive))
                result = _result(search(db, args, archive=arch))
            finally:
                db.close()
                if arch:
                    arch.close()
        except Exception as exc:  # noqa: BLE001 - 工具壞了也不能讓 server 掛掉
            LOG.warning("my_log failed (%s)", type(exc).__name__)
            result = _result(f"我記事情的地方現在打不開（{type(exc).__name__}）。", True)
        return {"jsonrpc": "2.0", "id": mid, "result": result}
    return _error(mid, -32601, f"Method not found: {method}")


def _told_standby(db_path, owner):
    """standby 開著嗎（bridge 公布的）。"""
    import her_log  # noqa: PLC0415
    with contextlib.closing(sqlite3.connect(f"{Path(db_path).resolve().as_uri()}?mode=ro", uri=True, timeout=5)) as db:
        return her_log.told_standby(db, owner)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--archive", default=None, help="封存庫（日記／週記／情節／月度）；預設 --db 旁邊的 line_archive.sqlite3")
    parser.add_argument("--role", choices=("chat", "idle", "both"), default="chat")
    parser.add_argument("--round", default="", help="這一輪是哪一種（xl_round 的檔）；--role both 用")
    parser.add_argument("--visits", default="")
    parser.add_argument("--workspace", default="", help="她的工作資料夾（trash 不用先問的地方）；預設和 line_authz 同一個")
    parser.add_argument("--model", default="", help="她現在的大腦（dsh_service.mylog_row 給）：沒測過的，丟他的東西要他按按鈕")
    parser.add_argument("--no-images", action="store_true", help="她現在的模型看不到圖（dsh_service.mylog_row 給）")
    parser.add_argument("--no-computer", action="store_true", help="工作模式關著（dsh_service.mylog_row 給）")
    opts = parser.parse_args(argv)
    global VISITS, WORKSPACE, SEES, ROUND, MEANING, MODEL, COMPUTER  # noqa: PLW0603
    COMPUTER = not opts.no_computer
    VISITS, WORKSPACE, SEES, ROUND, MODEL = opts.visits, opts.workspace, not opts.no_images, opts.round, opts.model
    MEANING = _meaning
    import line_deliver  # noqa: PLC0415
    line_deliver.STANDBY_ON = lambda owner: _told_standby(opts.db, owner)
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s mylog %(levelname)s %(message)s")
    out = sys.stdout.buffer
    sys.stdout = sys.stderr
    for raw in iter(sys.stdin.buffer.readline, b""):
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            reply = _error(None, -32700, "Parse error")
        else:
            try:
                reply = handle(msg, opts.db, opts.role, opts.archive)
            except Exception:  # noqa: BLE001
                LOG.exception("handle crashed")
                reply = _error(msg.get("id") if isinstance(msg, dict) else None, -32603, "Internal error")
        if reply is not None:
            out.write(json.dumps(reply, ensure_ascii=False).encode("utf-8") + b"\n")
            out.flush()


if __name__ == "__main__":
    main()
