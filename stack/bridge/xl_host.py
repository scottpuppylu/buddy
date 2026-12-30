"""xl-host：一個大腦的對外收發骨架。

薄轉接層（Discord／LINE／桌寵的 JS 或 Python 外殼）只做兩件事：把收到的訊息丟進來（/receive），
再來拿要送的泡泡（/outbox?wait=20 長輪詢），送完回報（/outbox/ack）。誰能叫大腦、回給誰、送沒送到，
全部在這裡（Python）判斷；薄轉接層不做權限判斷。

抄誰：
- jidesann-source/dsh-wechat-bridge-enhanced（MIT）lib/host.js：
  /receive、「回給表」（每一輪記住回給誰，不看「最後一個講話的入口」）、/outbox?wait=N 長輪詢
  （上限 25 秒、wait=0 立刻回、有新東西就叫醒等的人）、/outbox/ack 只有明確 ok:true 才算送到、
  失敗就取消同一組後面的泡泡（不送半句）、/heartbeat 存薄轉接層的健康快照（陣列截 30 筆）、
  /test-inbound 測試輪不記用量、不進最近聊天。
- dsh-superagent-prototype（MIT）：requestId 一路帶到送出鍵（這裡是 ob:{request_id}:{seq}）。
- 送出帳沿用 line_outbox（ob_outbox 六態：pending→sending→sent／not_sent／unknown／blocked），不另開表；
  帳裡只有鍵和狀態，不存內容。內容只放記憶體，重開就沒了（重開後還沒送的一律 not_sent，不重送）。

自己寫的部分（找過 OpenClaw gateway、dsh-im、addozhang/dsh-discord、T0086/dsh-bridges，都沒有「每組泡泡
依序放行、上一則 ok 才放下一則」的現成實作）：同一組泡泡一次只放一則出去。

也管：
- Discord 接進來（bridge 裡的 xl_channel 是薄轉接層）。
- 送出前「只留正文」（xl_spoken：[SILENT]、工具殘留、念出內部東西的句子）；她自己分幾個泡泡就送幾個（BUBBLE_FUSE 只防一次爆量，超過的接成一則、字不會少）。
- 大腦失敗給他一句說明；/rotate（他打 /new）＋7 個換代條件（xl_rotate）。
- 重開時：收了還沒回的、回到一半沒送完的，每個聊天室補一句「剛剛電腦重開」（送出帳的 sending→unknown
  照舊不告訴他、交給下一輪【現場】）。
- 圖表：大腦回覆裡的 ```chart 區塊在本機畫成 PNG，附在最後一個泡泡上傳；只有他的會話能畫（受限會話拿掉）。
"""
from __future__ import annotations

import collections
import contextlib
import datetime
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

if __name__ == "__main__":  # 看門狗用 `python -I` 起：-I 不把本檔資料夾放進 sys.path，同資料夾的模組要自己加
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_info  # noqa: E402  # /health 的 commit
import her_name
import her_social
import line_audience  # noqa: E402
import line_outbox  # noqa: E402
import line_usage  # noqa: E402
import line_selfmem  # noqa: E402
import ob_brain  # noqa: E402  # 她現在用哪個模型
import pause_notes  # noqa: E402
import xl_front  # noqa: E402
import xl_guard  # noqa: E402
import xl_commands  # noqa: E402  # 取消、/dsh 前綴
import xl_days  # noqa: E402
import xl_notes  # noqa: E402
import xl_handoff  # noqa: E402
import xl_persona  # noqa: E402
import xl_rotate  # noqa: E402
import xl_shared  # noqa: E402
import xl_selfchange  # noqa: E402
import xl_spoken  # noqa: E402
import xl_sqlite  # noqa: E402
import xl_want  # noqa: E402  # 他這一輪的原話，給她的工具核對
import xl_trash  # noqa: E402
import xl_map  # noqa: E402
import xl_skills  # noqa: E402
import xl_tasks  # noqa: E402
import xl_times  # noqa: E402
import xl_voice  # noqa: E402
import xl_errors  # noqa: E402
import xl_rethink  # noqa: E402
import xl_recall_early  # noqa: E402
import xl_redact  # noqa: E402
import xl_work  # noqa: E402

LOG = logging.getLogger("line.xl_host")  # line.* 才會被 app.wire_loggers 接進 line-app.log
ROOT = Path(__file__).resolve().parents[2]
TOKEN_PATH = ROOT / "runtime" / "xl-host" / "host-token.txt"
DEFAULT_PORT = 15950  # 15000 以上（動態埠可能被系統保留）

CHANNELS = ("discord", "line", "pet", "app", "ig", "web")
CHANNEL_MAX_CHARS = {"discord": 2000, "line": 4500, "pet": 400, "test": 2000, "app": 2000, "ig": 900, "web": 2000}  # App 泡泡大小和 Discord 一樣；IG 私訊一則最多 1000 字
REQUEST_PREFIX = "xlh-"
MAIN_SESSION = "ob-xl-main"  # 他在各入口共用一個大腦會話；別人的話 DSH 會自己換成受限 profile＋分開的會話
TEST_SESSION = "ob-xl-test"  # 測試輪用另一個會話，不弄髒主會話
POLL_CAP = 25  # 長輪詢最多等幾秒（抄 host.js）
SEEN_CAP = 500  # 記得最近幾個 request_id（同一則訊息重送不會再叫大腦）
HEARTBEAT_LIST_CAP = 30
HEARTBEAT_TEXT_CAP = 300
HEARTBEAT_STALE = 90  # 秒；薄轉接層多久沒心跳算失聯
BODY_LIMIT = 1024 * 1024
AUTHZ_LIMIT = 4000  # 改動閘門的授權區塊／橋接附註（薄轉接層組好的）各最多這麼長
HINT_LIMIT = 3000  # 薄轉接層附的【現場】附註（從哪裡來、被打斷沒講完的話、回傳檔資料夾）最多這麼長
TEXT_LIMIT = 20000  # 和舊 bridge 的安全網一樣（app.py 超過 20000 才擋）；超過的部分會明講沒收進來，不默默截掉
BUSY_RETRIES = 3
EVIDENCE_TURNS = 32  # 最多記幾輪的送出前核對證據（只在記憶體）
EVIDENCE_SESSIONS = 8  # 核心／召回證據最多留幾個會話
EVIDENCE_RECALLS = 6  # 同一個會話留最近幾次召回段
ERRORS_CAP = 50
# /health 要看得到正在想的那一輪；想超過這麼久（DSH 一輪上限 600 秒的 3 倍）算卡住，看門狗才會處理
STUCK_AFTER = 1800
ALERT_KEEP = 3600  # flag() 記下的問題（清理失敗等）在 /health 的 alert 留多久
BUBBLE_FUSE = 20  # 她自己分幾個泡泡由她決定；這個數只擋程式或模型失控洗版，多的併進最後一個，一個字都不丟
# 和 app.RESTART_NOTE 同一句（舊路徑 LINE／Discord 也是這句）
RESTART_NOTE = "剛剛電腦重開，上一則沒回成😣 再傳一次給我就好～"
RESTART_PARTIAL = "剛剛電腦重開，上一則沒講完😣 想聽後面的再問我一次～"
QUEUE_FULL_LINE = "我手上排太多了，等一下再傳"  # xl_channel 收到 429 時回這一行
CARRIED = "carried"  # ack 的 result＝他又傳了，這則和後面的留到下一輪（不是送失敗）
ALIVE_EVERY = 60
PREPARE_EVERY = 5     # 幾秒看一次「聊完了沒、該不該先備好新的一段」
WATCH_EVERY = 1.0     # 她在想的時候幾秒看一次：中途說了什麼、他是不是又傳話了
MORE_CHARS = 300      # 先停下來的那件：提醒她是哪一件時，帶他那句的前幾字
NOTE_ROOM = 5000      # 上一輪超過硬上限這麼多，在原對話再問一句會撞到長輸入守門（9 萬），改在臨時會話寫
EMBED_CHECK_EVERY = 10  # 幾秒看一次找記憶的模型還在不在（當掉就重開）

SETTINGS = {
    "xlh_poll_wait": ("收發站：薄轉接層拿泡泡最多等幾秒", ("10", "20", "25"), "20"),
    "xlh_ack_timeout": ("收發站：送出後多久沒回報就算「不知道送沒送到」（秒）", ("30", "60", "120"), "60"),
    "xlh_queue_max": ("收發站：排隊等大腦的訊息最多幾則", ("10", "20", "50"), "20"),
    "dc_interim_after": ("Discord：等多久先送「處理中…」（秒）", ("8", "12", "20", "30"), "12"),
    # 聊到一半不換，安靜下來或她去睡才換；換的時候原話照抄過去
    "ob_rotate_input": ("對話多長之後，等安靜下來就整理成新的（token）", ("40000", "60000", "75000"), "60000"),
    "ob_rotate_hard": ("對話長到多少，下一句之前一定要整理（token）", ("70000", "80000", "85000"), "80000"),
    "ob_rotate_quiet": ("你幾分鐘沒說話，算聊完了", ("15", "30", "60"), "30"),
    "ob_rotate_rounds": ("整理成新對話時，最少把最近幾輪原話照抄過去", ("6", "12", "20"), "12"),
    # 換代交接便條（【延續】）；xl_rotate.KNOBS 是同一組預設。
    # 便條改成她自己寫（xl_handoff），句型撿句的 facts／fact_chars／promises／chars／ramble 五格已刪
    "ob_handoff_missed": ("換代：沒回到的長訊息帶開頭幾字", ("off", "100", "200"), "100"),
    # 便條的【上一段的工作紀錄】、GitHub 唯讀查法
    "ob_handoff_work": ("換代：便條最多帶幾筆工具紀錄", ("off", "8", "16", "24"), "16"),
    "ob_github_skill": ("她手邊有 GitHub／git 的唯讀查法", ("off", "on"), "on"),
    # 筆記變待辦、比兩份稿、收據變試算表（xl_skills）
    "ob_work_skills": ("她手邊有比稿、收據、待辦的做法", ("off", "on"), "on"),
    # 被長輸入守門擋下時當場換代、重送同一則（最多 1 次）
    "ob_long_resend": ("被長輸入擋下時換新會話重送", ("off", "no_tools", "always"), "no_tools"),
    # 大腦截圖前的隱私檢查（名單和桌寵「看螢幕」同一份）
    "xl_shot_snapshot": ("截圖：Snapshot 哪些要先過隱私檢查", ("all", "vision"), "all"),
    "xl_shot_idle_min": ("她用完滑鼠鍵盤和截圖，閒幾分鐘就把那個工具關掉", ("0", "5", "15", "30", "60"), "30"),
    # 新會話第一輪帶 L2 核心（我記得的他）＋關於我自己；總長照 xl_scene 的 ob_core_chars
    "ob_core_lead": ("新會話第一輪帶「我記得的他」和「關於我自己」", ("off", "on"), "on"),
    # 他和兩人的事整份放在開頭（xl_front），和「關於我自己」同一個開關
    "ob_front_chars": ("一段新對話開頭，你的事和你們倆的事最多帶幾字", ("0", "20000", "40000", "60000"), "0"),
    # 每輪照他這句撈相關記憶（他的、她自己的分開放）
    "ob_recall": ("每輪想起跟這句有關的記憶", ("off", "on"), "on"),
    # 聊天的她和醒來的她知道彼此剛剛的事
    "ob_shared_mind": ("聊天和醒來互相記得剛剛的事", ("off", "on"), "on"),
    "ob_wake_talk_chars": ("她自己醒來時，帶你們剛聊的原話幾字", ("400", "800", "1200", "1600"), "800"),
    "ob_chat_wake_chars": ("你來聊天時，帶她醒來想的事幾字", ("200", "400", "800"), "400"),
    # 預設接在同一段；開了就回到每次醒來開一段新的（那條路和提示都還在）
    "ob_wake_own": ("她自己醒來時用自己的一段對話", ("off", "on"), "off"),
    # 聊天、醒來、my_log、想起相關的都照同一本帳（her_log）
    "ob_self_log": ("她記得的自己的事照同一本帳看", ("off", "on"), "on"),
    # 照鏡子（xl_mirror）
    "ob_mirror": ("她醒來時回頭看自己說過、還沒有下文的事", ("off", "on"), "on"),
    "ob_mirror_days": ("沒定時間的事，放幾天還沒動才回頭看到", ("3", "7", "14", "30"), "7"),
    # 她自己整理記憶（xl_tidy）；關＝矛盾掃描、一模一樣的合併、重要度夜裡由程式代做
    "ob_tidy": ("她自己整理記憶", ("off", "on"), "on"),
    "ob_tidy_pairs": ("她整理記憶時，一次看幾對很像的", ("1", "3", "6", "10"), "6"),
    "ob_give_way_secs": ("你又傳話時，她手上那一步最多再等幾秒", ("5", "8", "15", "30"), "8"),
}
SWITCHES = ()  # on／off 的設定：設定頁畫成開關
HINTS = {
    "xlh_poll_wait": "薄轉接層（Discord 外殼）問「有沒有要送的」最多等幾秒；有東西就立刻回",
    "xlh_ack_timeout": "超過就記成「不知道送沒送到」，不會自動重送（避免送兩次）",
    "xlh_queue_max": "大腦一次只回一則；排滿了新訊息會被退回（不會偷偷丟掉），薄轉接層會看到",
    "dc_interim_after": "她還在想、超過這麼多秒，先送一則「處理中…」，想好直接改成答案",
    "ob_rotate_input": ("同一段對話越長越貴、越慢。上一輪她讀進去的量（含快取，取最大的一步）超過這裡，"
                        "等你停下來（或她去睡了）就在背後整理成新的一段；聊到一半不會換"),
    "ob_rotate_hard": "讀了很大的檔案之後常會到這裡。這時不等安靜，你下一句就用新的一段，剛剛聊的原話整段帶著，你不用多等",
    "ob_rotate_quiet": "停這麼久才會在背後整理；整理好了，你回來的第一句就直接用，不用等",
    "ob_rotate_rounds": "最後一整段聊天一定帶；那一段不到這麼多輪，就再往前多帶。越多她接得越自然，每一則也貴一點",
    "ob_handoff_missed": "上一則長訊息被擋掉、她沒回到就換新會話時，便條補一行讓她知道（off＝不補）",
    "ob_handoff_work": ("換新會話時，便條多帶一段「上一段的工作紀錄」：他叫她做的事、她實際跑過的指令或讀過的路徑（成功或失敗）、"
                        "她最後回了什麼；只有列在這裡的才算做過，問「看完了沒」照這份說。off＝不帶"),
    "ob_github_skill": ("每段對話開頭列一行，讓她知道有一份 GitHub／git 的只讀查法、檔案在哪；要查的時候她自己打開照著做。"
                        "off＝不列"),
    "ob_work_skills": ("預設開：每段對話開頭列出比兩份稿、收據變試算表、筆記變待辦各有一份做法、檔案在哪；要做的時候她自己打開。"
                       "比對和算錢由程式做，她看結果跟你說。off＝不列"),
    "ob_long_resend": ("這一輪太長被擋下（會話作廢）時，當場換新會話把同一則再送一次，他不會先看到失敗；最多重送 1 次。"
                       "no_tools＝那一輪還沒用過工具才重送（避免同一件事做兩次）；always＝用過工具也重送；off＝不重送"),
    "xl_shot_snapshot": ("大腦用 Screenshot 一律先檢查畫面；Snapshot 的視窗清單文字也會列出視窗標題，"
                         "all＝每次都檢查；vision＝只有要圖片或存檔才檢查。有不看的視窗就不截、回一句說明"),
    "xl_shot_idle_min": ("這個工具開著約佔 114 MB 記憶體，她要用的時候才開，開一次要等幾秒。閒滿這麼久就關，下次要用再開；做到一半不會關。"
                         "0＝開了就一直留著，直到她的引擎關掉"),
    "ob_recall": ("預設開（她自己做過的事要和記得他的事一樣，是同一套記憶）：每輪拿他這句話去比對記憶庫"
                  "（含 line/self 她自己的事），連同前幾句一起找：字面（共用的詞）加意思（本機向量模型，換個說法也對得到），"
                  "她再用你選的模型先想一下哪幾條這時候有用（多等約 2 秒），最多帶 3 條，放在他的話前面；同一個會話帶過的不重帶，"
                  "改口過的只帶改口那條。她那次沒想成就只靠本機的分數。off＝不帶（只剩第一輪的核心層）"),
    "ob_core_lead": ("預設開（她自己做過的事要和記得他的事一樣完整）：不帶的話，"
                     "換新會話後只剩便條。開著時，每個新會話（或換代後）第一輪帶一次整理好的核心記憶，"
                     "加上她答應過、喜歡、看法、這 7 天自己的生活、主動傳給他的事；之後會話自己記得，不每輪帶。"
                     "總長照「新一代第一輪：核心記憶最多幾字」，超過先砍她自己的舊項目。off＝不帶"),
    "ob_front_chars": ("0＝不帶（整份帶會讓她更常硬扯舊事）。有填字數＝記得你的事在新對話開頭整份放在她眼前，之後只補變了的，超過先不放最長的，"
                       "聊到照樣想得起來"),
    "ob_shared_mind": ("預設開：她自己醒來時看得到你們剛剛聊的原話和你要她做的事做到哪；你來聊天時，她記得自己醒來時想了什麼。"
                       "off＝兩邊都不帶，她要自己去翻才想得起來"),
    "ob_wake_own": ("預設關：她自己醒來時接在和你聊的同一段對話裡，前面聊過、做過的都還在；你的訊息永遠排前面。"
                    "開＝每次醒來開一段新的，只帶事實和幾句原話"),
    "ob_self_log": ("預設開：她在聊天、醒來、翻自己的紀錄時看到的都照同一本帳。改過的事說新的，也說得出以前；"
                    "你在記憶頁刪掉的，她哪裡都看不到。off＝照原來分開的那幾張表"),
    "ob_mirror": ("預設開：她說要做、答應你的事過了時間還沒有下文，醒來時會看到自己當初的原話和日期，一次最多一件、同一件一天最多一次；"
                  "要做、改天、放下都由她決定。程式害她沒做成的不算在她頭上。off＝不列（帳照記）"),
    "ob_mirror_days": "她自己定了時間的照她定的；沒定時間的放這麼多天才列，之後一週最多一次",
    "ob_tidy": ("預設開：哪兩條是同一件、哪條重要、哪條收起來、「我記得的他」那一頁怎麼寫，都由她醒著時自己決定；夜裡程式只把很像的兩條並排，"
                "她醒來一次看到幾對，沒整理就放著，原本的都在。off＝矛盾掃描、一模一樣的合併、重要度由夜間程式和便宜模型代做，那一頁照程式排；很像的兩條就沒有人整理"),
    "ob_tidy_pairs": "她醒來時一次並排看幾對很像的，外加幾條太長的。併掉、改短的原本那條都留著，放得回去",
    "ob_give_way_secs": ("她做事或醒著時你傳話來，她做完手上這一步就先回你，之後再接著做。這一步太久、而且只是在看或在等，"
                         "就先停掉，之後重做那一步；寫檔、送出、跑程式這種不會停在一半，要等它做完"),
    "ob_wake_talk_chars": "「醒來用自己的一段」打開時才用到。只帶上次醒來之後聊的，照原句、不摘要；放不下就留最近的，前面寫還有幾句。字越多每次醒來越貴一點",
    "ob_chat_wake_chars": "只帶上次聊天之後她醒來時寫下的，新的在前；同一段對話裡只帶一次",
}

# 回覆裡不該出現的內部記號、金鑰樣式、簡體字（驗格式用；測試入口和 /test-inbound 共用）
INTERNAL_MARKS = re.compile(r"【現場】|【剛說過】|【記憶】|\[SILENT\]|<\/?(?:thinking|tool_call|function_calls|system)\b"
                            r"|tool_use_id|\"tool_calls\"|<\|[a-z_]+\|>", re.I)
SECRET_LIKE = xl_redact.FORMATS  # 金鑰格式只在 xl_redact 一份
SIMPLIFIED = set("们这说话会对没时间吗么来个为还过发现让觉儿车门问题见长东应该样请谢经乐网图书语")


# ---------- 設定（兩個設定頁共用；照 xl_scene 的樣子） ----------
def setting(db, sender, name):
    import line_inner  # noqa: PLC0415
    default = SETTINGS[name][2]
    if db is None:
        return default
    try:
        value = str(line_inner.setting(db, sender, name, default))
    except Exception:  # noqa: BLE001
        return default
    return value if value in SETTINGS[name][1] else default


def set_option(db, sender, name, value):
    import line_inner  # noqa: PLC0415
    if name not in SETTINGS:
        return "不認得這個設定。"
    value = "" if value is None else str(value).strip()
    if value not in SETTINGS[name][1]:
        return "不認得這個選項。"
    line_inner.set_setting(db, sender, name, value)
    return f"{SETTINGS[name][0]}：{value}。"


def panel_state(db, sender):
    return {name: setting(db, sender, name) for name in SETTINGS} | {
        "labels": {name: spec[0] for name, spec in SETTINGS.items()},
        "hints": dict(HINTS),
        "choices": {name: list(spec[1]) for name, spec in SETTINGS.items()},
        "switches": list(SWITCHES)}


def _typed(value):
    """數字的設定回 int；on／off 這類回原字串。"""
    text = str(value)
    return int(text) if text.lstrip("-").isdigit() else text


def config(db=None, sender=None):
    return {name: _typed(setting(db, sender, name)) for name in SETTINGS}


# ---------- 小工具 ----------
_ID_JUNK = re.compile(r"[^A-Za-z0-9._-]")


def safe_id(value, limit=80) -> str:
    """平台 id → 只剩 [A-Za-z0-9._-] 的字串（給 request_id、session_id 用）。"""
    text = re.sub(r"\.{2,}", "-", _ID_JUNK.sub("-", str(value or ""))).strip("-.")  # ".." 會變成上一層資料夾
    return text[:limit].strip("-.") or "x"


def _life_lead(host, item, rid, text):
    """他的話前面帶【生活】格（她今天的生活日誌，每輪重算）；沒開、讀不到就照原文。"""
    if getattr(host, "db", None) is None:
        return text
    try:
        import xl_life  # noqa: PLC0415
        block = xl_life.turn_block(host.db, getattr(host, "sender", None), item.get("text") or "", request_id=rid)
    except Exception as exc:  # noqa: BLE001 - 生活壞掉不能拖垮聊天
        LOG.warning("xl_host: life block skipped (%s)", type(exc).__name__)
        return text
    return f"{block}\n\n{text}" if block else text


def _late_lead(host, item):
    """她之前想傳、排太久沒送出去的（xl_idle.held_back）：他來聊天時跟她說一次。回 (哪幾筆, 要說的)。"""
    if getattr(host, "db", None) is None or item.get("author") != "owner" or item.get("resumed"):
        return [], []
    try:
        import xl_idle  # noqa: PLC0415
        rows = xl_idle.held_back(host.db, host.clock())
        return rows, xl_idle.held_lines(rows, host.clock())
    except Exception as exc:  # noqa: BLE001 - 少一句事實，照常聊
        LOG.warning("xl_host: late lines skipped (%s)", type(exc).__name__)
        return [], []


def _principal(host):
    """bridge 記生活、主動訊息、提醒用的主人身分（schedule_host.owner；和 xl-host 的 Discord sender 不一定一樣）。"""
    owner = getattr(host, "life_owner", None)
    if owner is None and getattr(host, "db", None) is not None:
        try:
            import schedule_host  # noqa: PLC0415
            owner = schedule_host.owner(host.db, None)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("xl_host: owner lookup failed (%s)", type(exc).__name__)
    return owner


OWN_MARKS = ("【跟這個話題有關",)


def _own_lead(host, item, seen=""):
    """她自己的生活筆記（line_ownlife：她讀的文章、滑到的、他分享的東西）也進大腦：
    她的生活要讓她覺得是自己做的。索引（LIFE_HEADER 起頭那段）同一個會話沒變就不重帶，
    話題碰到的那段（recall）有就帶，同一則一個會話說一次（xl_notes.fresh）。回 (段落, 索引的 key)。"""
    db = getattr(host, "db", None)
    if db is None:
        return "", seen
    try:
        import line_ownlife  # noqa: PLC0415
        carry = {}
        raw = line_ownlife.chat_block(db, _principal(host), query=item.get("text") or "", carry=carry)
        if carry.get("ids") and item.get("request_id") and getattr(host, "own_carried", None) is not None:
            host.own_carried[item["request_id"]] = carry  # 回完記「剛聊過」（line_ownlife.after_reply）
            while len(host.own_carried) > SEEN_CAP:
                host.own_carried.popitem(last=False)
    except Exception as exc:  # noqa: BLE001 - 生活壞掉不能拖垮聊天
        LOG.warning("xl_host: ownlife block skipped (%s)", type(exc).__name__)
        return "", seen
    if not raw:
        return "", seen
    cut = min([raw.find(m) for m in OWN_MARKS if m in raw] or [len(raw)])
    digest, recall = raw[:cut].strip(), raw[cut:].strip()
    key = hashlib.sha1(digest.encode("utf-8")).hexdigest()[:16] if digest else seen
    parts = [p for p in ((digest if key != seen else ""), recall) if p]
    return "\n\n".join(parts), key


REACH_HOURS = 18  # 她主動傳的話，往回看幾小時（今天早上傳的，下午他問起還要記得）
REACH_MAX = 6  # 心跳、桌寵泡泡、提醒等都記在 reachout_log，合起來最多幾則
REACH_CHARS = 160
PET_MAX = 2
SAID_HEAD = "【剛說過】（下面是你自己最近說過、做過的事，不是別人替你做的；他接話或問起時照這些講）"
# reachout_log.channel → 在哪裡說的（心跳的 "line" 不標；舊路用 channel=line 算每天次數，所以其他來源一律用別的值）
SAID_WHERE = {"pet": "桌寵上", "said:card": "寄明信片", "said:remind": "提醒他", "said:brief": "早報", "said:care": "紀念日",
              "said:recall": "回顧", "said:post": "日常分享", "said:price": "價格提醒",
              "said:deep": "深查報告", "said:petchat": "桌寵上回他"}


def _said_where(channel):
    where = SAID_WHERE.get(str(channel or ""))
    return f"（{where}）" if where else ""


def _reach_lead(db, now=None, after=0.0, done="", sender=None):
    """她最近主動傳給他的話（心跳寫在 reachout_log）。主動訊息不經大腦會話，不帶的話他接話時她會說
    「我沒講過」。只有他會收到主動訊息。
    用人設說明過的【剛說過】（＝你們前面聊過的）當對話紀錄放：放成【現場】附註時她會說「附註說我傳過，
    但我在對話裡看不到、不能認」。after：這個會話已經帶過的最晚一則（帶過就在會話裡了，不重帶）。
    done：她幫他做的事最新狀態（xl_work.lead，第一人稱），一起放進【剛說過】（用電腦做的事也要讓她覺得
    是自己做的；放【現場】系統附註她會當成別人說的）。
    回傳 (要放的段落, 這次帶到的最晚時間)；沒有就 ("", after)。"""
    stamp = float(now if now is not None else time.time())
    since = max(stamp - REACH_HOURS * 3600, float(after or 0.0))
    rows = []
    if db is not None:
        try:
            sql, args = "SELECT at, text, channel FROM reachout_log WHERE at>? AND at<=? AND text<>''", [since, stamp]
            if sender:  # 提醒等是照收件人記的：只帶給他的（主動訊息本來就只傳給他）
                sql, args = sql + " AND sender=?", args + [str(sender)]
            found = db.execute(sql + " ORDER BY at DESC LIMIT ?", (*args, REACH_MAX * 4)).fetchall()
        except (sqlite3.Error, SystemError):  # 表還沒建（沒主動傳過）；別的執行緒同時用這條連線時，Python 會報成 SystemError
            found = []
        pets = 0
        for row in found:  # 桌寵泡泡多，最多留 PET_MAX 則，別把心跳、提醒擠掉
            pet = row[2] in ("pet", "said:petchat")  # 桌寵泡泡和桌寵上的回話一起算
            pets += pet
            if not pet or pets <= PET_MAX:
                rows.append(row)
            if len(rows) >= REACH_MAX:
                break
    lines, newest = [], float(after or 0.0)
    for at, said, channel in reversed(rows):
        said = " ".join(str(said or "").split())
        if said:
            clip = said if len(said) <= REACH_CHARS else said[:REACH_CHARS] + "…"
            when = xl_shared.when(at, stamp)
            lines.append(f"{when}{_said_where(channel)} 你：{clip}")
            newest = max(newest, float(at))
    lines += [x.strip() for x in str(done or "").splitlines() if x.strip()]
    if not lines:
        return "", after
    return SAID_HEAD + "\n" + "\n".join(lines), newest


SELF_HEAD = "【現場】（我自己知道的事，不是他說的話）"
SELF_FACTS = 6
TOLD_HEAD = "我之前自己說過的（想法變了就說為什麼變）："
LOOSE_HEAD = "我以前說過、跟他這句只是有同樣的字（不一定有關）："
SELF_CHARS = 120


def _mood_line(db, who, now, where="chat"):
    """她心裡還沒收尾的事：唯一入口 line_mood.inject。
    每輪只帶她自己決定的做法（行為提示，不帶心情名稱、不帶數字）；心情是哪件事引起的在 her_now。
    壞掉回空字串（inject 自己接住）。"""
    import line_mood  # noqa: PLC0415
    return line_mood.inject(db, who, now, where=where)


def _selfmem_lines(db, who, prompt, now):
    """她自己之前說過的喜好、看法、答應過的事（line_inner.inner_self，bridge 收尾那步記的）。
    不帶的話，她會前後矛盾或說不記得自己答應過什麼。"""
    try:
        import line_inner  # noqa: PLC0415
        if line_inner.setting(db, who, "selfmem") != "on":
            return []
        items = line_inner.relevant(db, who, prompt or "", now, limit=SELF_FACTS)
        loose = line_inner.loosely(db, who, prompt or "", {text for _kind, text in items})
        kinds, tags = line_inner.KINDS, line_inner.text_marks(db, who)
    except Exception as exc:  # noqa: BLE001
        LOG.warning("xl_host: self facts skipped (%s)", type(exc).__name__)
        return []

    def line(kind, text):
        said = her_name.as_me(" ".join(str(text or "").split()))  # 抽出來的條目是第三人稱，改成她自己
        return (f"・{kinds.get(kind, kind)}：{said if len(said) <= SELF_CHARS else said[:SELF_CHARS] + '…'}{tags.get(text, '')}"
                if said else "")
    out = []
    for head, rows in ((TOLD_HEAD, items), (LOOSE_HEAD, loose[:max(0, SELF_FACTS - len(items))])):
        lines = [one for one in (line(*row) for row in rows) if one]
        out += [head, *lines] if lines else []
    return out


SELF_DAYS = 3        # 每輪帶最近幾天（今天、昨天、前天）滑 IG／Threads 和幫他做的事
SELF_WORK_SHOW = 3   # 每輪最多列幾件幫他做的事
SELF_WORK_CHARS = 90
def _strip_later(text):
    """[LATER n] 是給程式看的標記，記進她做過的事之前拿掉。"""
    try:
        import xl_mind  # noqa: PLC0415
        return xl_mind.parse_later(text)[0]
    except Exception:  # noqa: BLE001
        return str(text or "")


def _day_word(at, now):
    gap = (datetime.date.fromtimestamp(now) - datetime.date.fromtimestamp(at)).days
    return {0: "今天", 1: "昨天", 2: "前天"}.get(gap, time.strftime("%m/%d", time.localtime(at)))


def _feed_lines(db, now, days=SELF_DAYS):
    """她最近幾天滑 IG／Threads（social_feed_runs）：一天一行，「看了」幾則和「記了」幾篇分開講。
    只帶筆記的話，她會把記了幾篇說成看了幾則。"""
    import line_selfmem  # noqa: PLC0415
    today = datetime.datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
    out = []
    for back in range(days):
        start = today - datetime.timedelta(days=back)
        words = line_selfmem.feed_words(line_selfmem.feed_counts(db, start.timestamp(),
                                                                 (start + datetime.timedelta(days=1)).timestamp()))
        if words:
            out.append(f"・{_day_word(start.timestamp(), now)}{words}")
    return out


def _work_lines(db, who, now, since, limit, chars=SELF_WORK_CHARS):
    """她在電腦上幫他做過的事（line_selfmem._work，同一本帳）→ [(時間, 一行)]，新的在後。"""
    import line_selfmem  # noqa: PLC0415
    rows = sorted(line_selfmem._work(db, who, since), key=lambda r: float(r[1] or 0))[-limit:] if limit else []
    out = []
    for _src, at, content, _source in rows:
        body = re.sub(r"^【我自己的事】\S*\s*", "", str(content))
        body = body if len(body) <= chars else body[:chars - 1] + "…"
        out.append((float(at or 0), f"・{xl_shared.when(at or 0, now)}{body}"))
    return out


def _recent_errors_block(host, now):
    """從封存庫唯讀取出最近被他糾正的事實（recent_errors）；沒有或錯了回 ""。"""
    source = _archive_source(host)
    if source is None:
        return ""
    import line_facts  # noqa: PLC0415
    import xl_scene  # noqa: PLC0415
    rows = []
    try:
        if isinstance(source, sqlite3.Connection):
            rows = line_facts.recent_errors(source)
        else:
            path = Path(source)
            if not path.is_file():
                return ""
            conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
            try:
                rows = line_facts.recent_errors(conn)
            finally:
                conn.close()
    except sqlite3.OperationalError:
        return ""
    sender = getattr(host, "sender", None)
    return xl_scene.errors_block(
        rows,
        days=int(xl_scene.setting(host.db, sender, "ob_errors_days")),
        n=int(xl_scene.setting(host.db, sender, "ob_errors_n")),
        now=now,
    )


def _bond_lead(host, now=None, front=False):
    """【我們】【他】（xl_bond.scene_block）。
    front＝整份已經在她眼前（xl_front），這裡只剩想問他的、他設的提醒和話題現況。"""
    db = getattr(host, "db", None)
    who = _principal(host)
    if db is None or not who:
        return ""
    try:
        import xl_bond  # noqa: PLC0415
        return xl_bond.scene_block(db, who, now=now, zones=() if front else xl_bond.ZONES)
    except Exception as exc:  # noqa: BLE001 - 一塊壞掉不影響聊天
        LOG.warning("bond scene skipped (%s)", type(exc).__name__)
        return ""


def _mind_lines_block(db, who, now):
    import xl_mind  # noqa: PLC0415
    return xl_mind.scene_block(db, who, now=now)


def _idle_block(db, who, now, woke_before=None, used=None):
    """她現在在做什麼、他不在時她做了什麼、上次找他的結果、最近改了自己什麼、剛被擋下的（事實，約 600 字）。"""
    import xl_idle  # noqa: PLC0415
    facts = xl_idle.chat_facts(db, who, now, woke_before, used)
    return ("我自己這邊的狀況（閒的時候自己做的、自己決定的）：\n" + facts) if facts else ""


def _self_lead(host, item, now=None, woke_before=None, used=None):
    """只有他的會話帶；沒有就回空字串。
    再帶最近幾天滑 IG／Threads 的回合、幫他做的事。只帶事實，規矩在人設裡講一次。
    used：這次帶了帳上哪幾列（her_log），那一輪成功了叫的人才記「帶過」。"""
    db = getattr(host, "db", None)
    if db is None:
        return ""
    who = _principal(host)
    if not who:
        return ""
    stamp = float(now if now is not None else time.time())
    lines = []
    if her_name.WAS:  # 改過名字：前面的對話裡她自己說過舊名字，沒有這一句她會以為自己還叫那個
        lines.append(f"我現在叫{her_name.HER}，名字是他改的；以前叫{'、'.join(her_name.WAS)}，前面說的那個就是我。")
    mood = _mood_line(db, who, stamp)
    if mood:
        lines.append(mood)
    facts = _selfmem_lines(db, who, item.get("text") or "", stamp)
    lines += facts
    for name, fn in (("feed", lambda: _feed_lines(db, stamp)),
                     ("work", lambda: [x for _at, x in _work_lines(db, who, stamp, stamp - SELF_DAYS * 86400,
                                                                     SELF_WORK_SHOW)])):
        try:
            got = fn()
        except Exception as exc:  # noqa: BLE001 - 一塊壞掉不影響聊天
            LOG.warning("xl_host: self %s skipped (%s)", name, type(exc).__name__)
            continue
        if got and name == "feed":
            lines.append("我最近滑 IG 和 Threads（脆）（「看了」是滑過的則數，「記了」才是寫成筆記的）：")
            lines += got
        elif got:
            lines.append("我最近在電腦上幫他做的事：")
            lines += got
    for label, fn in (("mind", lambda: _mind_lines_block(db, who, stamp)),
                      ("errors", lambda: _recent_errors_block(host, stamp)),
                      ("idle", lambda: _idle_block(db, who, stamp, woke_before, used))):
        try:
            block = fn()
        except Exception as exc:  # noqa: BLE001 - 不影響聊天
            LOG.warning("xl_host: self %s skipped (%s)", label, type(exc).__name__)
            block = ""
        if block:
            lines.append(block)
    return SELF_HEAD + "\n" + "\n".join(lines) if lines else ""


CORE_HEAD = "【現場】（新的一段對話剛開始，我先把記得的事看一遍；不是他說的話）"
CORE_HIM = ("我記得的他（之前聊天整理下來的，裡面的「使用者」就是他；"
            "這裡只是一部分）：")
CORE_ME = "關於我自己（我自己說過、做過的事；這裡只是最近的一部分）："
CORE_SAID = "我說過的（答應過、喜歡、看法）："
CORE_LIFE = "這 {days} 天我自己的生活（讀過、滑過、記下的）："
CORE_DIARY = "我這兩天寫的日記（太長的只放開頭，全文用 diary 看）："
CORE_DIARY_CHARS = 700  # 一天最多帶幾字；平常一天三百到一千字
CORE_REACH = "這 {days} 天我主動傳給他 {n} 則"
CORE_DID = "我做過的（{scroll}在電腦上幫他做的事）："
CORE_MIND = "我心裡還掛著的事："
CORE_FEED = "・這 {days} 天我{words}"
CORE_WORK = "・這 {days} 天我在電腦上幫他做了 {n} 件事{tail}"
CORE_WORK_NONE = "・這 {days} 天我沒在電腦上幫他做事；更早之前最近幾件（日期照下面寫的講）："
CORE_WORK_SHOW = 3  # 幫他做的事另外列最近幾件（7 天前的也列，舊路徑補進帳的才找得到出處）
CORE_DAYS = 7
CORE_LIFE_NOTES = 12  # 生活筆記最多列幾則（每則照設定頁一行的字數；放不下先砍最舊的）
CORE_REACH_SHOW = 5  # 主動傳過的，另外列最近幾則（一天內的已經在【剛說過】，這裡列更早的）
CORE_KIND_ORDER = ("promise", "like", "over", "dislike", "view", "fact")


def _core_budget(host):
    """總字數上限：沿用 xl_scene 的 ob_core_chars（設定頁「新一代第一輪：核心記憶最多幾字」，預設 8000）。"""
    over = getattr(host, "_settings_override", {}) or {}
    if "ob_core_chars" in over:
        return int(over["ob_core_chars"])
    import xl_scene  # noqa: PLC0415
    return int(xl_scene.setting(host.db, getattr(host, "sender", None), "ob_core_chars"))


def _archive_source(host):
    """舊路 L2 核心所在的封存庫（連線、路徑或 None）；怎麼找寫在 xl_shared.archive_source。"""
    return xl_shared.archive_source(host.db, getattr(host, "archive", None))


def _core_memory(host, hers_only=False):
    """L2 核心原文（line_layered.active：mode=layered、l2_active=1 的那一版），唯讀打開封存庫；沒有、讀不到回 ""。
    不叫 line_layered.render：那要 Open WebUI 的記憶池才能逐行核對，xl-host 沒有；夜間換版時已經核對過。
    hers_only＝只要她自己寫的那一頁：程式排的那一頁是從同一批記憶挑的，整份都帶了就不重複。"""
    source = _archive_source(host)
    if source is None:
        return ""
    import line_layered  # noqa: PLC0415
    import xl_tidy  # noqa: PLC0415

    def page(conn):  # 她自己寫過那一頁就用她的
        hers = xl_tidy.core_text(conn)
        if hers:
            owner = host.db.execute("SELECT sender FROM owners").fetchone()
            if owner and xl_tidy.on(host.db, owner[0]):
                return hers
        return "" if hers_only else (line_layered.active(conn) or {}).get("text")
    if isinstance(source, sqlite3.Connection):
        text = page(source)
    else:
        path = Path(source)
        if not path.is_file():
            return ""
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
        try:
            text = page(conn)
        finally:
            conn.close()
    return str(text or "").strip()


def _core_said(db, who, skip=()):
    """她說過的（line_inner.inner_self 全部 active，不只相關的）→ [(時間, 一行)]，第一人稱。selfmem 關就不帶。
    skip＝已經列在「還沒做到的」那幾件（inner_self 的編號）。"""
    import line_inner  # noqa: PLC0415
    if line_inner.setting(db, who, "selfmem") != "on":
        return []
    import her_now  # noqa: PLC0415
    chose = her_now.picked(db, who)[0] is not None  # 她挑過「現在的我」：喜惡和看法只放那一份，這裡不再把全部舊話擺一次
    order = {kind: index for index, kind in enumerate(CORE_KIND_ORDER)}
    rows = sorted((r for r in line_inner.facts(db, who) if not chose or r[1] == "promise"), key=lambda r: (order.get(r[1], len(order)), -float(r[3] or 0)))
    tags = line_inner.marks(db, who)
    out = []
    for fid, kind, said, at in rows:
        said = her_name.as_me(" ".join(str(said or "").split()))
        if said and fid not in skip:
            clip = said if len(said) <= SELF_CHARS else said[:SELF_CHARS] + "…"
            out.append((float(at or 0), f"・{line_inner.KINDS.get(kind, kind)}：{clip}{tags.get(fid, '')}"))
    return out


def _core_older_summary(db, who, now):
    """7 天前更早的自我紀錄總覽：有更早紀錄時講明 my_log 翻得到。"""
    import line_selfmem  # noqa: PLC0415
    cutoff = float(now) - CORE_DAYS * 86400
    # 不每輪 facts(db, who, 0.0) 全表掃：用有界線、standby 開著時不提的 older_summary（帳本本身不動）
    found = line_selfmem.older_summary(db, who, cutoff)
    if not found:
        return None
    count, oldest = found
    earliest = time.strftime("%Y-%m-%d", time.localtime(oldest))
    line = (f"・更早之前我還有 {count} 件事（最早從 {earliest} 開始）；"
            f"{CORE_DAYS} 天前的事，用 my_log 想得起來。")
    return oldest, line


def _core_diary(db, who, now):
    """昨天和今天的日記，各取現在這一版 → [(時間, 一行)]。standby 開著時不帶；沒寫就沒有。"""
    import line_deliver  # noqa: PLC0415
    import xl_diary  # noqa: PLC0415
    if line_deliver.standby_on(who):
        return []
    out = []
    for name, stamp in (("昨天", now - 86400), ("今天", now)):
        got = xl_diary.current(db, xl_diary.day_of(stamp))
        text = " ".join(str(got["text"] if got else "").split())
        if text:
            clip = text if len(text) <= CORE_DIARY_CHARS else text[:CORE_DIARY_CHARS] + "…"
            out.append((float(got["at"]), f"・{name}（{got['day']}）：{clip}"))
    return out


def _core_life(db, who, now):
    """這 7 天她自己的生活（line_ownlife.life_digest，days=7）→ ([開頭幾行], [(時間, 一行)])。
沒資料回空的。"""
    import datetime  # noqa: PLC0415
    import line_deliver  # noqa: PLC0415
    import line_ownlife  # noqa: PLC0415
    if (not line_ownlife.ENABLED or not line_ownlife.is_on(db, who, "on") or not line_ownlife.is_on(db, who, "chat_on")
            or line_deliver.standby_on(who)):
        return [], []
    opts = line_ownlife.chat_opts(db, who)
    digest = line_ownlife.life_digest(db, who, datetime.datetime.fromtimestamp(now),
                                      {**opts, "days": CORE_DAYS, "notes": CORE_LIFE_NOTES, "chars": 100000,
                                       "cool_hours": 0})
    lines = [x for x in str(digest.get("text") or "").splitlines()[1:] if x.strip()]  # 第一行是 LIFE_HEADER
    entries = list(digest.get("entries") or [])
    cut = max(0, len(lines) - len(entries))  # 前面是「今天看了幾則」「這 30 天看得比較多的」，後面一行一則（cool_hours=0 沒有結尾那行）
    fix = lambda x: "・" + x[2:] if x.startswith("- ") else x  # noqa: E731
    return [fix(x) for x in lines[:cut]], [(float(e.get("at") or 0), fix(x)) for e, x in zip(entries, lines[cut:])]


def _core_reach(db, who, now):
    """她主動傳給他的（reachout_log）：這 7 天幾則，加上一天內以外最近幾則 → (總則數, [(時間, 一行)])。
    一天（REACH_HOURS）內的這一輪【剛說過】會帶，這裡不重複。"""
    since = now - CORE_DAYS * 86400
    try:
        total = db.execute("SELECT COUNT(*) FROM reachout_log WHERE sender=? AND at>? AND at<=? AND text<>''",
                           (str(who), since, now)).fetchone()[0]
        rows = db.execute("SELECT at, text, channel FROM reachout_log WHERE sender=? AND at>? AND at<=? AND text<>'' "
                          "ORDER BY at DESC LIMIT ?", (str(who), since, now - REACH_HOURS * 3600,
                                                       CORE_REACH_SHOW)).fetchall()
    except sqlite3.Error:  # 表還沒建（沒主動傳過）
        return 0, []
    out = []
    for at, said, channel in reversed(rows):
        said = " ".join(str(said or "").split())
        clip = said if len(said) <= REACH_CHARS else said[:REACH_CHARS] + "…"
        when = xl_shared.when(at, now)
        out.append((float(at), f"・{when}{_said_where(channel)} 我傳給他：{clip}"))
    return int(total or 0), out


def _core_did(db, who, now):
    """這 7 天滑 IG／Threads 的合計、在電腦上幫他做了幾件事＋最近幾件 → ([開頭幾行], [(時間, 一行)])。
    帳上沒有的話，她只能把記得的事當成來源不明的講。"""
    since = now - CORE_DAYS * 86400
    head = []
    feed = line_selfmem.feed_words(line_selfmem.feed_counts(db, since, now + 1))
    if feed:
        head.append(CORE_FEED.format(days=CORE_DAYS, words=feed))
    recent = _work_lines(db, who, now, now - line_selfmem.LOOKBACK_DAYS * 86400, CORE_WORK_SHOW, chars=REACH_CHARS)
    n = sum(1 for _src, at, _c, _s in line_selfmem._work(db, who, since) if float(at or 0) <= now)
    if n:
        head.append(CORE_WORK.format(days=CORE_DAYS, n=n, tail="，最近幾件：" if recent else "。"))
    elif recent:  # 「做了 0 件，最近幾件：」會被她講成紀錄矛盾
        head.append(CORE_WORK_NONE.format(days=CORE_DAYS))
    return head, recent


def _core_lead(host, item, now=None, front=None):
    """
    只給他的輪次（呼叫端判斷）；設定 ob_core_lead 關、沒 DB、全部沒資料回 ""；任何一塊壞掉就少那一塊，不擋聊天。
    總長照 ob_core_chars：超過先砍「關於我自己」最舊的項目，還不夠才截核心（保留頭尾）。
    front＝同一輪的 xl_front.Lead：他的事整份在那裡，這裡就不放程式挑的那一頁。"""
    db = getattr(host, "db", None)
    if db is None:
        return ""
    try:
        if str(host.cfg("ob_core_lead")) != "on":
            return ""
        budget = _core_budget(host)
    except Exception as exc:  # noqa: BLE001
        LOG.warning("xl_host: core lead skipped (%s)", type(exc).__name__)
        return ""
    stamp = float(now if now is not None else time.time())
    try:
        core = _core_memory(host, hers_only=bool(front and front.whole))
    except Exception as exc:  # noqa: BLE001 - 封存庫讀不到：少核心那塊，其他照帶
        LOG.warning("xl_host: core memory skipped (%s)", type(exc).__name__)
        core = ""
    who = _principal(host)
    def _core_mind(db_conn, person, ts):
        import xl_mind  # noqa: PLC0415
        return xl_mind.core_lines(db_conn, person, now=ts, limit=5)

    said, life_head, life, reach_n, reach, did_head, did, mind_rows, older_rows, diary = [], [], [], 0, [], [], [], [], [], []
    if who:
        core_errors = 0
        for name, fn in (("said", lambda: _core_said(db, who, front.promised if front else ())), ("life", lambda: _core_life(db, who, stamp)),
                         ("reach", lambda: _core_reach(db, who, stamp)), ("did", lambda: _core_did(db, who, stamp)),
                         ("mind", lambda: _core_mind(db, who, stamp)),
                         ("diary", lambda: _core_diary(db, who, stamp)),
                         ("older", lambda: _core_older_summary(db, who, stamp))):
            try:
                got = fn()
            except Exception as exc:  # noqa: BLE001 - 一塊壞掉不影響別塊
                if name in ("said", "life", "reach"):
                    core_errors += 1
                LOG.warning("xl_host: core %s skipped (%s)", name, type(exc).__name__)
                continue
            if name == "said":
                said = got
            elif name == "life":
                life_head, life = got
            elif name == "did":
                did_head, did = got
            elif name == "mind":
                mind_rows = [x for x in got if not front or x[1] not in front.pacts]
            elif name == "diary":
                diary = got
            elif name == "older":
                older_rows = [got] if got else []
            else:
                reach_n, reach = got
        if core_errors >= 3 and not (said or life_head or life or reach_n or did_head or did or mind_rows):
            older_rows = []

    def build(core_text):
        mine = []
        if said:
            mine += [CORE_SAID] + [line for _at, line in said]
        if mind_rows:
            mine += [CORE_MIND] + [line for _at, line in mind_rows]
        if life_head or life:
            mine += [CORE_LIFE.format(days=CORE_DAYS)] + life_head + [line for _at, line in life]
        if diary:
            mine += [CORE_DIARY] + [line for _at, line in diary]
        if reach_n:
            mine.append(CORE_REACH.format(days=CORE_DAYS, n=reach_n) + ("，比較早的幾則：" if reach else "。"))
            mine += [line for _at, line in reach]
        if did_head or did:
            mine += [CORE_DID.format(scroll="滑 IG 和 Threads（脆）、" if her_social.has(db, who) else "")] + did_head + [line for _at, line in did]
        if older_rows:
            mine += [line for _at, line in older_rows]
        parts = ([CORE_HIM, core_text] if core_text else []) + ([CORE_ME] + mine if mine else [])
        return CORE_HEAD + "\n" + "\n".join(parts) if parts else ""

    text = build(core)
    pools = [said, mind_rows, life, diary, reach, did, older_rows]
    while len(text) > budget and any(pools):  # 先砍「關於我自己」最舊的一項
        pool = min((p for p in pools if p), key=lambda p: min(at for at, _line in p))
        pool.remove(min(pool, key=lambda x: x[0]))
        text = build(core)
    if len(text) > budget and core:
        import xl_scene  # noqa: PLC0415
        room = budget - (len(text) - len(core))
        text = build(xl_scene.clip(core, room)) if room > 0 else build("")
    return text if len(text) <= budget else ""


# ---------- 每輪撈相關記憶（命中層）：怎麼找、帶不帶在 xl_recall_find ----------
HUSH_HEAD = "【他說過別提的】（他的意思，讓我知道；不是今天說的）"
RECALL_HEAD = "【現場】（我想起來的，可能跟他這句有關；不是他說的話）"
RECALL_ME = "我自己的事（我做過、說過的，不是他的）："
RECALL_US = "我們之間的事："
RECALL_HIM = "我記得的他："
RECALL_CHARS = 1200  # 照 xl_scene memory 格
RECALL_LINE = 200    # 一條最多幾字
RECALL_QUIET_DAYS = 3  # 記憶幾天沒更新就在那行後面附「N 天沒動靜」這個事實。
                       # 話題過不過期由她自己判斷，程式不藏、不降權、不刪
SELF_PATH = "line/self"
RECALL_FILTERS = {
    # 目的：他／整理已經從記憶庫刪掉或封存的那條，不再當成「我記得的」帶進來（不硬刪，表裡還在、可還原）
    "RECALL_GONE": "memory_live",
}


def _recall_note(host, counts):
    """被濾的筆數有變才記一筆（每輪都查，不要同樣的數字一直重記）。"""
    import guard_events  # noqa: PLC0415
    last = getattr(host, "_recall_noted", None)
    if last is None:
        last = host._recall_noted = {}
    for rule, count in counts.items():
        if count and last.get(rule) != count:
            guard_events.note(rule, RECALL_FILTERS[rule], "block", "xl_host.recall_pool", count)
        last[rule] = count


BACKUP_LOOKBACK = 86400.0  # 備援的新會話帶最近多久的原話
KEPT_TURNS = 40            # 從封存補最多幾輪


def _same_turn(rid, rids):
    """這個大腦 request id 是不是 rids 裡某一則的（重送、備援的 id 是原本的加尾碼）。"""
    rid = str(rid or "")
    return bool(rid) and any(rid == one or rid.startswith(f"{one}-") for one in rids if one)


def _turns_kept(host, item, start, end):
    """xl-host 重開前他和她的原話（xl_shared.talk：交件匣＋封存庫，只有一般聊天）。讀不到就回 []（少補，不影響這一輪）。"""
    return [xl_rotate.Said(row.role, row.text, row.src, row.at) for row in xl_shared.talk(
        host.db, item.get("sender"), start, end, archive=getattr(host, "archive", None), skip_rid=item["request_id"],
        limit=KEPT_TURNS)]


def _bond_pool(host):
    """【我們】【他】只列最新幾筆，沒列出來的也要想得起來。讀不到回 []，只少這一塊。"""
    try:
        import xl_bond  # noqa: PLC0415
        return xl_bond.unlisted(getattr(host, "db", None), _principal(host), now=_recall_now(host))
    except Exception as exc:  # noqa: BLE001
        LOG.warning("xl_host: bond recall skipped (%s)", type(exc).__name__)
        return []


def _recall_pool(host):
    """記憶庫的即時表 xl_memory_live（bridge 每幾分鐘對帳＋每次寫入後補那一筆，line_memory_live），
    在 _archive_source(host) 那個封存庫裡，唯讀查。來源已經不在的（gone_at）拿掉；他更正過的照帶，附上現在是什麼。沒表就沒有。
    再加上她自己記在 xl_bond、這輪沒列出來的（_bond_pool）。"""
    import line_memory_live  # noqa: PLC0415
    import line_recall  # noqa: PLC0415
    bond = _bond_pool(host)
    source = _archive_source(host)
    if source is None:
        return bond
    conn = source
    if not isinstance(source, sqlite3.Connection):
        path = Path(source)
        if not path.is_file():
            return bond
        conn = xl_sqlite.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    try:
        items, gone = line_memory_live.read(conn)
        now_says = line_recall.corrected(conn)
    finally:
        if conn is not source:
            conn.close()
    _recall_note(host, {"RECALL_GONE": gone})
    items = [{**m, "fixed": now_says[str(m.get("id"))]} if str(m.get("id")) in now_says else m for m in items]
    return line_selfmem.recall_view(getattr(host, "db", None), _principal(host), items) + bond


def _recall_names(host, query):
    try:
        import line_memreuse  # noqa: PLC0415
        return line_memreuse.names_in(getattr(host, "db", None), _principal(host), query)
    except Exception as exc:  # noqa: BLE001 - 讀不到對照表就照他原本的字找
        LOG.warning("xl_host: other names skipped (%s)", type(exc).__name__)
        return []


def _recall_trace(host, trace):
    """這輪怎麼決定的：編號和數字，不記內容。"""
    if not trace:
        return
    LOG.info("xl_host: recall %s", " ".join(f"{k}={v}" for k, v in trace.items()))
    if not trace.get("vector"):
        host.stats["recall_no_vector"] = host.stats.get("recall_no_vector", 0) + 1


def _hush_lead(host, item):
    """不是規則、不擋她說話、不刪記憶；回 (文字, [X…]) 給回想排序用。讀不到回 ("", [])。"""
    db = getattr(host, "db", None)
    if db is None:
        return "", []
    try:
        import line_cooldown  # noqa: PLC0415
        senders = line_cooldown.senders_for(db, item.get("sender"), _principal(host), *getattr(host, "owner_ids", ()))
        items = line_cooldown.facts(db, senders, host.clock())
    except Exception as exc:  # noqa: BLE001
        LOG.warning("xl_host: hush facts skipped (%s)", type(exc).__name__)
        return "", []
    if not items:
        return "", []
    lines = line_cooldown.fact_lines(items)
    return "\n".join([HUSH_HEAD] + ["・" + line for line in lines]), [row[0] for row in items]


def _recall_render(groups):
    return "\n".join([RECALL_HEAD] + [x for title, lines in groups.items() if lines for x in (title, *lines)])


def _recall_now(host):
    try:
        return float(host.clock())
    except Exception:  # noqa: BLE001 - 拿不到時間就不附「幾天沒動靜」
        return None


def _quiet_note(memory, now):
    """這條記憶最後一次更新距今 ≥ RECALL_QUIET_DAYS 天，附「（N 天沒動靜）」；只是事實，不影響排序、不藏。
    時間不像真的時間戳（測試用的 1、5 之類）或拿不到現在時間就不附。"""
    try:
        at = float(memory.get("updated_at") or memory.get("created_at") or 0)
    except (TypeError, ValueError):
        return ""
    if now is None or at < 1e9 or now - at < RECALL_QUIET_DAYS * 86400:
        return ""
    return f"（{int((now - at) // 86400)} 天沒動靜）"


def _fixed_note(memory):
    """他更正過的那條附的事實（line_recall.corrected）。"""
    if "fixed" not in memory:
        return ""
    now_says = " ".join(memory["fixed"].split())[:RECALL_LINE]
    return f"（他後來更正過，現在是：{now_says}）" if now_says else "（後來查過，這條記錯了）"


Asked = collections.namedtuple("Asked", "pool words names seen hush key")


def _recall_ask(host, query, seen=(), hush=(), before=()):
    """拿什麼去找：記憶池、前幾句＋這句、其他叫法、帶過的、他說別提的。key＝這些全部的指紋（先跑的能不能用就看它）。"""
    import xl_recall_find  # noqa: PLC0415
    pool, words = _recall_pool(host), xl_recall_find.talk(query, before, _recall_now(host))
    names, seen, hush = list(_recall_names(host, query)), sorted(map(str, seen)), sorted(map(str, hush or ()))
    mark = hashlib.sha256(repr((words, names, seen, hush)).encode("utf-8", "replace"))
    for memory in pool:
        mark.update(repr((memory.get("id"), memory.get("path"), memory.get("content"))).encode("utf-8", "replace"))
    return Asked(pool, words, names, seen, hush, mark.hexdigest())


def _recall_search(host, asked, think, trace):
    """真的去找：回這輪要帶的記憶。先跑和等完才跑的都走這裡。"""
    import xl_recall_find  # noqa: PLC0415
    source, sem = _archive_source(host), getattr(host, "recall_sem", None)

    def ready(items):
        sem.ready(items, source, pool_fn=lambda: _recall_pool(host))
    start = time.perf_counter()
    picked = xl_recall_find.find(asked.pool, asked.words, sem, think, seen=asked.seen, hush=asked.hush, names=asked.names,
                                 trace=trace, prepare=ready)
    if trace:
        trace["ms"] = round((time.perf_counter() - start) * 1000)
    return picked


def _recall_lead(host, query, seen=(), hush=(), before=(), item=None):
    """回 (文字, [這次帶的 id])。before＝他這句之前的幾句。設定關、沒資料、壞掉回 ("", [])，都不擋聊天。只給他輪次（呼叫端判斷）。
    item＝他的哪一則：等他講完時先跑過、而且拿去找的東西一模一樣，就用那次的（xl_recall_early）。"""
    try:
        if str(host.cfg("ob_recall")) != "on":
            return "", []
        began, start = time.time(), time.perf_counter()
        asked, trace = _recall_ask(host, query, seen, hush, before), {}
        early = getattr(host, "early", None) if item is not None else None
        job = early.result(item, asked.key) if early is not None else None
        if job is not None:  # 記憶用這一刻讀到的那份（附的「幾天沒動靜」才對）
            now_has = {(str(m.get("id")), m.get("content")): m for m in asked.pool}
            picked = [now_has[(str(m.get("id")), m.get("content"))] for m in job.picked]
            trace, began, ended = {**job.trace, "early": "used"}, job.began, job.ended
        else:
            picked = _recall_search(host, asked, getattr(host, "recall_think", None), trace)
            ended = time.time()
        held = time.perf_counter() - start
        if trace:
            trace["held_ms"] = round(held * 1000)
        _recall_trace(host, trace)
        if item is not None:
            host.recall_timed(item, recall_from=began, recall_to=ended, recall_held=round(held, 3), early=trace.get("early", "none"))
    except Exception as exc:  # noqa: BLE001
        LOG.warning("xl_host: recall skipped (%s)", type(exc).__name__)
        return "", []
    groups, ids = {RECALL_ME: [], RECALL_US: [], RECALL_HIM: []}, []
    now = _recall_now(host)
    for memory in picked:
        content = " ".join(str(memory.get("content") or "").split())
        content = content if len(content) <= RECALL_LINE else content[:RECALL_LINE] + "…"
        line = "・" + content.replace("【我自己的事】", "", 1).strip() + _fixed_note(memory) + _quiet_note(memory, now)
        if memory.get("line"):  # xl_bond 的照【我們】【他】的寫法（已經有幾天前、是不是兩人確認過）
            line = " ".join(memory["line"].split())
            line = line if len(line) <= RECALL_LINE else line[:RECALL_LINE] + "…"
        path = str(memory.get("path") or "")
        title = RECALL_ME if path.startswith(SELF_PATH) else RECALL_US if path == "bond/us" else RECALL_HIM
        if len(_recall_render({**groups, title: groups[title] + [line]})) > RECALL_CHARS:
            break
        groups[title].append(line)
        ids.append(str(memory.get("id")))
    return (_recall_render(groups), ids) if ids else ("", [])


def _me_now(host, now):
    """現在的我：和醒來、滑社群同一份，緊接在他這句前面。壞掉回空字串，不擋聊天。"""
    import her_now  # noqa: PLC0415
    try:
        return her_now.block(getattr(host, "db", None), _principal(host), now)
    except Exception as exc:  # noqa: BLE001
        LOG.warning("xl_host: me now skipped (%s)", type(exc).__name__)
        return ""


def _hint_lead(item, text, extra=""):
    """只有他的會話帶；沒有就照原文。
    extra：舊參數；交辦狀態改放【剛說過】（_reach_lead 的 done），這裡不再帶。"""
    hint = "\n".join(x for x in (str(item.get("hint") or "").strip(), str(extra or "").strip()) if x)
    if not hint:
        return text
    import xl_scene  # noqa: PLC0415 - 【現場】的標題和舊路徑的離線生成共用一份
    return f"{xl_scene.HEADS['system']}\n{hint}\n\n{text}"


# 她醒來最後寫的字有時像在對他說：他回來的第一句附上這個事實，她才不會當成已經講過
WAKE_UNSENT = "「{}」這段是你剛才自己醒來時寫的，沒有傳出去，他沒看過；他看得到的只有你用 say_to_him 傳給他的。"


# 做到一半寫的字會當場送出（_say_now）。只在會話開頭說一次的話，聊了一百多行她又照自己想事情的習慣寫成英文，所以每一則都帶
MIDWAY = "我叫工具前後寫的字，每一段都當場變成訊息傳給他，和平常傳給他的中文訊息一樣；我心裡想的他看不到。"


def resend_id(request_id, tag="r1") -> str:
    """長輸入擋下後重送用的大腦 request_id（DSH 上限 128 字；回給誰照原本的 request_id）。"""
    return f"{str(request_id)[:124]}-{tag}"


# 官方「handling stop reasons」：空的回覆原樣重送沒有用，要多一則訊息請它接著說
EMPTY_NOTE = ("（系統訊息，不是他說的話：他上面那則，你的回覆是空的，他什麼都沒收到。前面已經做完的不用重做，"
              "現在直接回他。本來就不想說話的話寫 [SILENT]。）")
# 說了一句就去做事，做完一個字都沒寫：他只收到前面那句
REST_NOTE = ("（系統訊息，不是他說的話：你叫完工具之後沒有再寫字。他收到的最後一段是你叫工具前寫的「{last}」。"
             "還有要跟他說的現在直接說，那段不用再說一次；沒有就寫 [SILENT]。）")
NOTE_TAGS = ("h1", "h2")  # 換代前請她寫便條的那一輪（h1＝舊會話、h2＝臨時會話）


def is_note_turn(turn) -> bool:
    """這次大腦呼叫是不是「寫便條給接手的自己」那一輪（評測、測試分開算用）。"""
    return str((turn or {}).get("request_id") or "").endswith(tuple(f"-{tag}" for tag in NOTE_TAGS))


def units(text) -> int:
    """Discord／LINE 算長度用 UTF-16 單位（emoji 這類字算 2），和舊 bridge 一樣。"""
    return len(str(text).encode("utf-16-le")) // 2


def _head(part, cap):
    """最長、不超過 cap 個 UTF-16 單位的開頭（照字切，不會切壞 emoji）。"""
    used = 0
    for index, ch in enumerate(part):
        used += 2 if ord(ch) > 0xFFFF else 1
        if used > cap:
            return part[:max(1, index)]
    return part


def _cut_long(part, cap):
    """太長的一則 →（這一則, 剩下的）：在段落、句尾、逗號、空白切（transport._split_point，IG、LINE 長回答同一套），
    不從數字、英文字、網址中間切；整段真的沒有地方可切才照上限硬切。只少掉切口上的空白和換行。"""
    import transport  # noqa: PLC0415
    head = _head(part, cap)
    at = transport._split_point(head)  # noqa: SLF001
    if at <= 0:
        at = max((m.end() for m in SOFT_BREAK.finditer(head, len(head) // 2)), default=len(head))
    closing = CLOSING.match(head, at)
    at = closing.end() if closing else at  # 「……。」的下引號跟著前一則
    at = transport._outside_url(part, at)  # noqa: SLF001
    if 0 < at < len(part) and HALF_WORD.match(part, at - 1):
        word = at - 1
        while word and HALF_WORD.match(part, word - 1):
            word -= 1
        at = word or at
    return part[:at].rstrip(), CUT_GAP.sub("", part[at:])


SOFT_BREAK = re.compile(r"[，、：；]|\s")
CLOSING = re.compile(r"[」』）)”\"]+")
HALF_WORD = re.compile(r"[!-~](?=[!-~])")  # 兩個連著的半形字：同一個數字、英文字、路徑或網址
CUT_GAP = re.compile(r"\A(?:[^\S\n]*\n+|\s+)")  # 換行後面的縮排留著（程式碼）


def plan_bubbles(text, *, db=None, sender=None, max_parts=BUBBLE_FUSE, max_chars=2000) -> list:
    """大腦的回覆怎麼拆泡泡，和舊路徑同一套（line_deliver，設定頁「📨 送達」的
    chat_split／chat_split_mode／chat_parts）：她自己用空行分（self，分幾個由她決定，chat_parts 不管她）或照句子切（sentence，程式切的最多 chat_parts 個）；
    有網址、程式碼、來源標記的不拆。max_parts 只是失控保險（BUBBLE_FUSE）；每個不超過 max_chars（不丟字）。
    讀不到設定（測試入口沒有 DB）就照 self。"""
    import line_deliver  # noqa: PLC0415
    text = str(text or "").strip()
    if not text:
        return []
    try:
        split = line_deliver.setting(db, sender, "chat_split") == "on"
        mode = line_deliver.setting(db, sender, "chat_split_mode")
        parts = int(line_deliver.setting(db, sender, "chat_parts"))
    except Exception:  # noqa: BLE001 - 設定壞了照預設拆，不擋回覆
        split, mode, parts = True, "self", int(max_parts)
    if not split:
        pieces = [text]
    elif mode == "sentence":
        pieces = line_deliver.chat_bubbles(text, max(1, min(parts, int(max_parts))))
    else:
        pieces = line_deliver.self_bubbles(text, max_parts, limit=int(max_parts))
    out = []
    for piece in pieces:
        out += split_bubbles(piece, max_parts=1, max_chars=max_chars)  # 每一個只切太長的，不再照空行拆
    return out


def _cut_code(part, cap):
    """同 _cut_long；切在程式碼中間時，這一則補上收尾、下一則用同一種語言重新開頭，兩則都還是程式碼。"""
    head, rest = _cut_long(part, cap - 4)  # 留位置給收尾的「換行＋```」
    fences = [line.strip() for line in head.splitlines() if line.lstrip().startswith("```")]
    if len(fences) % 2 == 0 or len(fences[-1]) > 40 or fences[-1].count("```") > 1:
        return head, rest
    if rest.lstrip().startswith("```"):  # 剛好切在收尾前面
        return head + "\n```", rest.lstrip()[3:].strip()
    return head + "\n```", fences[-1] + "\n" + rest


def _blank_parts(text) -> list:
    """照空行分段；``` 圍起來的程式碼裡面的空行不算，縮排原樣留著。"""
    parts, now, fenced = [], [], False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        if line.strip() or fenced:
            now.append(line)
        elif now:
            parts.append("\n".join(now).strip())
            now = []
    parts.append("\n".join(now).strip())
    return [part for part in parts if part]


def split_bubbles(text, *, max_parts=BUBBLE_FUSE, max_chars=2000) -> list:
    """一則回覆 → 泡泡：照空行切；太多就把後面的併進最後一個；太長就再切（_cut_long，不丟字）。
    測試入口、行為規格用；正式送出走 plan_bubbles（和舊路徑同一套拆法）。"""
    max_parts = max(1, int(max_parts))
    text = str(text or "").strip()
    parts = _blank_parts(text) if max_parts > 1 else [text] if text else []  # 只有一則就原樣，不拆了再接（縮排會不見）
    if not parts:
        return []
    if len(parts) > max_parts:
        parts = parts[:max_parts - 1] + ["\n\n".join(parts[max_parts - 1:])]
    out = []
    for part in parts:
        while units(part) > max_chars:
            head, part = _cut_code(part, max_chars) if "```" in part else _cut_long(part, max_chars)
            if head:
                out.append(head)
        if part:
            out.append(part)
    return out


def check_bubbles(bubbles, channel="discord", *, max_parts=BUBBLE_FUSE) -> list:
    """驗格式；回傳問題清單（空＝通過）。測試入口、/test-inbound、行為規格共用。"""
    problems = []
    if not bubbles:
        return ["沒有任何泡泡"]
    if len(bubbles) > max_parts:
        problems.append(f"泡泡太多（{len(bubbles)} > {max_parts}）")
    cap = CHANNEL_MAX_CHARS.get(channel, 2000)
    for index, bubble in enumerate(bubbles):
        if not isinstance(bubble, str) or not bubble.strip():
            problems.append(f"第 {index + 1} 個泡泡是空的")
            continue
        if units(bubble) > cap:
            problems.append(f"第 {index + 1} 個泡泡超過 {cap} 字")
        if INTERNAL_MARKS.search(bubble):
            problems.append(f"第 {index + 1} 個泡泡有內部記號")
        if SECRET_LIKE.search(bubble):
            problems.append(f"第 {index + 1} 個泡泡像有金鑰")
        simp = [ch for ch in bubble if ch in SIMPLIFIED]
        if len(simp) >= 2:
            problems.append(f"第 {index + 1} 個泡泡有簡體字（{''.join(simp[:5])}）")
    return problems


def _clip_snapshot(value, depth=0):
    """心跳快照：陣列截 30 筆、字串截 300 字、最多 4 層（抄 host.js 的心跳截斷）。"""
    if depth > 4:
        return None
    if isinstance(value, dict):
        return {str(k)[:60]: _clip_snapshot(v, depth + 1) for k, v in list(value.items())[:HEARTBEAT_LIST_CAP]}
    if isinstance(value, (list, tuple)):
        return [_clip_snapshot(v, depth + 1) for v in list(value)[:HEARTBEAT_LIST_CAP]]
    if isinstance(value, str):
        return value[:HEARTBEAT_TEXT_CAP]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:HEARTBEAT_TEXT_CAP]


def _attachment_note(item, owner):
    """附件在提示裡怎麼寫：他的會話帶本機路徑（大腦用檔案工具自己讀）；受限會話只寫檔名。"""
    name = str(item.get("name") or "附件")[:60]
    path = item.get("path")
    if owner and isinstance(path, str) and path:
        return f"{name}（{str(item.get('mime') or '檔案')[:40]}，本機 {path[:300]}）"
    return name


def owner_ids_from_db(db) -> list:
    """他在各入口的平台 id：transports 表的 Discord 身分＋owners 表（LINE）。讀不到回空清單。"""
    ids = []
    for sql in ("SELECT address FROM transports WHERE channel='discord'", "SELECT sender FROM owners"):
        try:
            ids += [str(row[0]) for row in db.execute(sql).fetchall() if row[0]]
        except sqlite3.Error:
            continue
    return list(dict.fromkeys(ids))


# ---------- 大腦 ----------
class EchoBrain:
    """假大腦（測試、測試入口 --fake 用）：回「收到：…」。delay 秒數可以模擬慢；fn 可以自訂回覆。"""

    def __init__(self, delay=0.0, fn=None):
        self.delay, self.fn, self.calls = delay, fn, []
        self._lock = threading.Lock()

    def run(self, turn):
        with self._lock:
            self.calls.append(dict(turn))
        if self.delay:
            time.sleep(self.delay)
        text = self.fn(turn) if self.fn else f"收到：{turn['prompt']}"
        return {"ok": True, "text": text, "usage": {}, "model": "echo"}


def _no_answer(exc) -> bool:
    """送出去了、但沒等到回應（逾時、對方中途斷線）：DSH 那邊可能還在跑。連不上（拒絕連線）不算。"""
    reason = getattr(exc, "reason", None)
    names = {type(exc).__name__, type(reason).__name__ if reason is not None else ""}
    return bool(names & {"TimeoutError", "timeout", "RemoteDisconnected", "IncompleteRead", "ConnectionResetError",
                         "ConnectionAbortedError"}) or "timed out" in str(exc)


class ArchiveUsageSink:
    """xl-host 共用封存庫的 usage／meta 帳，同時作為 dsh.report_usage 的 sink 與月花費上限 target。

    記用量不能卡住回話。以前封存庫被別的連線鎖住時，每次 INSERT 等 5 秒、
    鎖住的錯誤又被當成「欄位不存在」換格式重試三次，最多卡 17.9 秒（回話跟著晚）。現在：
    - 寫入用自己的連線，回話路徑上不等鎖（WRITE_BUSY_MS＝0：鎖住立刻失敗，實測約 0.03 秒），放進排隊就回去回話；
      Windows 上 SQLite 的 busy 等待會睡過頭（實測 timeout 0.02 秒要 0.27 秒、0.2 秒要 0.66 秒），所以前景不設等待；
    - 只有「欄位不存在」才換舊格式（line_usage.insert_usage），鎖住不重試；
    - 背景執行緒照退避（2→30 秒）把排隊的補寫進去（補寫時才等鎖 DRAIN_BUSY_MS＝1 秒）；close() 時盡量寫完，
      寫不完的筆數記 log。
    抄誰：SQLite 官方 busy_timeout（短逾時）＋標準庫 queue／threading 的 outbox 補寫（transactional outbox 做法）。
    沒用 persist-queue／diskcache：要另外裝套件，而且排隊只是幾秒到幾十秒的暫存，用量本身最後就寫進同一個 SQLite。

"""

    WRITE_BUSY_MS = 0
    DRAIN_BUSY_MS = 1000
    QUEUE_MAX = 1000
    RETRY_MIN, RETRY_MAX = 2.0, 30.0
    CLOSE_WAIT = 3.0

    def __init__(self, source):
        if isinstance(source, sqlite3.Connection):
            self.db = source
            self._wdb = source
            self._owned = False
        else:
            path = Path(source)
            path.parent.mkdir(parents=True, exist_ok=True)
            self.db = xl_sqlite.connect(str(path), timeout=5)  # 讀帳（花費閘門）照舊可以等
            self._owned = True
            try:
                self.db.execute("PRAGMA busy_timeout=5000")
            except sqlite3.Error:
                pass
            self._wdb = None
        with self.db:
            self.db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            self.db.execute("CREATE TABLE IF NOT EXISTS usage (ts INTEGER NOT NULL, model TEXT NOT NULL, "
                            "prompt INTEGER NOT NULL, cached INTEGER NOT NULL, completion INTEGER NOT NULL)")
            self.db.execute("CREATE INDEX IF NOT EXISTS usage_ts ON usage(ts)")
            usage_cols = {row[1] for row in self.db.execute("PRAGMA table_info(usage)").fetchall()}
            for col, spec in (("purpose", "TEXT NOT NULL DEFAULT ''"),
                              ("cached_known", "INTEGER NOT NULL DEFAULT 1"),
                              ("cache_write", "INTEGER NOT NULL DEFAULT 0"),
                              ("task", "TEXT NOT NULL DEFAULT ''"),
                              ("steps", "TEXT NOT NULL DEFAULT ''")):  # 每步明細
                if col not in usage_cols:
                    self.db.execute(f"ALTER TABLE usage ADD COLUMN {col} {spec}")
        if self._wdb is None:  # 寫入專用連線：短逾時，鎖住就排隊（不拖住回話）
            self._wdb = xl_sqlite.connect(str(path), timeout=self.WRITE_BUSY_MS / 1000)
            try:
                self._wdb.execute(f"PRAGMA busy_timeout={int(self.WRITE_BUSY_MS)}")
            except sqlite3.Error:
                pass
        self._pending = collections.deque()
        self._wlock = threading.Lock()
        self._wake = threading.Event()
        self._state = threading.Lock()  # 排隊／背景執行緒開關
        self._closing = False
        self._worker = None
        self.dropped = 0
        self.queued = 0

    def record_usage(self, model, usage, now=None, purpose="", task=""):
        if not isinstance(usage, dict) or (
                usage.get("incomplete") is True and not usage.get("prompt_tokens") and not usage.get("input_tokens")):
            return
        prompt = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
        details = usage.get("prompt_tokens_details")
        raw_cached = None
        for cand in (details.get("cached_tokens") if isinstance(details, dict) else None,
                     usage.get("prompt_cache_hit_tokens"), usage.get("cache_read_input_tokens")):
            if cand is not None:
                raw_cached = cand
                break
        cached_known = 1 if raw_cached is not None else 0
        cached = int(raw_cached or 0)
        completion = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
        if not prompt and not completion:
            return
        try:
            writes = max(0, int(usage.get("cache_creation_input_tokens") or 0))
        except (TypeError, ValueError):
            writes = 0
        row = (int(now or time.time()), str(model or ""), prompt, min(cached, prompt), completion,
               str(purpose or "")[:20], cached_known, writes, str(task or "")[:20], line_usage.steps_text(usage))
        self.put(row)

    def put(self, row):
        """寫一列（用量，或 xl_times.Row），不等鎖。"""
        # 前面還有排隊的、或另一條正在寫：直接排隊，不等
        if self._pending or not self._wlock.acquire(timeout=0.05):
            self._enqueue(row)
            return
        try:
            self._insert(row)
        except sqlite3.OperationalError as exc:
            if not line_usage.busy_error(exc):
                raise
            self._enqueue(row)
        finally:
            self._wlock.release()

    def _insert(self, row):
        with self._wdb:
            if isinstance(row, xl_times.Row):
                xl_times.write(self._wdb, row)
            else:
                line_usage.insert_usage(self._wdb, row)

    def _enqueue(self, row):
        if self._closing:
            self.dropped += 1
            LOG.warning("usage row dropped: sink closing")
            return
        if len(self._pending) >= self.QUEUE_MAX:
            self._pending.popleft()
            self.dropped += 1
            LOG.warning("usage queue full; oldest row dropped (dropped=%d)", self.dropped)
        with self._state:
            self._pending.append(row)
            self.queued += 1
            if self._worker is None:
                self._worker = threading.Thread(target=self._drain_loop, name="usage-sink-retry", daemon=True)
                self._worker.start()
        LOG.info("usage write deferred (archive busy); pending=%d", len(self._pending))

    def _busy(self, ms):
        """只調自己開的寫入連線（呼叫端給的連線不動）。"""
        if self._owned:
            try:
                self._wdb.execute(f"PRAGMA busy_timeout={int(ms)}")
            except sqlite3.Error:
                pass

    def _drain_once(self):
        """把排隊的一筆一筆寫進去；鎖住就停（回 False），全部寫完回 True。補寫不在回話路徑上，可以等鎖。"""
        with self._wlock:
            self._busy(self.DRAIN_BUSY_MS)
            try:
                return self._drain_locked()
            finally:
                self._busy(self.WRITE_BUSY_MS)

    def _drain_locked(self):
        while self._pending:
            row = self._pending[0]
            try:
                self._insert(row)
            except sqlite3.OperationalError as exc:
                if line_usage.busy_error(exc):
                    return False
                LOG.warning("usage row dropped (%s: %s)", type(exc).__name__, str(exc)[:120])
                self.dropped += 1
            except sqlite3.Error as exc:
                LOG.warning("usage row dropped (%s: %s)", type(exc).__name__, str(exc)[:120])
                self.dropped += 1
            self._pending.popleft()
        return True

    def _drain_loop(self):
        delay = self.RETRY_MIN
        while True:
            self._wake.wait(delay)
            self._wake.clear()
            done = self._drain_once()
            with self._state:
                if (done and not self._pending) or self._closing:
                    self._worker = None  # 寫完就收掉；下次排隊再開（和 _enqueue 同一把鎖，不會漏）
                    return
            delay = self.RETRY_MIN if done else min(self.RETRY_MAX, delay * 2)

    def flush(self, deadline=None):
        """盡量把排隊的寫完（測試、關閉用）；回還剩幾筆。"""
        stop = time.monotonic() + (self.CLOSE_WAIT if deadline is None else deadline)
        while self._pending and time.monotonic() < stop:
            if self._drain_once():
                break
            time.sleep(0.05)
        return len(self._pending)

    def close(self):
        left = self.flush()
        self._closing = True
        self._wake.set()
        if left:
            self.dropped += left
            LOG.warning("usage sink closed with %d unwritten rows", left)
            self._pending.clear()
        if self._owned:
            for conn in (self._wdb, self.db):
                try:
                    conn.close()
                except sqlite3.Error:
                    pass


def brain_author(author) -> str:
    """送給 DSH 的 author 只有兩種。不是他（other、mixed＝夾著別人的話、unknown＝認不出）
    一律報 other，DSH 服務會換成受限 profile（沒有 shell／檔案／上網／桌面，讀不到金鑰檔）。
    以前 mixed／unknown 照原樣送，DSH 只對 other 換受限，結果拿到 main 的全部工具。"""
    return "owner" if author == "owner" else "other"


WAKE_TIMEOUT = 1830


class DshTaskBrain:
    """真大腦：叫 DSH 服務的 /task 一個大腦路徑（profile＋request_id＋author）。
    連線權杖由 dsh.read_pipe_token() 在執行時讀（這支程式不印、不存）。"""

    def __init__(self, url="http://127.0.0.1:18792", profile="main", token=None, timeout=630):
        # 比服務自己的每輪上限（dsh_service.OB_TURN_MAX_SECONDS 600 秒）久一點：讓服務先停下來、回報做過什麼；
        # 不然兩邊同時到，這裡只知道「沒等到回應」
        self.url, self.profile, self.timeout, self._token = url.rstrip("/"), profile, timeout, token

    def _auth(self):
        if self._token:
            return self._token
        import dsh  # noqa: PLC0415
        return dsh.read_pipe_token()

    def run(self, turn):
        import dsh  # noqa: PLC0415
        profile = turn.get("profile") or self.profile  # 閒時醒來走 idle profile（同一個大腦服務）
        blocked = dsh.cap_check(self.url, turn.get("prompt"), None, profile)
        if blocked:
            return {"ok": False, "error": blocked, "error_class": "cap", "capped": True}
        body = {"prompt": turn["prompt"], "session_id": turn["session_id"], "profile": profile,
                "request_id": turn["request_id"], "author": brain_author(turn.get("author")),
                **({"round": turn["round"]} if turn.get("round") else {}),
                **({"images": turn["images"]} if turn.get("images") else {}),
                **dsh.brain_fields(profile)}
        token = self._auth()
        if not token:
            return {"ok": False, "error": "no_token"}
        request = urllib.request.Request(self.url + "/task", data=json.dumps(body).encode("utf-8"), method="POST",
                                         headers={"Content-Type": "application/json",
                                                  "Authorization": f"Bearer {token}"})
        # 她自己醒來那一輪可以跑比較久（dsh_service.OB_WAKE_MAX_SECONDS 1800 秒），一樣多等 30 秒
        timeout = max(self.timeout, WAKE_TIMEOUT) if turn.get("round") == "wake" else self.timeout
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                code, payload = response.status, json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as exc:
            code = exc.code
            try:
                payload = json.loads(exc.read() or b"{}")
            except ValueError:
                payload = {}
        except (OSError, ValueError) as exc:
            # 逾時／連線中斷＝電腦那邊可能還在跑（xl_work 記 pending），不是確定失敗
            return {"ok": False, "error": f"connect: {type(exc).__name__}",
                    "error_class": "no_answer" if _no_answer(exc) else "down"}
        if isinstance(payload, dict) and isinstance(payload.get("model"), str) and payload["model"]:
            dsh._LAST_MODEL[(self.url, profile or "")] = payload["model"]
        if code == 409 and payload.get("reason") in ("busy", "starting"):
            return {"ok": False, "busy": True, "error": payload.get("reason")}
        if code == 410:  # 這個會話之前被中斷過：換代再試（xl_rotate 觸發 4）
            return {"ok": False, "rotate": True, "error": "session_aborted"}
        if code != 200 or not payload.get("ok"):
            return {"ok": False, "error": str(payload.get("error") or code)[:300],
                    # 服務沒有這個 profile（backup＝沒存 DeepSeek 金鑰）、動過幾次工具、對方要我們等多久
                    "no_profile": code == 400 and str(payload.get("error") or "").startswith("unknown profile"),
                    "tool_calls": payload.get("tool_calls") or 0, "retry_after": payload.get("retry_after"),
                    "usage": payload.get("usage") or {}, "model": payload.get("model"),
                    "aborted": bool(payload.get("aborted")), "tools_called": payload.get("tools_called") or [],
                    "error_class": str(payload.get("error_class") or ""),  # 交辦狀態要分 limit／timeout
                    # 長輸入守門擋下（dsh_service 的 long_input 欄位）照原樣往上傳，不比對錯誤字串
                    "long_input": bool(payload.get("long_input")),
                    **_work_fields(payload)}
        return {"ok": True, "text": payload.get("text") or "", "usage": payload.get("usage") or {},
                "model": payload.get("model"), "duplicate": bool(payload.get("duplicate")),
                "first_at": payload.get("first_at"), "word_at": payload.get("word_at"),
                "tool_calls": payload.get("tool_calls") or 0, "finish": str(payload.get("finishReason") or "")[:40],
                "tools_called": payload.get("tools_called") or [], "gave_way": bool(payload.get("gave_way")),
                "gave_why": str(payload.get("gave_why") or ""),
                "said": [str(x) for x in payload.get("said") or () if str(x or "").strip()],
                **({"text_midway": True} if payload.get("text_midway") else {}),
                **({"images": payload["images"]} if payload.get("images") else {}), **_work_fields(payload)}

    def progress(self, turn):
        """正在跑的這一輪做到哪：{"tools", "helpers"}；問不到回 {}。"""
        return self.turn_state(turn, progress=True)

    def stop_helper(self, turn, helper):
        """停掉她派出去的一個分身。停到了回 {"name"}，不在或已經做完回 None。"""
        got = self.turn_state(turn, stop_helper=str(helper))
        return {"name": str(got.get("name") or "")} if got.get("stopped") else None

    def turn_state(self, turn, *, after=0, give_way=False, now=False, wait=8.0, **more):
        """正在跑的這一輪：她中途說了什麼（第 after 句之後的）；give_way＝他又傳話了，請她停在乾淨的地方。問不到回 {}。"""
        token = self._auth()
        if not token:
            return {}
        body = {"profile": turn.get("profile") or self.profile, "request_id": turn["request_id"], "after": int(after),
                "give_way": bool(give_way), "now": bool(now), "wait": float(wait), **more}
        request = urllib.request.Request(self.url + "/turn", data=json.dumps(body).encode("utf-8"), method="POST",
                                         headers={"Content-Type": "application/json",
                                                  "Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(request, timeout=3) as response:
                payload = json.loads(response.read() or b"{}")
        except (OSError, ValueError):  # 這一秒問不到：下一秒再問
            return {}
        return payload if isinstance(payload, dict) else {}


def _full_text(result) -> str:
    """這一輪她說的全部：做事中間說的＋最後那段（原話紀錄記的是這個）。"""
    return str((result or {}).get("full_text") or (result or {}).get("text") or "")


def _did(result) -> dict:
    """先停下來的那件到現在做過什麼：接著做、取消、出錯時都要算在裡面（不然會被當成還沒動手）。"""
    return {"tools_called": list(result.get("tools_called") or ()), "tool_calls": int(result.get("tool_calls") or 0),
            "trace": list(result.get("trace") or ())[:xl_work.TRACE_FULL]}


def _with_did(did, result) -> dict:
    if not did:
        return result
    now = _did(result)
    return {**result, "tools_called": [*did["tools_called"], *now["tools_called"]],
            "tool_calls": did["tool_calls"] + now["tool_calls"],
            "trace": [*did["trace"], *now["trace"]][:xl_work.TRACE_FULL]}


def _work_fields(payload) -> dict:
    """/task 回的工具紀錄（trace）和單步上下文最大值（context_peak）原樣往上傳（換代判斷、交接便條用）。"""
    out = {}
    trace = payload.get("trace")
    if isinstance(trace, list):
        out["trace"] = [t for t in trace if isinstance(t, dict)][:40]
    peak = payload.get("context_peak")
    if isinstance(peak, int) and not isinstance(peak, bool) and peak > 0:
        out["context_peak"] = peak
    return out


def _no_wakes(rows, woke):
    """換代時不抄她自己醒來寫的，只數有幾次（同一次在 rows 和 woke 各有一份，算一次）。回 (rows, 幾次)。
    抄的話，她會照著同一個句型再寫一次，每次醒來都差不多。"""
    mine = {row.src.removeprefix(f"{REQUEST_PREFIX}idle-") for row in rows if row.role == "wake"}
    return [r for r in rows if r.role != "wake"], len(mine | {row.src.removeprefix("wake:") for row in woke})


class _Hashed(set):
    """只放那一行的雜湊，不放原文；xl_notes 照一般的 set 用。
    lists：這段對話上次說的名單（{哪一份: [名字]}，xl_notes.take_ways）；要說得出少了哪個，所以放名字。"""

    def __init__(self):
        super().__init__()
        self.lists = {}

    @staticmethod
    def key(line):
        return hashlib.blake2b(str(line).encode("utf-8"), digest_size=12).hexdigest()

    def __contains__(self, line):
        return super().__contains__(self.key(line))

    def add(self, line):
        super().add(self.key(line))

    def update(self, lines):
        super().update(self.key(line) for line in lines)


class SaidLines:
    """哪個會話已經跟她說過哪幾行附註。存在 xl_said（會話、雜湊、時間），重開後不重講；
    會話放在哪裡（where）是一列 line='@'＋文字；上次說的名單是 line='='＋哪一份：名字、名字。db＝None 或寫不進去就只在記憶體。最多留 EVIDENCE_SESSIONS 個會話。"""

    def __init__(self, db):
        self.db, self.live = db, collections.OrderedDict()
        if db is None:
            return
        try:
            with db:
                db.execute("CREATE TABLE IF NOT EXISTS xl_said (session TEXT NOT NULL, line TEXT NOT NULL, at REAL NOT NULL, "
                           "PRIMARY KEY (session, line))")
            for session, line in db.execute("SELECT session, line FROM xl_said ORDER BY at").fetchall():
                entry = self.live.setdefault(session, {"lines": _Hashed(), "where": ""})
                self.live.move_to_end(session)
                if line.startswith("@"):
                    entry["where"] = line[1:]
                elif line.startswith("="):
                    name, _, names = line[1:].partition("：")
                    entry["lines"].lists[name] = names.split("、")
                else:
                    set.add(entry["lines"], line)
        except sqlite3.Error as exc:
            LOG.warning("xl_said not ready (%s)", type(exc).__name__)
            self.db = None

    def get(self, session):
        """(說過的行的複本, where, 是不是第一次)"""
        entry = self.live.get(session)
        lines = _Hashed()
        if entry:
            set.update(lines, entry["lines"])
            lines.lists = dict(entry["lines"].lists)
        return lines, entry["where"] if entry else "", entry is None

    def put(self, session, lines, where, now):
        before = self.live.get(session) or {"lines": _Hashed(), "where": ""}
        self.live[session] = {"lines": lines, "where": where}
        self.live.move_to_end(session)
        old = [self.live.popitem(last=False)[0] for _ in range(max(0, len(self.live) - EVIDENCE_SESSIONS))]
        new = [(session, line, now) for line in set(lines) - set(before["lines"])]
        with self._writing() as db:
            if db is not None:
                if where != before["where"]:
                    db.execute("DELETE FROM xl_said WHERE session=? AND line LIKE '@%'", (session,))
                    new.append((session, "@" + where, now))
                if lines.lists != before["lines"].lists:
                    db.execute("DELETE FROM xl_said WHERE session=? AND line LIKE '=%'", (session,))
                    new += [(session, f"={name}：{'、'.join(names)}", now) for name, names in lines.lists.items()]
                db.executemany("INSERT OR REPLACE INTO xl_said VALUES (?, ?, ?)", new)
                db.executemany("DELETE FROM xl_said WHERE session=?", [(x,) for x in old])

    def drop(self, session):
        """換新對話、引擎把前面濃縮過：說過的可能不在了，下一則重新說一次。"""
        if self.live.pop(session, None) is not None:
            with self._writing() as db:
                if db is not None:
                    db.execute("DELETE FROM xl_said WHERE session=?", (session,))

    @contextlib.contextmanager
    def _writing(self):
        if self.db is None:
            yield None
            return
        try:
            with xl_sqlite.hold(self.db), self.db:
                yield self.db
        except sqlite3.Error as exc:
            LOG.warning("xl_said write skipped (%s)", type(exc).__name__)


class Carried:
    """哪個會話已經帶過什麼：她的生活索引（own）、她主動傳過的話到幾點（reach）、想起的記憶編號（recall）、做事用得到的說明（how）、
    換備援的原因（backup）。只存雜湊、時間、編號，不存內容。存在 xl_carried，重開後不重帶；db＝None 或寫不進去就只在記憶體。"""

    def __init__(self, db):
        self.db, self.live = db, collections.OrderedDict()
        if db is None:
            return
        try:
            with db:
                db.execute("CREATE TABLE IF NOT EXISTS xl_carried (session TEXT NOT NULL, what TEXT NOT NULL, value TEXT NOT NULL, "
                           "at REAL NOT NULL, PRIMARY KEY (session, what, value))")
            for session, what, value in db.execute("SELECT session, what, value FROM xl_carried ORDER BY at, rowid").fetchall():
                self._keep(session, what, value)
        except sqlite3.Error as exc:
            LOG.warning("xl_carried not ready (%s)", type(exc).__name__)
            self.db = None

    def _keep(self, session, what, value):
        self.live.setdefault(session, {}).setdefault(what, {})[value] = True
        self.live.move_to_end(session)

    def all(self, session, what):
        return list(self.live.get(session, {}).get(what, ()))

    def last(self, session, what, default=""):
        return (self.all(session, what) or [default])[-1]

    def put(self, session, what, values, now, *, only=False):
        """only：這一格只留最新的一個（索引、時間）。"""
        values = [str(v) for v in values]
        if not values or (only and self.all(session, what) == values):
            return
        if only and session in self.live:
            self.live[session].pop(what, None)
        for value in values:
            self._keep(session, what, value)
        old = [self.live.popitem(last=False)[0] for _ in range(max(0, len(self.live) - SEEN_CAP))]
        if self.db is None:
            return
        try:
            with xl_sqlite.hold(self.db), self.db:
                if only:
                    self.db.execute("DELETE FROM xl_carried WHERE session=? AND what=?", (session, what))
                self.db.executemany("INSERT OR REPLACE INTO xl_carried VALUES (?, ?, ?, ?)", [(session, what, v, now) for v in values])
                self.db.executemany("DELETE FROM xl_carried WHERE session=?", [(x,) for x in old])
        except sqlite3.Error as exc:
            LOG.warning("xl_carried write skipped (%s)", type(exc).__name__)

    def forget(self, what):
        for entry in self.live.values():
            entry.pop(what, None)
        if self.db is not None:
            try:
                with xl_sqlite.hold(self.db), self.db:
                    self.db.execute("DELETE FROM xl_carried WHERE what=?", (what,))
            except sqlite3.Error as exc:
                LOG.warning("xl_carried write skipped (%s)", type(exc).__name__)


# ---------- 主體 ----------
WAKE_QUEUE_WAIT = 300.0  # 醒來排在他的訊息後面，最多等幾秒
WAKE_BUSY = {"ok": False, "busy": True, "error": "busy"}


class QueueFull(Exception):
    pass


class Host:
    """收件、排隊叫大腦、回給表、送出帳。db 是 sqlite 連線（ob_outbox 在裡面）；None＝只在記憶體跑（測試用）。"""

    def __init__(self, brain, *, db=None, owner_ids=(), settings=None, clock=time.time, sender=None, prefix=None,
                 turn=None):
        self.brain, self.db, self.clock = brain, db, clock
        self.turn = turn  # 指令快速道、連發合併、取消、送出前清理；None＝都不做
        self.owner_ids = [str(x) for x in owner_ids if x]
        self.sender = sender if sender is not None else (self.owner_ids[0] if self.owner_ids else "owner")
        self._settings_override = dict(settings or {})
        self._carried = Carried(db)  # 這個會話已經帶過什麼（同一個會話不重帶，重開也記得）
        self.born = self.clock()  # 這之前的原話不在記憶體裡，換備援／換回來時從封存補
        self._kept_given = set()  # 已經從封存補過的會話底名
        self._preparer = None
        self._note_lock = threading.Lock()  # 便條一次只寫一張（背景先備好，和他那句進來時）
        self._base_item = {}  # 會話底名 → 上一則的 {author, channel}（背景請她寫便條時用）
        self._no_backup = False  # 上次要換時發現沒有備援（沒存 DeepSeek 金鑰）
        self._core_due = {}  # 會話底名 → 還沒成功帶到核心層的那一代會話 id（第一輪失敗就下一輪再帶）
        self._unsure = collections.OrderedDict()  # 送出去沒收到回報的那幾則原文（只在記憶體）：下一輪告訴她是哪幾句
        self._said_lines = SaidLines(db)  # 這個會話跟她說過的附註（xl_notes）
        # 送出前核對用的證據（只在記憶體）。核心、召回只在會話裡帶一次，之後幾輪她還記得，證據也要留著
        self._turn_evidence = collections.OrderedDict()  # request_id → 這輪的記憶段（核心、召回、她自己的、我們／他）
        self._core_text = collections.OrderedDict()  # 會話 id → 這一代帶過的核心層
        self._recall_texts = collections.OrderedDict()  # 會話 id → 最近幾次帶過的召回段
        self.recall_sem = None    # 找記憶的向量（xl_recall_sem.Semantic）；None＝沒有（main() 給）
        self.recall_think = None  # 她先想的那一次（xl_recall_think.Asker）；None＝不問，用本機的分數（main() 給）
        self.early = xl_recall_early.Early(self)  # 趁等他講完先找記憶
        self.times = None  # 每則訊息的分段時間（xl_times.Times）；None＝不記（main() 給一般的）
        self._pause_over = None  # 「這段先不要記」剛才從什麼時候到什麼時候開著：關掉後第一輪告訴她一次
        self.archive = None  # L2 核心的封存庫（連線或路徑）；None＝主 DB 旁邊的 line_archive.sqlite3
        self._lock = threading.RLock()  # 保護下面所有狀態和 db
        self._cond = threading.Condition(self._lock)
        self._brain_lock = threading.Lock()  # 大腦一次只跑一輪（DSH 同一 runtime 同時第二輪會回 busy）
        self._idle_lock = threading.Lock()  # 閒時醒來是另一個 profile（另一個 runtime），不跟聊天搶鎖
        self._lives = {}  # request_id → 這一則到現在中途已經說出口的話（回完或取消就清）
        self._held = {}   # request_id → 中途說的、要留到最後一起送的（有按鈕、有圖表、不是 Discord）
        self._no_tools = set()  # 會話底名：她上一則回他的話，那一輪一個工具都沒叫
        self._note_stopped = set()  # 會話底名：便條寫到一半他回來了，先停掉（下一句跟她說不用寫了）
        self._wake_job = None  # 等著輪到的那次醒來（他的訊息永遠排前面）
        self.waking_since = None  # 閒時醒來開始的時間；/health 的 waking 給 redeploy 判忙
        self.queue = collections.deque()
        self.reply_to = collections.OrderedDict()  # 回給表：request_id → 這一輪回給誰（不看最後是誰講話）
        self.seen = collections.OrderedDict()
        self.items = {}  # ob 鍵 → 泡泡（內容只在記憶體）
        self.overdue = collections.OrderedDict()  # ob 鍵 → 回報逾時的泡泡
        self.groups = collections.OrderedDict()  # request_id → [鍵…]（依序）
        self.own_carried = collections.OrderedDict()  # request_id → 這輪帶了哪些她的生活筆記
        self.acts = collections.OrderedDict()  # request_id → 她這輪選的桌寵動作（跟著第一個泡泡）
        self.voices = collections.OrderedDict()  # request_id → 她這輪要不要用語音回（xl_voice）
        self.places = collections.OrderedDict()  # request_id → 她這輪給的地方（xl_map）
        self.wholes = collections.OrderedDict()  # request_id → 拆泡泡之前的整段話（只有手機 App 用）
        self.pending_actions = collections.OrderedDict()  # request_id → 這輪列的〔待確認動作〕
        self.heartbeats = {}
        self.errors = collections.deque(maxlen=ERRORS_CAP)
        # 正在想的那一輪 request_id → 開始時間（/health 的 inflight）；
        # 快速道正在做的也算，同一則再轉發來時不當成已結束
        self.working = {}
        self.tasks = xl_tasks.Tasks(self)  # 他交代的事，排著和正在做的
        self.flags = {}  # 問題種類 → (時間, request_id)；ALERT_KEEP 內放進 /health 的 alert
        self.closed = collections.deque(maxlen=SEEN_CAP)  # 結束了但沒有泡泡的 request_id（薄轉接層拿去停「輸入中…」）
        self.stats = collections.Counter()
        self._stop = threading.Event()
        self.busy_delay = 2.0  # 大腦忙（DSH 409 busy）時等幾秒再試；測試會調小
        self._worker = None
        self._sweeper = None
        self.rotation = xl_rotate.Rotation(db, clock=clock, cfg=self.cfg, prefix=prefix, lock=self._lock)
        self.rotation.on_start()
        self._init_inbox()
        self._recover()

    # --- 設定 ---
    def cfg(self, name):
        if name in self._settings_override:
            return _typed(self._settings_override[name])
        with self._lock:
            return _typed(setting(self.db, self.sender, name))

    # --- 收件紀錄（只記誰、哪個聊天室，不記內容；重開時用來補「剛剛電腦重開」那句） ---
    def _init_inbox(self):
        if self.db is None:
            return
        with self._lock:
            self.db.execute("CREATE TABLE IF NOT EXISTS xl_inbox (request_id TEXT PRIMARY KEY, channel TEXT NOT NULL, "
                            "target TEXT NOT NULL, sender TEXT NOT NULL, author TEXT NOT NULL, at REAL NOT NULL)")
            self.db.commit()
            xl_trash.release(self.db)  # 上次跑到一半就關掉的那一輪，他的交代不留到現在

    def _inbox(self, rid, event=None, author=None):
        """event 有給＝記下收件；沒給＝這一輪處理完了，刪掉。"""
        if self.db is None:
            return
        try:
            if event is None:
                self.db.execute("DELETE FROM xl_inbox WHERE request_id=?", (rid,))
            else:
                self.db.execute("INSERT OR REPLACE INTO xl_inbox VALUES (?, ?, ?, ?, ?, ?)",
                                (rid, event["channel"], event["chat"], event["sender"], author, self.clock()))
            self.db.commit()
        except sqlite3.Error:
            LOG.warning("xl_host inbox write failed", exc_info=True)

    # --- 啟動恢復 ---
    def _recover(self):
        """上次卡在 sending 的改 unknown（line_outbox）；上次還沒放出去的（pending、內容已經不在）改 not_sent。
        只動 xlh- 開頭的列，不碰 LINE 舊路徑的帳。"""
        if self.db is None:
            return
        with self._lock:
            line_outbox.recover_on_start(db=self.db)
            try:
                rows = self.db.execute("SELECT key, channel, target, sender FROM ob_outbox WHERE state='pending' "
                                       "AND request_id LIKE ?", (REQUEST_PREFIX + "%",)).fetchall()
            except sqlite3.Error:
                rows = []
            for key, *_rest in rows:
                line_outbox.mark(key, "not_sent", db=self.db)
            if rows:
                LOG.info("xl_host: %d unsent bubble(s) from last run marked not_sent (content gone, not resent)",
                         len(rows))
            try:
                inbox = self.db.execute("SELECT request_id, channel, target, sender, author FROM xl_inbox").fetchall()
                self.db.execute("DELETE FROM xl_inbox")
                self.db.commit()
            except sqlite3.Error:
                inbox = []
        self._restart_notes(inbox, rows)

    def _restart_notes(self, inbox, lost):
        """重開前收了還沒回的（inbox）、回到一半後面泡泡沒了的（lost pending）→ 每個他的聊天室補一句。
        別人的聊天室不說（不對外解釋家裡電腦的事）。sending→unknown 的不在這裡說（可能其實送到了），
        交給下一輪【現場】的 pending_unknown。"""
        notes = collections.OrderedDict()
        for _rid, channel, target, sender, author in inbox:
            if author == "owner" and channel in CHANNELS:
                notes[(channel, target)] = (sender, RESTART_NOTE)
        for _key, channel, target, sender in lost:
            if str(sender) in self.owner_ids and channel in CHANNELS:
                notes.setdefault((channel, target), (sender, RESTART_PARTIAL))
        for index, ((channel, target), (sender, text)) in enumerate(notes.items()):
            rid = f"{REQUEST_PREFIX}restart-{int(self.clock())}-{index}"
            with self._cond:
                self.reply_to[rid] = {"channel": channel, "target": target, "sender": sender, "author": "owner",
                                      "at": self.clock()}
            self.enqueue_reply(rid, [text])
            self.stats["restart_note"] += 1
        if notes:
            LOG.info("xl_host: %d restart note(s) queued", len(notes))

    # --- 收件 ---
    def classify(self, event):
        # 是誰只看平台 id 和他的 id 清單；薄轉接層送來的 author 欄一律不看
        return line_audience.classify({"sender_id": event.get("sender"), "owner_ids": self.owner_ids,
                                       "context_ids": event.get("context_ids")})

    def normalize(self, body):
        if not isinstance(body, dict):
            raise ValueError("body must be an object")
        channel = body.get("channel")
        if channel not in CHANNELS:
            raise ValueError(f"channel must be one of {', '.join(CHANNELS)}")
        for name in ("chat", "sender", "message_id"):
            if not isinstance(body.get(name), (str, int)) or not str(body.get(name)).strip():
                raise ValueError(f"{name} is required")
        text = body.get("text") or ""
        if not isinstance(text, str):
            raise ValueError("text must be a string")
        attachments = body.get("attachments") or []
        if not isinstance(attachments, list):
            raise ValueError("attachments must be a list")
        if not text.strip() and not attachments:
            raise ValueError("text or attachments required")
        context_ids = body.get("context_ids")
        if context_ids is not None and not isinstance(context_ids, list):
            raise ValueError("context_ids must be a list")
        hint = body.get("hint") or ""
        if not isinstance(hint, str):
            raise ValueError("hint must be a string")
        out = {"channel": channel, "chat": str(body["chat"])[:200], "sender": str(body["sender"])[:200],
               "message_id": str(body["message_id"])[:200], "text": text[:TEXT_LIMIT],
               "cut_chars": max(0, len(text) - TEXT_LIMIT),
               "attachments": attachments[:8], "context_ids": context_ids}
        if hint.strip():  # 只有薄轉接層有附才放（舊的呼叫、測試入口照舊）
            out["hint"] = hint.strip()[:HINT_LIMIT]
        authz = body.get("authz")
        if authz is not None:
            if not isinstance(authz, dict) or not all(isinstance(authz.get(k), str) and (authz.get(k).strip() or k == "tail")
                                                      for k in ("block", "tail")):
                raise ValueError("authz must have block and tail strings (tail may be empty)")
            out["authz"] = {"block": authz["block"].strip()[:AUTHZ_LIMIT], "tail": authz["tail"].strip()[:AUTHZ_LIMIT]}
            if scope := xl_trash.clean_scope(authz.get("scope")):  # 他這一則的事實，給 trash 比對，不進提示
                out["authz"]["scope"] = scope
        if isinstance(body.get("times"), dict):  # 等他講完那一段的時間，只收數字
            out["times"] = {k: float(v) for k, v in body["times"].items() if k in ("received", "last_in", "gathered", "held", "parts")
                            and type(v) in (int, float)}
        return out

    def request_id_of(self, event):
        return f"{REQUEST_PREFIX}{event['channel']}-{safe_id(event['message_id'], 90)}"

    def receive(self, body):
        """收一則訊息。回 {"ok", "request_id", "author", "duplicate"?, "queued"}；排滿丟 QueueFull。"""
        event = self.normalize(body)
        rid = self.request_id_of(event)
        author = self.classify(event)
        lane = None
        with self._cond:
            if rid in self.seen or self._answered(rid):
                # 同一則又轉發一次（記憶體認得，或重開後帳上已經有這一輪）→ 不再叫大腦。
                # 那一輪已經結束（不在排、不在想、沒有還沒送完的泡泡）就放進 closed，讓 bridge 收尾、停「輸入中…」；
                # 還在想的不收，泡泡照常送。
                self.stats["duplicate"] += 1
                finished = not self._live(rid)
                if finished:
                    self._close(rid)
                LOG.info("xl-host duplicate %s (%s)", rid, "closed: already answered" if finished else "still running")
                return {"ok": True, "request_id": rid, "author": self.seen.get(rid, author), "duplicate": True,
                        "closed": finished}
            if self.turn is not None:  # 指令表快速道／取消（不佔佇列）
                lane = self.turn.route(self, event, author)
            if lane is None and len(self.queue) >= self.cfg("xlh_queue_max"):
                self.stats["queue_full"] += 1
                raise QueueFull("queue_full")  # 薄轉接層說「我手上排太多了」那一句，這裡不另外說
            self.seen[rid] = author
            while len(self.seen) > SEEN_CAP:
                self.seen.popitem(last=False)
            self.reply_to[rid] = {"channel": event["channel"], "target": event["chat"], "sender": event["sender"],
                                  "author": author, "at": self.clock()}
            while len(self.reply_to) > SEEN_CAP:
                self.reply_to.popitem(last=False)
            if lane == "cancel":  # 「算了」本身不回話，只把這一輪作廢
                self.stats["cancel"] += 1
                dropped = self.turn.cancel(self, event)
                self._close(rid)
                return {"ok": True, "request_id": rid, "author": author, "cancelled": dropped}
            if lane is None:
                paused = author == "owner" and pause_notes.said_during(self.db, event, self.clock())
                self._put_in_line({"request_id": rid, **event, "author": author, "at": self.clock(),
                                   "at_real": time.monotonic(), **({"paused": True} if paused else {})})
                self._inbox(rid, event, author)
                self._time_open(rid, event, author)
                self.stats["received"] += 1
                self._cond.notify_all()
                return {"ok": True, "request_id": rid, "author": author, "queued": len(self.queue)}
            self.working[rid] = self.clock()  # 快速道做完之前，同一則再來不算「已結束」
        # 在收件這裡直接做完（不排在大腦後面、不叫大腦）；鎖已經放掉
        self.stats["fast"] += 1
        try:
            keys = self.turn.run_fast(self, {"request_id": rid, **event, "author": author})
        except Exception:  # noqa: BLE001 - 指令壞掉不能拖垮收件
            LOG.exception("xl_host fast lane error")
            keys = []
            self._close(rid)
        finally:
            with self._cond:
                self.working.pop(rid, None)
        return {"ok": True, "request_id": rid, "author": author, "fast": True, "bubbles": len(keys or [])}

    def _time_open(self, rid, event, author):
        """他的一則開始計時（xl_times）；別人的、standby 開著的不記。"""
        if self.times is None or author != "owner" or self._standby_on():
            return
        now, came = self.clock(), event.get("times") or {}
        self.times.open(rid, channel=event["channel"], got=now, chars_in=len(event["text"]), received=came.get("received", now),
                        last_in=came.get("last_in", now), gathered=came.get("gathered", now), held=came.get("held", 0.0),
                        parts=int(came.get("parts", 1)))

    def _time_going(self, rid):
        """這一則還沒走完：在排、在想、或還有泡泡沒有結果（中途說的 ~m1 也算）。"""
        with self._lock:
            return self._live(rid) or any(xl_times.turn_of(i["request_id"]) == rid for i in self.items.values())

    def _time(self, how, rid, **values):
        """how：mark（蓋掉）／once（只記第一次）／add（加上去）。沒接計時就什麼都不做。"""
        if self.times is not None:
            getattr(self.times, how)(rid, **values)

    def _put_in_line(self, item):
        """排進佇列：他的新訊息永遠排在「做到一半先停下來」的那幾件前面。呼叫時拿著鎖。"""
        at = next((i for i, other in enumerate(self.queue) if other.get("resumed")), len(self.queue))
        self.queue.insert(at, item)

    def _answered(self, rid) -> bool:
        """送出帳上已經有這個 request_id（這一輪回過了；重開後記憶體的 seen 沒了也認得）。呼叫時拿著鎖。"""
        if self.db is None:
            return False
        try:
            return self.db.execute("SELECT 1 FROM ob_outbox WHERE request_id=? LIMIT 1", (rid,)).fetchone() is not None
        except sqlite3.Error:  # 帳還沒建（從沒回過）
            return False

    def _live(self, rid) -> bool:
        """這一輪還沒結束：還在排、大腦正在想、或還有泡泡沒送完。呼叫時拿著鎖。"""
        if rid in self.working or any(q.get("request_id") == rid for q in self.queue):
            return True
        return any(i.get("request_id") == rid and i.get("state") in ("pending", "sending", "parked")
                   for i in self.items.values())

    # --- 大腦 ---
    def session_for(self, item, *, test=False):
        if test:
            return f"{TEST_SESSION}-{time.strftime('%Y%m%d', time.localtime(self.clock()))}"  # 一天一個，不會一直累積
        if item["author"] == "owner":
            return MAIN_SESSION
        # 別人（或認不出）的話：每個聊天室一個會話，不和他的主會話、也不和別的聊天室混
        return f"ob-xl-{item['channel']}-{safe_id(item['chat'], 60)}"

    def prompt_for(self, item):
        text = item["text"].strip()
        if item.get("attachments"):
            owner = item.get("author") == "owner"
            names = ", ".join(_attachment_note(a, owner) for a in item["attachments"] if isinstance(a, dict)) or "附件"
            text = (text + "\n\n" if text else "") + f"（附件：{names}）"
        if item.get("cut_chars"):
            text += f"\n\n（這則太長，後面 {item['cut_chars']} 字沒收進來；回覆時要跟對方說只讀到前面）"
        return text or "（對方只傳了附件）"

    def think(self, item, *, test=False):
        base = self.session_for(item, test=test)
        prompt = self._more_prompt(item) if item.get("resumed") else self.prompt_for(item)
        if test or item.get("author") != "owner" or getattr(self.brain, "profile", None) != "main":
            return self._think_on(item, base, prompt, test=test)
        # 他和她的聊天。主腦（Claude）出錯就同一則改由備援（DeepSeek）回；流程、名單、紀錄在 xl_guard
        tried = []

        def main():
            tried.append(self._think_on(item, base, prompt))
            return tried[-1]

        def backup(why):
            other = xl_guard.backup_session(base)
            whole = f"{self.prompt_for(item)}\n\n{prompt}" if item.get("resumed") else prompt  # 備援沒看過他原本那則
            result = self._think_on(item, other, whole, backup=why)
            self._no_backup = bool(result.get("no_profile"))
            result.update(backup=True, base=other)  # 記帳（ob-backup）、換成實際送出的文字都要知道是哪一邊
            tried.append(result)
            return result

        result = xl_guard.run_turn(main, backup, db=self.db, sender=self.sender, clock=self.clock,
                                   stopped=lambda: self._turn_cancelled(item))
        if self.turn is not None:
            for other in tried:
                if other is not result:  # 沒用到的那一邊也花了錢：照樣記帳
                    self.turn._record(other)  # noqa: SLF001
        if result.get("backup") and result.get("ok"):
            self.stats["backup"] += 1
            if len(tried) > 1 and hasattr(self.rotation, "unsaid"):
                self.rotation.unsaid(base, item["request_id"])
        elif result.get("ok"):
            self._carried.forget("backup")
        return result

    @staticmethod
    def _more_prompt(item):
        """先停下來的那件又輪到了：只說事實，要不要接著做、怎麼接由她決定。"""
        said = " ".join(str(item.get("text") or "").split()) or "（他傳了附件）"
        said = said if len(said) <= MORE_CHARS else said[:MORE_CHARS] + "…"
        return (f"（剛剛為了先回他，你手上這件先停了：他說「{said}」。現在輪到它。做到哪、要不要接著做、怎麼接，你自己決定；"
                "不用再做、也沒有要補的話，就回 [SILENT]。）")

    def _paused_fact(self, item):
        """他插話的這一輪：她手上那件還排著。"""
        with self._cond:
            waiting = [q for q in self.queue if q.get("resumed") and q.get("author") == "owner"]
        if not waiting or item.get("resumed"):
            return ""
        said = " ".join(str(waiting[0].get("text") or "").split())[:60]
        return (f"【現場】你手上那件（他說「{said}」）先停在剛剛那裡，先回他這句。回完會再輪到你接著做，他答應過的照舊算數；"
                "他這句改了主意就照他說的。")

    def _can_swap(self, item):
        """主腦出錯時這一則有沒有備援可以換：他說的話、開關開著，而且最近沒有發現「沒有備援這回事」（沒存 DeepSeek 金鑰）。"""
        return item.get("author") == "owner" and not self._no_backup and xl_guard.setting(self.db, self.sender, xl_guard.FALLBACK) == "on"

    def _turn_cancelled(self, item):
        return self.turn is not None and item["request_id"] in self.turn.cancelled

    def _base_of(self, item, result):
        """這一輪實際是哪個會話底名回的（備援回的有自己的底名）。"""
        return (result or {}).get("base") or self.session_for(item)

    def _think_on(self, item, base, prompt, *, test=False, backup=None):
        """在一個會話底名上跑完這一則（中斷過就換代再試、太長就換代重送）。backup＝由備援大腦跑，內容是為什麼。"""
        # 先停過的那件接著做：大腦那邊是新的一輪，不能和上次同一個 id
        own = resend_id(item["request_id"], f"y{item['resumed']}") if item.get("resumed") else item["request_id"]
        first = xl_guard.backup_request_id(own) if backup else own if item.get("resumed") else None
        result = self._run_turn(item, base, prompt, test=test, rid=first, backup=backup)
        if not test and result.get("rotate"):
            # DSH 410：這個會話之前被中斷過、要換新的。記帳後（aborted）立刻換代再試一次，這則不丟。
            result = self._run_turn(item, base, prompt, test=False, rid=first, backup=backup)
        if not test and self._resend_ok(result) and self.rotation.resend(base):
            # 這一輪被長輸入守門擋下（會話已作廢）。當場換代、在新會話重送同一則，
            # 他不會先看到失敗。最多 1 次；換 brain 的 request_id（DSH 帳本裡舊 id 已記成失敗，同 id 換內容會被拒）。
            self.stats["long_resend"] += 1
            LOG.info("xl_host long-input resend base=%s rid=%s", base, item["request_id"])
            result = self._run_turn(item, base, prompt, test=False, rid=resend_id(first or item["request_id"]),
                                    backup=backup)
            if not result.get("ok"):
                self.stats["long_resend_failed"] += 1
        return result

    def _resend_ok(self, result):
        """被長輸入擋下的這一輪要不要當場重送：設定 ob_long_resend；no_tools＝那一輪沒用過工具才送
        （抄 OpenClaw isCurrentAttemptReplaySafe：已經做過動作的那一輪不重播）。"""
        if not xl_rotate.long_input(result):
            return False
        mode = str(self.cfg("ob_long_resend"))
        if mode == "always":
            return True
        return mode == "no_tools" and not result.get("tools_called")

    # --- 換代便條她自己寫；退回後強制換代（force_rotate） ---
    def _ledger_ok(self):
        return self.db is not None and xl_selfchange.is_db(self.db)

    def _force_flag(self, chan):
        """xl_selfrestore 立的 force_rotate：這條會話（chat／idle）還沒換過的那一筆回 {change_id, to}；換過或沒有回 None。
        同一個 change_id 只換一次（force_rotate_done:<chan> 記著換過哪一筆）。"""
        if not self._ledger_ok():
            return None
        try:
            raw = xl_selfchange.flag(self.db, "force_rotate")
            data = json.loads(raw) if raw else None
            if not isinstance(data, dict) or chan not in (data.get("sessions") or ()):
                return None
            done = xl_selfchange.flag(self.db, f"force_rotate_done:{chan}")
            if done and json.loads(done).get("change_id") == data.get("change_id"):
                return None
            return {"change_id": data.get("change_id"), "to": data.get("to")}
        except (ValueError, TypeError, AttributeError, sqlite3.Error) as exc:
            LOG.warning("xl_host: force_rotate flag unreadable (%s)", type(exc).__name__)
            return None

    def _mark_forced(self, chan, info, **extra):
        stamp = self.clock()
        xl_selfchange.set_flag(self.db, f"force_rotate_done:{chan}",
                               json.dumps({"change_id": info.get("change_id"), "at": stamp, **extra}), stamp)

    def _brain_once(self, turn, *, stops=False):
        """寫便條那一輪：和聊天同一把大腦鎖、同樣的忙碌重試（花的錢照記，不進原話紀錄）。
        stops＝背景寫的：寫到一半他傳話來就停，回 None。"""
        result = {"ok": False, "error": "busy"}
        for attempt in range(BUSY_RETRIES):
            with self._brain_lock:
                watch = self._watch(turn, lambda: bool(self.queue or self.working), now=True) if stops else None
                try:
                    result = self.brain.run(turn) or {}
                except Exception as exc:  # noqa: BLE001 - 寫不成便條不能拖垮聊天
                    result = {"ok": False, "error": f"{type(exc).__name__}"}
                finally:
                    if watch:
                        watch()
            if not result.get("busy"):
                break
            self._stop.wait(min(self.busy_delay * (attempt + 1), 6.0))
        if self.turn is not None:
            self.turn._record(result, task="handoff")  # noqa: SLF001
        if result.get("gave_way"):
            return None
        return str(result.get("text") or "").strip() if result.get("ok") else ""

    def _force_rotate(self, base):
        """退回過（force_rotate 旗標）：主會話下一句換代；備援的會話有過的話也一起（裡面一樣有被退回的那段）。"""
        other = xl_guard.backup_session(MAIN_SESSION)
        if base in (MAIN_SESSION, other):
            self._pause_over = pause_notes.refresh(self.rotation, self.db, (MAIN_SESSION, other)) or self._pause_over
        info = self._force_flag("chat") if base in (MAIN_SESSION, other) else None
        if not info:
            return
        self.rotation.force(MAIN_SESSION, info["change_id"], info["to"])
        if base == other or self.rotation.generation(other) or not self.rotation.first_turn(other):
            self.rotation.force(other, info["change_id"], info["to"])
        self._mark_forced("chat", info, base=base)
        self.stats["force_rotate"] += 1
        LOG.info("xl_host force rotate base=%s change_id=%s", base, info["change_id"])

    def _other_side(self, item, base, *, backup, whole, carried=()):
        """
        主腦：備援那段期間的；備援：新會話帶最近一天的原話，之後只補新的。xl-host 重開過，記憶體裡沒有的就從封存補。
        回 (要帶的一段, 這輪成功後要做的事)；沒有就 ("", None)。"""
        rotation = self.rotation
        if not hasattr(rotation, "catch_up"):
            return "", None
        other = base.replace(xl_guard.BACKUP_SESSION_PREFIX, xl_guard.MAIN_SESSION_PREFIX, 1) if backup \
            else xl_guard.backup_session(base)
        now, upto, rid = self.clock(), rotation.seq, item["request_id"]
        said = rotation.catch_up(base, other, whole=whole, rid=rid, since=now - BACKUP_LOOKBACK)
        state = {} if backup else xl_guard.fallback_state(self.db, now)
        since = now - BACKUP_LOOKBACK if whole else (0 if backup else state.get("since") or 0)
        if since and since < self.born and base not in self._kept_given:
            said = _turns_kept(self, item, since, self.born) + said
        said = [s for s in said if not _same_turn(getattr(s, "rid", None), carried)]  # 換代照抄過的不再帶一次
        parts = [xl_handoff.other_side(said, now, back=not backup,
                                       why=xl_guard.label(state["reason"]) if state.get("reason") else "")]
        work = rotation.work_lines(other) if whole or not backup else []
        if work:
            parts.append("\n".join([xl_rotate.WORK_LABEL] + work))

        def done():
            rotation.caught_up(base, other, said, upto=upto, move_work=not backup)
            self._kept_given.add(base)
        return "\n\n".join(p for p in parts if p), done

    @staticmethod
    def _blind_images(item) -> bool:
        """他這則有圖，可是 DeepSeek 看不到。"""
        return not xl_errors.BACKUP_SEES_IMAGES and any(
            str(a.get("mime") or "").startswith("image/") for a in item.get("attachments") or () if isinstance(a, dict))

    def _backup_fact(self, session, backup, item):
        """備援那輪：她知道自己現在用的是哪個大腦、為什麼、從什麼時候（同一個會話、同一個原因講一次）。只放事實。"""
        did = [str(name) for name in backup.get("did") or ()]
        lines = []
        if self._carried.last(session, "backup") != str(backup.get("class")):
            since = backup.get("since")
            when = f"從 {time.strftime('%m/%d %H:%M', time.localtime(since))} 開始" if since else "從這一則開始"
            lines.append(f"平常用的 Claude 現在回不了（{xl_guard.label(backup.get('class'))}），{when}改用備援的 DeepSeek 想。"
                         "人設、記憶、前面的聊天都一樣。")
        if did:
            lines.append(f"他這一則，剛才用 Claude 想的時候你已經用過：{'、'.join(dict.fromkeys(did))}。")
        if self._blind_images(item):
            lines.append("這個備援現在看不到圖片，他這次傳的圖你打不開。等換回 Claude 就看得到。")
        return "\n".join(["【你現在用的大腦】"] + lines) if lines else ""

    def _prepare_handoff(self, item, base):
        """這一輪開始前。便條平常在安靜時就由背景備好（prepare_rotation），這裡只等正在寫的那張寫完。
        他打 /new、退回之後馬上又說話，背景還來不及寫，才在這裡請她寫；上下文滿了、被中斷的不寫：原話整段帶著，他不用多等。"""
        self._force_rotate(base)
        with self._note_lock:
            why = self.rotation.reason(base)
            if why in xl_rotate.FORCED and not self.rotation.first_turn(base) and not self.rotation.is_ready(base):
                self._make_note(item, base, why)

    def _make_note(self, item, base, why, *, stops=False):
        """請她寫便條（原文給 rotation.set_note，存 xl_handoff）。呼叫時已拿 _note_lock。回 False＝他回來了，先停掉沒寫完。"""
        gen = self.rotation.generation(base)
        note, refs, mode = self._write_note(item, base, why, gen, stops=stops)
        if note is None:
            self.stats["handoff_stopped"] += 1
            return False
        if not note:
            self.stats["handoff_failed"] += 1
            return True
        self.rotation.set_note(base, note)
        self.stats[f"handoff_{mode}"] += 1
        if self._ledger_ok() and not item.get("paused"):  # 「這段先不要記」開著時換代：便條只帶過去，不存
            try:
                xl_handoff.add(self.db, base, xl_rotate.label(base, gen), gen, note, refs, reason=why, mode=mode,
                               chan="chat", now=self.clock())
            except Exception as exc:  # noqa: BLE001 - 存不進表：便條照帶，只是少一筆紀錄
                LOG.warning("xl_host: handoff ledger skipped (%s)", type(exc).__name__)
        return True

    def prepare_rotation(self):
        """背景：聊天停下來、又該換了，就先請她寫好便條；他回來的第一句直接用新的一段，不用等。
        有訊息在排、正在想、她正醒著做自己的事、standby 開著都不做。回這次備好了哪些會話底名。"""
        done = []
        for base in self.rotation.bases():
            if base.startswith((xl_guard.BACKUP_SESSION_PREFIX, TEST_SESSION)):  # 備援的會話不寫便條，新開的本來就帶原話
                continue
            if self.queue or self.working or self.waking_since or self._standby_on():
                break
            if base == MAIN_SESSION:
                self._force_rotate(base)
            why = self.rotation.due(base, asleep=base == MAIN_SESSION and self._asleep())
            if not why or not self._note_lock.acquire(blocking=False):
                continue
            try:
                gen, turns = self.rotation.at(base)
                item = self._base_item.get(base) or ({"author": "owner", "channel": "discord"} if base == MAIN_SESSION else None)
                if item and not self._make_note(  # 重開過、不知道是誰的聊天室就不寫，直接換
                        {**item, "sender": self.sender, "request_id": f"{REQUEST_PREFIX}note-{safe_id(base, 40)}-{gen}-{turns}"},
                        base, why, stops=True):
                    break  # 他回來了：接著原本那段聊，下次安靜下來再備
                if self.rotation.ready(base, why, gen, turns):
                    self.stats["rotate_ready"] += 1
                    done.append(base)
            finally:
                self._note_lock.release()
        return done

    def _asleep(self):
        import xl_idle  # noqa: PLC0415
        return self.db is not None and xl_idle.asleep(self.db, _principal(self), self.clock())

    def _standby_on(self):
        return self.db is not None and xl_shared.standby_on(_principal(self))

    def _talk_copy(self, item, base, why, until):
        """換代時照抄過去的原話：最後一整段聊天（xl_shared.recent）。他打 /new 是要重新開始，只帶她寫的那段，不抄原話。
        交件匣和封存庫為主（重開也在、備援回的也在），還沒寫進去的用記憶體補。回 (文字, 用到的 request id)。"""
        if why == "manual":
            return "", set()
        now, rounds = self.clock(), int(self.cfg("ob_rotate_rounds"))
        rows, woke, bad, hide = [], [], set(), None
        since = now - xl_shared.RECENT_DAYS * 86400
        after = max([since] + [r["at"] for r in self.rotation.rotations(50) if r["base"] == base and r["reason"] == "manual"])
        if item.get("author") == "owner" and self.db is not None:
            owner = _principal(self)
            if self._standby_on():
                return "", set()
            rows = xl_shared.talk(self.db, owner, after, now, archive=getattr(self, "archive", None),
                                  skip_rid=item["request_id"], limit=200)
            woke = xl_shared.wakes(self.db, owner, after, now, limit=60)
            hide = self._rolled_back(now)
        if self._ledger_ok():
            bad = xl_handoff.disliked(self.db, after, now)
        rids = {row.src for row in rows}
        rows = rows + [xl_shared.Row(str(s.rid or ""), s.at, s[1], s[0]) for s in self.rotation.kept(base)
                       if s.at is not None and not _same_turn(s.rid, rids) and not _same_turn(s.rid, (item["request_id"],))]
        rows, alone = _no_wakes(rows, woke)
        if until is not None:
            hide = (float(until), now)
        text, used = xl_shared.recent(rows, rounds=rounds, after=after, hide=hide, bad=bad)
        self.stats["rotate_said"] += len(used)
        if text and alone:
            text = f"（最近我自己醒來過 {alone} 次，那時寫的沒有抄在這裡，my_log 的 kind=wake 查得到）\n{text}"
        return text, set(used)

    def _not_copied(self, item, base, why):
        """他打 /new 之後的第一輪：最近一天聊過幾句、什麼時候、在哪裡看得到（只有事實，不抄原話）。沒聊過、standby 開著就 ()。"""
        if why != "manual" or item.get("author") != "owner" or self.db is None or self._standby_on():
            return ()
        now = self.clock()
        since = max([now - 86400] + [r["at"] for r in self.rotation.rotations(50)
                                     if r["base"] == base and r["reason"] == "manual" and r["at"] < now - 1])
        cut = self._rolled_back(now) or (now, now)
        rows = xl_shared.talk(self.db, _principal(self), since, now, limit=200, archive=getattr(self, "archive", None),
                              skip_rid=item["request_id"])
        rids = {row.src for row in rows}
        his = [row.at for row in rows if row.role == "user"]
        his += [s.at for s in self.rotation.kept(base) if s[0] == "user" and s.at is not None and since <= s.at < now
                and not _same_turn(s.rid, rids) and not _same_turn(s.rid, (item["request_id"],))]
        his = [at for at in his if not cut[0] < at <= cut[1]]
        if not his:
            return ()
        first, last = xl_shared.when(min(his), now), xl_shared.when(max(his), now)
        return (xl_rotate.SAID_APART.format(when=first if first == last else f"{first}到{last}", n=len(his)),)

    def _rolled_back(self, now):
        """退回過的那一段（退回到的時間之後、退回那時為止）：裡面的話不算數，換代照抄時不帶。沒有回 None。"""
        if not self._ledger_ok():
            return None
        try:
            data = json.loads(xl_selfchange.flag(self.db, "force_rotate") or "null")
            done = json.loads(xl_selfchange.flag(self.db, "force_rotate_done:chat") or "null")
            if data and data.get("to") is not None:
                return float(data["to"]), float((done or {}).get("at") or now)
        except (ValueError, TypeError, AttributeError, sqlite3.Error) as exc:
            LOG.warning("xl_host: rollback window unreadable (%s)", type(exc).__name__)
        return None

    def _write_note(self, item, base, why, gen, *, stops=False):
        """舊會話還能用就在舊會話請她寫；不能用（long／aborted／restore、或已經滿到再問一句就會被擋）或那輪失敗就開臨時會話。
        回 (她的原文, ctx_refs, mode)；寫到一半他回來了，原文是 None。她寫什麼都照收。"""
        old = xl_rotate.label(base, gen)
        rid, now = item["request_id"], self.clock()
        since = self.rotation.gen_started_at(base)
        since = now - 86400 if since is None else since
        forced = self.rotation.forced_info(base) if why in ("restore", "pause") else {}
        until = forced.get("to") if forced.get("to") is not None else None
        bad = xl_handoff.dislikes(self.db, since, now if until is None else min(now, float(until))) \
            if self._ledger_ok() else []
        fb = [f"fb:{fid}" for fid, _line in bad]
        hist = self.rotation.transcript(base)
        base_turn = {"author": item["author"], "channel": item["channel"], "test": False}
        if why not in xl_rotate.OLD_UNUSABLE and self.rotation.last_input(base) < int(self.cfg("ob_rotate_hard")) + NOTE_ROOM:
            refs = list(dict.fromkeys(f"req:{s.rid}" for s in hist if getattr(s, "rid", None))) + fb
            sent = self.rotation.sent_versions(base) if hasattr(self.rotation, "sent_versions") else []
            text = self._brain_once({**base_turn, "request_id": resend_id(rid, "h1"), "session_id": old,
                                     "prompt": xl_handoff.old_prompt(bad, sent=sent)}, stops=stops)  # 附他實際收到的
            if text is None:
                self._note_stopped.add(base)
                return None, [], "stopped"
            if text:
                return self._with_diary(text, now), refs, "old"
            self.stats["handoff_old_failed"] += 1
        lines, refs = xl_handoff.transcript_lines(hist, until)
        state = _core_lead(self, item, now) if item.get("author") == "owner" else ""
        if state:
            refs.append("state:core")
        if why == "restore" and forced.get("change_id") is not None:
            refs.append(f"restore:{forced['change_id']}")
        refs += fb
        prompt = xl_handoff.temp_prompt(lines, state, rolled=why == "restore", dislike_items=bad)
        text = self._brain_once({**base_turn, "request_id": resend_id(rid, "h2"), "session_id": f"{old}-note",
                                 "prompt": prompt}, stops=stops)
        return None if text is None else self._with_diary(text, now), refs, "temp"

    def _with_diary(self, text, since):
        """她有時把話寫進日記、這裡只回一句「寫好了」：那一輪她寫進日記的一起收（原文，不改）。"""
        extra = xl_handoff.wrote_elsewhere(self.db, since, self.clock()) if text and self.db is not None else ""
        if not extra or extra in text:
            return text
        self.stats["handoff_diary"] += 1
        return f"{text}\n{extra}"

    def _persona_generation(self):
        """還沒開始用這套就不動。"""
        if self.db is None:
            return
        try:
            if xl_persona.seeded(self.db):
                xl_persona.begin_generation(self.db)
        except Exception as exc:  # noqa: BLE001 - 併不進來就沿用上一版，這一輪照回
            LOG.warning("persona generation skipped (%s)", type(exc).__name__)

    def _he_waits(self, item=None):
        """他（只看他本人）又傳了話、在等她回；或這一則他說算了。開始想之前就排著的不算：那本來就是下一輪。"""
        if item is not None and self._turn_cancelled(item):
            return True
        known = set((item or {}).get("left_queued") or ())
        with self._cond:
            return any(q.get("author") == "owner" and not q.get("resumed") and q["request_id"] not in known for q in self.queue)

    def _watch(self, turn, wanted, *, item=None, now=False):
        """大腦在跑的時候每秒問一次：她中途說的話馬上送給他；他又傳話了就請她停在乾淨的地方。
        只有他的主會話要。回一個收尾函式（把結果給它，補送最後那一秒還沒聽到的話）；不用陪跑就 None。"""
        state_of = getattr(self.brain, "turn_state", None)  # 只問「跑到哪了」，不是叫模型
        if not callable(state_of) or turn.get("test") or turn.get("profile") or turn.get("author") != "owner":
            return None
        if item is not None:
            self.tasks.turn(item, turn)
        ended, heard = threading.Event(), []

        def listen(said):
            for raw in said or ():
                heard.append(raw)
                if item is not None:
                    try:
                        self._say_now(item, str(raw))
                    except Exception as exc:  # noqa: BLE001 - 中途那句送不出去：最後跟著答案一起
                        LOG.warning("xl_host: mid-turn line kept for the end (%s)", type(exc).__name__)
                        self._held.setdefault(item["request_id"], []).append(str(raw))

        def run():
            while not ended.wait(WATCH_EVERY):
                try:
                    listen((state_of(turn, after=len(heard), give_way=wanted(), now=now,
                                     wait=float(self.cfg("ob_give_way_secs"))) or {}).get("said"))
                except Exception as exc:  # noqa: BLE001 - 問不到就照原本等它做完
                    LOG.info("xl_host: turn watch skipped (%s)", type(exc).__name__)
        thread = threading.Thread(target=run, name="xl-host-watch", daemon=True)
        thread.start()

        def end(result=None):
            ended.set()
            thread.join()
            listen(((result or {}).get("said") or ())[len(heard):])
        return end

    def _say_now(self, item, raw):
        """她做事做到一半說的一句：當場送。要等他按的、有圖表的、桌寵、LINE 的（一次收一段）留到最後跟答案一起。"""
        rid = item["request_id"]
        if self._turn_cancelled(item):
            return
        import line_authz  # noqa: PLC0415
        if self.turn is None or item.get("channel") not in ("discord", "app", "web") or "```" in raw or line_authz.parse_pending(raw):
            self._held.setdefault(rid, []).append(raw)
            return
        body, info = xl_spoken.gate(raw)
        self._note_unsent(item, body, info)
        body = _strip_later(self.turn.clean(self, item, self._take_act(item, body), raw))
        if not body.strip():
            return
        said = self._lives.setdefault(rid, [])
        said.append(body)
        with self._cond:
            mid = f"{rid}~m{len(said)}"
            if rid in self.reply_to:
                self.reply_to[mid] = dict(self.reply_to[rid])
        self.stats["said_midway"] += 1
        self.enqueue_reply(mid, plan_bubbles(body, db=self.db, sender=item.get("sender"),
                                             max_chars=CHANNEL_MAX_CHARS.get(item["channel"], 2000)))

    def _call_brain(self, turn, item=None):
        """叫一次大腦；大腦在忙（409）就等一下再叫，最多 BUSY_RETRIES 次。item＝他的哪一則（她自己醒來的沒有）。"""
        result = {"ok": False, "error": "busy"}
        for attempt in range(BUSY_RETRIES):
            with self._brain_lock:
                watch = self._watch(turn, lambda: self._he_waits(item), item=item)
                result = None
                try:
                    result = self.brain.run(turn)
                except Exception as exc:  # noqa: BLE001 - 大腦壞掉不能拖垮收發
                    result = {"ok": False, "error": f"{type(exc).__name__}"}
                finally:
                    if watch:
                        watch(result)
            if not result.get("busy"):
                break
            self._stop.wait(min(self.busy_delay * (attempt + 1), 6.0))
        return result

    def _run_turn(self, item, base, prompt, *, test, rid=None, backup=None):
        if not test and not backup:  # 備援的會話不寫換代便條（免得為了備援再叫一次主腦）
            self._prepare_handoff(item, base)
        elif backup:
            self._force_rotate(base)
        if not test:
            self._base_item[base] = {"author": item["author"], "channel": item["channel"]}
        until = None if test else self.rotation.forced_info(base).get("to")
        session, why = (base, None) if test else self.rotation.session(base)
        said, carried = "", set()
        if why:
            self._persona_generation()
            if not backup:  # 備援的新會話由 _other_side 帶最近一天的原話
                said, carried = self._talk_copy(item, base, why, until)
        handoff = self.rotation.take_handoff(base, said, *self._not_copied(item, base, why)) if why else ""
        # 上一輪被他取消（同一代才要說，換代了新會話裡沒有那段）
        note = item["note"] if item.get("note") and not why and not test else ""
        more = bool(item.get("resumed"))  # 先停下來的那件接著做：他沒有再說話
        rid0, spoken = item["request_id"], len(self._lives.get(item["request_id"], ()))
        if base in self._note_stopped and not backup:
            self._note_stopped.discard(base)
            if not why:
                note = "\n".join(x for x in ("（系統：剛剛請你寫的便條先不用了，他回來了。）", note) if x)
        # 換代便條只記他的話，【生活】格每輪重算、不進便條。延續記憶只在換代後第一輪帶一次
        recorded = "\n\n".join(x for x in (note, handoff, prompt) if x)
        missed, missed_done = "", None
        if not test and item.get("author") == "owner" and (backup or getattr(self.brain, "profile", None) == "main"):
            missed, missed_done = self._other_side(item, base, backup=backup,
                                                   whole=bool(backup) and (bool(why) or self.rotation.first_turn(base)),
                                                   carried=carried)
            if backup:
                missed = "\n\n".join(x for x in (missed, self._backup_fact(session, backup, item)) if x)
        # 人設最後那句說「【這句】才是他剛剛說的」：標在他的話前面，她才分得出這輪是他傳來的，還是她自己醒來
        his = f"{xl_persona.HIS_LINE}\n{prompt}" if not test and not item.get("resumed") and item.get("author") == "owner" else prompt
        text = "\n\n".join(x for x in (note, handoff, missed, his) if x)
        told, late, reach, reach_at, own, own_key, core, recall_ids, front = [], [], "", 0.0, "", "", "", [], None
        said_now, woke, how_ids, lost = None, [], [], []
        if not test and item.get("author") == "owner":
            # 這一代第一輪（換代＝和【延續】便條同一個時機；或第一次用）記下要帶核心層，帶成功才算數
            if why or self.rotation.first_turn(base):
                self._core_due[base] = session
                self._said_lines.drop(session)
            work, told = xl_work.lead(self.db, item.get("sender"), exclude=item["request_id"], now=self.clock())
            # 下面每一段照舊每輪重算，但同一件事這個會話只說一次（xl_notes）；核心層整段照帶、算說過
            lines, place, opening = self._said_lines.get(session)
            due = self._core_due.get(base) == session
            front = xl_front.lead(self, session, lines, self.clock(), fresh=due)  # 他和我們的事：開頭整份，之後只說變了的
            if due:  # 核心層（我記得的他＋關於我自己）是背景，放最前面
                core = _core_lead(self, item, self.clock(), front)
                xl_notes.remember(core, lines)
            core = "\n\n".join(x for x in (core, front.text) if x)
            bond = _bond_lead(self, self.clock(), front.on)  # 【我們】【他】
            mine = _self_lead(self, item, self.clock(), self._woke_before(base, backup, said), woke)  # 她自己的心情、說過的話
            # 她讀的筆記、滑到的（ownlife）：索引這個會話沒變就不重帶
            own, own_key = _own_lead(self, item, self._carried.last(session, "own"))
            life = _life_lead(self, item, rid or item["request_id"], "").strip()
            days = xl_notes.fresh(xl_days.table(self.clock()), lines) if item.get("author") == "owner" else ""  # 下週一是幾號：一天帶一次
            told_now = [xl_notes.fresh(bond, lines), xl_notes.fresh(mine, lines), xl_notes.fresh(own, lines),
                        xl_notes.fresh(life, lines)]
            # 【現場】從哪裡來等（不進便條）；現在幾月幾號幾點，她才換算得出提醒的時間
            hint, ways = xl_notes.take_ways(item.get("hint"), lines, lines.lists)
            hint, outbox, where = xl_notes.split_hint(hint, item["channel"], place)
            if more and not why and not backup:  # 這一則的附註上半場就在對話裡了
                hint, outbox = "", ""
            if ways and item["channel"] != "pet":  # Discord、App：說的那一次就放在他的話旁邊。放在最前面，App 的她動作和表情少一半
                hint, ways = "\n".join(x for x in (ways[2:].replace("\n- ", "\n"), hint) if x), ""
            folder = xl_skills.folder_of(outbox)[1]  # 這一則的回傳資料夾：規則在會話開頭說過，這裡只留名字
            if folder:
                hint = "\n".join(x for x in (hint, xl_skills.FILES_HEAD + folder, MIDWAY) if x)
            pause = pause_notes.fact(item, self._pause_over)
            if pause:
                hint = "\n".join(x for x in (hint, pause) if x)
            unsent = self._woke_since(base) if not backup and not item.get("resumed") else ""
            if unsent:
                hint = "\n".join(x for x in (hint, WAKE_UNSENT.format(xl_notes._clip(unsent, 60))) if x)
            late, late_lines = _late_lead(self, item)
            if late:
                hint = "\n".join(x for x in (hint, *late_lines) if x)
            lost = line_outbox.pending_unknown(item.get("sender"), db=self.db)  # 送出去沒收到回報的：說一次，只是事實
            if lost:
                hint = "\n".join(x for x in (hint, line_outbox.unknown_note(lost, self._unsure)) if x)
            before = self._last_said(item, base)
            now_line = xl_notes.clock(self.clock(), first=opening, said=before,
                                      no_tools=base in self._no_tools) + (f"\n{days}" if days else "")
            me = xl_notes.fresh(_me_now(self, self.clock()), lines)  # 同一段對話裡沒變的不再說一次，變了才帶那一行
            now_line += f"\n{me}" if me else ""
            text = _hint_lead({**item, "hint": hint}, text, now_line)
            text = "\n\n".join([block for block in told_now if block] + [text])
            said_now = (lines, where)
            # 她主動傳過的話（心跳、桌寵、提醒不經大腦會話）＋她幫他做的事的狀態：第一人稱的【剛說過】，放最前面
            reach, reach_at = _reach_lead(self.db, self.clock(), float(self._carried.last(session, "reach", 0.0)), done=work,
                                          sender=_principal(self))
            if reach:
                text = f"{reach}\n\n{text}"
            hush, hushed = _hush_lead(self, item)  # 他說過別提的（每輪都帶，不刪不擋）
            recall, recall_ids = _recall_lead(self, prompt, self._carried.all(session, "recall"), hushed, before, item) if not more else ("", [])
            if recall:  # 命中層：他這句想起的（她自己的、他的分開），放在其他【現場】前面
                text = f"{recall}\n\n{text}"
            if hush:
                text = f"{hush}\n\n{text}"
            how, how_ids = xl_skills.lead(self, session, outbox)  # 檔案怎麼傳、哪幾件事有現成做法（同會話帶一次）
            if ways:  # 桌寵的記號怎麼寫：這段對話沒說過的才有
                how = f"{how or xl_skills.HEAD + '我做事用得到的'}\n{ways}"
            if how:
                text = f"{how}\n\n{text}"
            if core:
                text = f"{core}\n\n{text}"
            # 送出前核對要看得到這輪帶給她的記憶（召回、核心、她自己的、我們／他），不只生活格
            self._keep_evidence((rid, item["request_id"]), session, core=core if due or front.every else "", recall=recall,
                                parts=(mine, bond, missed, front.text))
        if not test and item.get("author") == "owner":
            paused = self._paused_fact(item)
            if paused:
                text = f"{text}\n\n{paused}"
        if not test and item.get("author") == "owner" and item.get("authz"):
            # 這一則有清單或限制才在最後附一句。不進換代便條。
            import line_authz  # noqa: PLC0415
            block = xl_trash.block_for(item["authz"]["block"], xl_errors.BACKUP_MODEL if backup else ob_brain.model())
            tail = item["authz"]["tail"] or line_authz.turn_tail(block)  # 平常是空的：他的話就是最後一句
            text = f"{block}\n{text}" + (f"\n\n{tail}" if tail else "")
        turn = {"request_id": rid or item["request_id"], "session_id": session, "author": item["author"],
                "prompt": text, "channel": item["channel"], "test": test}
        if not test and not backup and item.get("author") == "owner" and getattr(self.brain, "profile", None) == "main":
            if ob_brain.model().startswith("deepseek") and self._blind_images(item):
                turn["prompt"] = f"{text}\n\n【現場】你現在用的 DeepSeek 看不到圖片，他這次傳的圖你打不開。"
        if why:
            turn["rotated"] = why
            self.stats["rotated"] += 1
        def call(one):
            return self._call_brain(one, None if test else item)
        if backup:
            turn["profile"] = xl_guard.BACKUP_PROFILE
        elif getattr(self.brain, "profile", None) == "main":
            def call(one):
                return xl_guard.call_main(lambda again: self._call_brain(again, None if test else item), one, sleep=self._stop.wait,  # 太忙先等一下重送
                                          retries=0 if not test and self._can_swap(item) else None)
        held = not test and item.get("author") == "owner" and self._hold_scope(item)
        if not test:
            self._time("once", item["request_id"], sent=self.clock())
            if backup:
                self._time("mark", item["request_id"], kind="backup")
        try:
            result = call(turn)
            if not test:
                self._time("once", item["request_id"], first=result.get("first_at"), word=result.get("word_at"))
            if (not test and item.get("author") == "owner" and result.get("ok") and not str(result.get("text") or "").strip()
                    and not result.get("gave_way") and not self._turn_cancelled(item)):
                result = self._ask_again(turn, result, call, backup=bool(backup))
            elif (not test and result.get("ok") and result.get("text_midway") and xl_work.work_tools(result)
                  and not self._turn_cancelled(item)):  # 只是順手記一筆的不問：話已經說完了
                result = self._ask_rest(turn, result, call)
        finally:
            if held:
                self._release_scope()
        if not test:
            self._time("mark", item["request_id"], ended=self.clock(), kind=None if result.get("ok") else "failed")
            result = self._with_said(rid0, result, spoken)
            role = {"role": "more"} if more else {}
            self.rotation.record(base, recorded, {**result, "text": _full_text(result)}, rid=turn["request_id"], **role)
            if not item.get("paused"):  # 「這段先不要記」開著時做的不帶到下一段
                self.rotation.note_work(base, prompt, result)  # 「他要你」記他原本那句（不含附註）
            if item.get("author") == "owner" and result.get("ok"):  # 下一則告訴她的事實：上一則有沒有用工具
                import xl_mind  # noqa: PLC0415
                bare = not result.get("tool_calls") and xl_mind.no_tools(result.get("tools_called"))
                (self._no_tools.add if bare else self._no_tools.discard)(base)
            if result.get("ok") and missed_done:
                missed_done()
                if backup:
                    self._carried.put(session, "backup", [backup.get("class")], self.clock(), only=True)
            if result.get("ok") and self._core_due.get(base) == session:
                self._core_due.pop(base, None)  # 這一代帶過了（或沒東西可帶），之後會話自己記得，不重帶
            if front and result.get("ok"):
                front.save(self, session)
            if recall_ids and result.get("ok"):
                self._carried.put(session, "recall", recall_ids, self.clock())
            if reach and result.get("ok"):
                self._carried.put(session, "reach", [reach_at], self.clock(), only=True)  # 這一輪成功了，那幾則已經在會話裡
            if self._pause_over and not item.get("paused") and result.get("ok"):
                self._pause_over = None  # 說過一次就好
            if own_key and result.get("ok"):
                self._carried.put(session, "own", [own_key], self.clock(), only=True)
            if woke and result.get("ok"):  # 她醒來時想的，這一輪帶過了，之後不再帶
                import her_log  # noqa: PLC0415
                her_log.mark_shown(self.db, "chat", woke, wake_id=rid0, now=self.clock())
            if said_now and result.get("ok"):
                self._said_lines.put(session, *said_now, self.clock())
            if result.get("compaction"):  # 引擎把前面的對話濃縮過
                self._compacted(session)
            if how_ids and result.get("ok"):
                self._carried.put(session, xl_skills.CARRIED, how_ids, self.clock())
            if late and result.get("ok"):
                import xl_idle  # noqa: PLC0415
                xl_idle.held_told(self.db, late)
            if lost and result.get("ok"):
                line_outbox.mark_told([row["key"] for row in lost], db=self.db)
            if told and result.get("ok"):
                xl_work.mark_told(self.db, told, now=self.clock())  # 狀態她聽到了才算講過
            result = _with_did(item.get("did"), result)
        return result

    def _with_said(self, rid, result, spoken):
        """中途說的話放回這一輪的結果：還沒送的接在最後那段前面；full_text＝全部的原文，live＝已經送出去的。"""
        result = dict(result or {})
        if result.get("text_midway") and result.get("said"):  # 叫完工具就停了，沒有再寫：那句在 said 裡，已經送過
            result["text"] = ""
        said, final = list(result.get("said") or ()), str(result.get("text") or "").strip()
        silent = bool(xl_spoken.SILENT.match(final))
        live = list(self._lives.get(rid, ()))[spoken:]
        if live:
            result["live"] = live
        if said and result.get("ok"):
            result["full_text"] = "\n\n".join([*said, *([] if silent or not final else [final])])
        held = self._held.pop(rid, []) if result.get("ok") and not result.get("gave_way") else []
        if held:
            result["text"] = "\n\n".join([*held, *([] if silent or not final else [final])])
        return result

    def _woke_before(self, base, backup, said):
        """「我醒來時想的」只帶這段對話開始之前的；之後的就在對話裡，換代時照抄的原話裡也有。None＝不限。"""
        if backup or self.cfg("ob_wake_own") == "on" or not hasattr(self.rotation, "gen_started_at"):
            return None
        return 0.0 if said else self.rotation.gen_started_at(base)

    def _woke_since(self, base):
        if self.cfg("ob_wake_own") == "on" or not hasattr(self.rotation, "woke_since"):
            return ""
        try:
            return self.rotation.woke_since(
                base, lambda at: "".join(one.text for one in xl_shared.wakes(self.db, _principal(self), at, self.clock(), 1)))
        except sqlite3.Error:
            LOG.warning("xl_host woke_since read failed", exc_info=True)
            return ""

    def _hold_scope(self, item):
        """他這則的原文、來源和清單，只在這一輪給 trash 工具（mylog_mcp，另一個行程）比對。
        寫不進去就當他沒交代。"""
        if self.db is None:
            return False
        try:
            with self._lock:
                xl_trash.hold(self.db, (item.get("authz") or {}).get("scope"), item.get("request_id"))
                xl_want.speaking(self.db, item.get("request_id"), item.get("text"))
        except sqlite3.Error:
            LOG.warning("xl_host turn scope write failed", exc_info=True)
        return True

    def _release_scope(self):
        try:
            with self._lock:
                xl_trash.release(self.db)
                xl_want.speaking(self.db)
        except sqlite3.Error:
            LOG.warning("xl_host turn scope clear failed", exc_info=True)

    # --- 趁等他講完先找記憶 ---
    def look_early(self, body):
        """bridge 還在等他講完：現在有這幾句，先去找記憶。body 和 /receive 一樣，多一個 turn（這一輪第一則的編號）。
        只是先跑：不收件、不排隊、不記歷史。"""
        event = self.normalize(body)
        item = {"request_id": self.request_id_of(event), **event, "author": self.classify(event)}
        item["text"] = xl_commands.strip_work_prefix(item["text"])  # 和 xl_turn._merge 一樣
        if item["author"] != "owner" or str(self.cfg("ob_recall")) != "on" or xl_commands.is_cancel(item["text"]) or self._standby_on():
            return {"ok": True, "state": "skipped"}
        with self._cond:
            if self.working or any(not q.get("resumed") for q in self.queue):  # 她還在回上一則：回完「前幾句」就不一樣了
                return {"ok": True, "state": "busy"}
        state = self.early.begin(item, str(body.get("turn") or item["message_id"])[:200])
        self.stats[f"recall_early_{state}"] += 1
        return {"ok": True, "state": state}

    def recall_inputs(self, item):
        """這一則等一下會拿什麼去找記憶（_run_turn 那一段的先看版：只讀，不換代、不記）。"""
        base = self.session_for(item)
        if getattr(self.brain, "profile", None) == "main" and xl_guard.use_backup_now(self.db, self.clock())[0]:
            base = xl_guard.backup_session(base)
        rotation = self.rotation
        swap = bool(rotation.reason(base))  # 這一句要換代：新的會話什麼都還沒帶過
        seen = () if swap else self._carried.all(xl_rotate.label(base, rotation.generation(base)), "recall")
        return _recall_ask(self, self.prompt_for(item), seen, _hush_lead(self, item)[1], self._last_said(item, base))

    def recall_search(self, asked, think, trace):
        return _recall_search(self, asked, think, trace)

    def recall_timed(self, item, **values):
        if self.times is not None:
            self.times.mark(item["request_id"], **values)

    def _last_said(self, item, base):
        """上次講話的原話（算隔了多久、聊到哪）：主腦和備援兩邊、換代前的都算；xl-host 重開過就從交件匣補。"""
        rotation = self.rotation
        if not hasattr(rotation, "catch_up"):
            return ()
        other = base.replace(xl_guard.BACKUP_SESSION_PREFIX, xl_guard.MAIN_SESSION_PREFIX, 1) \
            if base.startswith(xl_guard.BACKUP_SESSION_PREFIX) else xl_guard.backup_session(base)
        said = rotation.catch_up(base, other, whole=True, rid=item["request_id"])
        if said or base in self._kept_given:  # 他打過 /new 的不往回找
            return said
        return _turns_kept(self, item, self.born - BACKUP_LOOKBACK * 7, self.born)

    def _ask_again(self, turn, first, call, *, backup=False):
        """同一個會話再請她回一次（她選 [SILENT]、
        只按表情都有字，不會走到這裡）。還是沒有：這一輪沒動過手就當失敗（error_class＝empty，主腦的話可以換備援）；
        動過手就維持「做完了、話沒寫出來」，不整輪重跑。只記結束原因和數字，不記內容。"""
        usage = first.get("usage") if isinstance(first.get("usage"), dict) else {}
        LOG.warning("xl_host empty reply rid=%s model=%s finish=%s in=%s out=%s tool_calls=%s; asking once more",
                    turn["request_id"], first.get("model"), first.get("finish") or "-", usage.get("input"),
                    usage.get("output"), first.get("tool_calls") or len(first.get("tools_called") or ()))
        self.stats["empty_again"] += 1
        again = dict(call({**{k: v for k, v in turn.items() if k != "rotated"}, "prompt": EMPTY_NOTE,
                           "request_id": resend_id(turn["request_id"], "e1")}) or {})
        if self.turn is not None:  # 空的那次也花了錢
            self.turn._record({**first, "backup": backup})  # noqa: SLF001
        again["tools_called"] = [*(first.get("tools_called") or ()), *(again.get("tools_called") or ())]
        again["tool_calls"] = (first.get("tool_calls") or 0) + (again.get("tool_calls") or 0)
        again["said"] = [*(first.get("said") or ()), *(again.get("said") or ())]
        trace = [*(first.get("trace") or ()), *(again.get("trace") or ())]
        if trace:
            again["trace"] = trace[:xl_work.TRACE_FULL]
        if again.get("gave_way"):
            return again
        if again.get("ok") and str(again.get("text") or "").strip():
            return again
        self.stats["empty_twice"] += 1
        if xl_work.acted(again):
            return {**again, "ok": True, "text": ""}
        if again.get("ok") or again.get("busy") or again.get("rotate"):
            again = {k: v for k, v in again.items() if k not in ("busy", "rotate")}
            again.update(ok=False, error="empty_reply", error_class=xl_guard.EMPTY)
        return again

    def _ask_rest(self, turn, first, call):
        """做完事沒有再寫字：告訴她他收到哪一段，還有沒有話要說由她決定。沒問成就照原本那樣，不當失敗。"""
        self.stats["rest_again"] += 1
        last = " ".join(str(first["said"][-1]).split())
        note = REST_NOTE.format(last=last if len(last) <= 60 else last[:60] + "…")
        again = dict(call({**{k: v for k, v in turn.items() if k != "rotated"}, "prompt": note,
                           "request_id": resend_id(turn["request_id"], "e1")}) or {})
        if self.turn is not None:  # 前面那次的花費也記
            self.turn._record(first)  # noqa: SLF001
        did = _with_did(_did(first), again)
        did["said"] = [*first["said"], *(again.get("said") or ())]
        if again.get("gave_way") or again.get("ok") and str(again.get("text") or "").strip():
            return did
        return {**first, **{k: did[k] for k in ("tools_called", "tool_calls", "trace", "said")}, "usage": again.get("usage") or {}}

    def _keep_evidence(self, rids, session, *, core="", recall="", parts=()):
        """記下這輪送出前核對要用的證據。核心、召回同一個會話只帶一次，之後幾輪照樣算證據。"""
        with self._lock:
            if core:
                self._core_text[session] = core
                self._core_text.move_to_end(session)
            if recall:
                kept = self._recall_texts.setdefault(session, collections.deque(maxlen=EVIDENCE_RECALLS))
                kept.append(recall)
                self._recall_texts.move_to_end(session)
            for store in (self._core_text, self._recall_texts):
                while len(store) > EVIDENCE_SESSIONS:
                    store.popitem(last=False)
            evidence = tuple(x for x in (self._core_text.get(session, ""), *self._recall_texts.get(session, ()),
                                         *parts) if str(x or "").strip())
            for rid in {str(r) for r in rids if r}:
                self._turn_evidence[rid] = evidence
                self._turn_evidence.move_to_end(rid)
            while len(self._turn_evidence) > EVIDENCE_TURNS:
                self._turn_evidence.popitem(last=False)

    def turn_evidence(self, request_id):
        """這輪帶給她的記憶段（送出前核對的證據）；沒有回 ()。"""
        with self._lock:
            return self._turn_evidence.get(str(request_id), ())

    def rotate(self, base=MAIN_SESSION):
        """他打 /new：主會話下一句換代。桌寵、#夥伴、#設定 共用主會話，所以一起換。"""
        base = str(base or MAIN_SESSION)
        self.rotation.request(base)
        if hasattr(self.rotation, "part"):
            self.rotation.part(base, xl_guard.backup_session(base))
            self._kept_given.update((base, xl_guard.backup_session(base)))
        self.stats["rotate_request"] += 1
        return {"ok": True, "base": base, "next": xl_rotate.label(base, self.rotation.generation(base) + 1)}

    def process_one(self):
        """從佇列拿一則、叫大腦、把泡泡放進送出帳。佇列空回 False。"""
        with self._cond:
            if not self.queue:
                return False
            item = self.queue.popleft()
            rid = item["request_id"]
            self.working[rid] = self.clock()  # 想的時候同一則再來，不當成已結束
            self.tasks.begin(item)
            if item.get("resumed") and rid in self.reply_to:  # 他插話是在這之前的事：接下來這段不算被打斷
                self.reply_to[rid]["since"] = self.clock()
        paused = False
        try:
            began = self.clock()
            item = self._gather(item)
            waited = self.clock() - began
            if waited > 0.05:  # 長文分段貼上：這裡又等了他一下
                self._time("add", item["request_id"], held=waited)
                self._time("mark", item["request_id"], gathered=self.clock())
            if self.turn is not None:
                item = self.turn.before(self, item)  # 連發合併（只併已排著的，不另外等）
            if self.times is not None:
                self.times.merged(item["request_id"], item.get("merged_ids") or ())
                self._time("once", item["request_id"], begun=self.clock())
                if item.get("resumed"):
                    self._time("mark", item["request_id"], kind="more")
            with self._cond:  # 連發合併後換成另一個 request_id：開始時間沿用第一則
                self.working.setdefault(item["request_id"], self.working.get(rid) or self.clock())
            self.tasks.merged(rid, item)
            result = self.think(item)
            paused = bool(result.get("gave_way")) and self._pause(item, result)
            if not result.get("gave_way"):
                self._answer(item, result)
        finally:
            self.early.forget(item)
            with self._cond:
                self.working.pop(rid, None)
                self.working.pop(item["request_id"], None)
            if not paused:
                self._inbox(item["request_id"])
                self._lives.pop(item["request_id"], None)
                self._held.pop(item["request_id"], None)
            if self.turn is not None:
                self.turn.release(item)
            self.tasks.end(item, paused)
        return True

    def _pause(self, item, result):
        """她先停下來回他：手上這件放回佇列，排在他的話後面；那次的授權、附件、做過的事都跟著它。
        他說的是「算了」就到這裡為止。回有沒有放回去。"""
        rid = item["request_id"]
        self._delivered(item, result, "")
        if self.turn is not None:
            self.turn._record(result)  # noqa: SLF001
        with self._cond:  # 他這一秒說算了：要嘛算這一輪的，要嘛在佇列裡找得到
            dropped = self.turn is not None and self.turn.release(item)
            if not dropped:
                self._put_in_line({**item, "resumed": int(item.get("resumed") or 0) + 1, "did": _did(result), "left_queued": ()})
                self._cond.notify_all()
        if dropped:
            self.stop_paused({**item, "did": _did(result)})
            self.turn._void(self, item, result)  # noqa: SLF001
            self._close(rid)
            return False
        self.stats["gave_way"] += 1
        LOG.info("xl_host: %s gives way to his new message (%d tool calls so far)", rid, int(result.get("tool_calls") or 0))
        return True

    def stop_paused(self, item):
        """先停下來的那件，他說算了：做到一半的事記一筆取消，之後她查得到。"""
        rid = item["request_id"]
        with self._lock:
            if item.get("did") and self._task_status(item, {"ok": True, "text": "", **item["did"]}) is not None:
                xl_work.cancelled(self.db, rid, now=self.clock())
            self._lives.pop(rid, None)
            self._held.pop(rid, None)

    def said_midway(self, rid, move_to=None):
        """這一則中途已經說出口的話；move_to＝併進他後來那則了，話也跟過去。"""
        said = list(self._lives.get(rid, ()))
        if move_to and said:
            self._lives[move_to] = [*said, *self._lives.get(move_to, ())]
            self._lives.pop(rid, None)
        return said

    def _keep_midway(self, item, result):
        """最後沒有別的話（或出錯），可是中途說過：那幾句照樣寫進歷史。"""
        said = self.said_midway(item["request_id"])
        if said and self.turn is not None:
            self.turn.answered(item, "\n\n".join(said), result)
        return bool(said)

    def _close(self, request_id):
        """這一輪結束、而且不會有任何泡泡（不說話、別人的失敗、被併進別則）：讓薄轉接層停掉「輸入中…」。"""
        with self._cond:
            self.closed.append(request_id)
            self._cond.notify_all()

    def _closed_for(self, channel=None):
        prefix = f"{REQUEST_PREFIX}{channel}-" if channel else REQUEST_PREFIX
        return [rid for rid in self.closed if rid.startswith(prefix)]

    def take_closed(self, channel=None):
        """拿走（某個入口）結束了但沒有泡泡的 request_id。"""
        with self._cond:
            out = self._closed_for(channel)
            for rid in out:
                self.closed.remove(rid)
            return out

    def _paste_cfg(self, sender):
        import line_deliver  # noqa: PLC0415 - 分段貼上的設定和舊路徑同一組（設定頁「📨 送達」）
        out = {}
        for name in ("paste_merge", "paste_wait", "paste_min"):
            try:
                out[name] = line_deliver.setting(self.db, sender, name) if self.db is not None else None
            except Exception:  # noqa: BLE001 - 讀不到就用預設
                out[name] = None
            out[name] = out[name] or line_deliver.SETTINGS[name][2]
        return out

    def _gather(self, item):
        """他一次貼很長的東西，Discord 會拆成好幾則。長的純文字先等他貼完，連續的幾則併成一則再想。
        規則和舊路徑共用（line_deliver.paste_run／paste_left；設定也是同一組 paste_merge／paste_wait／paste_min）。"""
        import line_deliver  # noqa: PLC0415
        if item.get("author") != "owner" or item.get("resumed") or item.get("attachments") or not line_deliver.plain_text(item.get("text")):
            return item
        cfg = self._paste_cfg(item["sender"])
        if cfg["paste_merge"] != "on" or len(item["text"]) < int(cfg["paste_min"]):
            return item
        wait = float(cfg["paste_wait"])

        def run():
            with self._cond:
                later = [e for e in self.queue if not e.get("resumed") and (e["channel"], e["chat"], e["sender"]) ==
                         (item["channel"], item["chat"], item["sender"])]
            return line_deliver.paste_run(
                [item, *later], lambda e: not e.get("attachments") and line_deliver.plain_text(e.get("text")),
                lambda e: e.get("at") or 0.0, 2 * wait)

        # 兩個時鐘都看：self.clock（帳上時間，測試可以快轉）和真實時間（避免假時鐘不動時一直等）；
        # 任一個說「等夠了」就停。最多等 PASTE_CAP 秒（和舊路徑一樣）。
        started, real = self.clock(), time.monotonic()
        while not self._stop.is_set():
            rows = run()
            left = min(line_deliver.paste_left(max(e.get("at") or 0.0 for e in rows), wait, started, self.clock()),
                       line_deliver.paste_left(max(e.get("at_real") or real for e in rows), wait, real,
                                               time.monotonic()))
            if left <= 0:
                break
            self._stop.wait(min(left, 0.5))
        rows = run()
        if len(rows) == 1:
            return item
        with self._cond:
            for extra in rows[1:]:
                try:
                    self.queue.remove(extra)
                except ValueError:
                    pass
        if self.times is not None:
            self.times.merged(item["request_id"], [e["request_id"] for e in rows[1:]])
        for extra in rows[1:]:
            self._inbox(extra["request_id"])
            self._close(extra["request_id"])
        self.stats["paste_merged"] += len(rows) - 1
        text = "\n\n".join(e["text"].strip() for e in rows)
        import xl_turn  # noqa: PLC0415
        hint = xl_turn._carry_facts(item, rows[1:])
        if hint:
            item = {**item, "hint": hint}
        return {**item, "text": text[:TEXT_LIMIT], "cut_chars": max(0, len(text) - TEXT_LIMIT)}

    def _answer(self, item, result):
        rid = item["request_id"]
        turn = self.turn
        work = self._task_status(item, result)  # 交辦工作記四種狀態（不是交辦＝None）
        if not result.get("ok"):
            self._error(rid, result.get("error") or "brain_failed")
            if turn is not None and turn.failed(self, item, result):  # 記帳；他取消了就不說失敗
                if work is not None:
                    xl_work.cancelled(self.db, rid, now=self.clock())
                self._close(rid)
                return
            self._keep_midway(item, result)
            if not self._fail_line(item, result, work):
                self._close(rid)
            return
        self._note_voice(item, result)
        self._note_place(item, result)
        self._note_pending(item, result)  # 從大腦原文抓〔待確認動作〕（改寫之前）
        body, info = xl_spoken.gate(result.get("text"))
        if info["dropped"] or info["stripped"]:
            self.stats["spoken_filtered"] += 1
        self._note_unsent(item, body, info)
        body = self._take_act(item, body)  # 〔動作：…〕〔移動：…〕拿掉，交給 bridge 的桌寵做
        body, files = self._charts(item, body)
        if turn is not None:  # 送出前清理（和舊路徑同一份 finish_core）＋記帳；取消了不送
            body = turn.finish(self, item, result, body)
            if body is None:
                if work is not None:
                    xl_work.cancelled(self.db, rid, now=self.clock())
                self._close(rid)
                return
        if not body.strip() and not files:
            self._delivered(item, result, "")  # 沒送出去的原文不留在延續記憶
            said = self._keep_midway(item, result)
            if xl_spoken.SILENT.match(str(result.get("text") or "")):
                self._silent(rid)
                self._close(rid)
                return
            if said and not str(result.get("text") or "").strip():  # 該說的中途都說了
                self._close(rid)
                return
            self._error(rid, "empty_reply")
            if not self._fail_line(item, result, work):
                self._close(rid)
            return
        body = _strip_later(body)  # 舊習慣偶爾還會寫 [LATER n]：只拿掉不給他看，不再記成待辦
        self._delivered(item, result, body)  # 延續記憶記實際送出的版本
        bubbles = plan_bubbles(body, db=self.db, sender=item.get("sender"),
                               max_chars=CHANNEL_MAX_CHARS.get(item["channel"], 2000)) or ["📊"]
        self._note_whole(item, body, bubbles)
        if files:
            self.enqueue_reply(rid, bubbles, files=files)
        else:
            self.enqueue_reply(rid, bubbles)  # 沒有圖就照舊的呼叫方式（子類別覆寫的舊簽名也能用）
        if self.db is not None and item.get("author") == "owner":
            with self._lock:  # db 和 HTTP 執行緒共用，要鎖
                # 她剛跟他講過哪幾則 → 下一輪索引改成「剛聊過」（只是讓她知道，不擋她再講）
                carry = self.own_carried.pop(rid, None)
                if carry:
                    import line_ownlife  # noqa: PLC0415
                    line_ownlife.after_reply(self.db, body, state=carry)
        if turn is not None:
            turn.answered(item, "\n\n".join([*self.said_midway(rid), body]), result)  # 回完之後的事（after_answer）

    def _take_act(self, item, body):
        """她在回話最後寫的桌寵標記：拿掉（不給他看、不進封存），選到的跟著第一個泡泡交給薄轉接層（act）。
        能不能動由 bridge 的 PetRuntime.perform 判斷。"""
        import app_moves  # noqa: PLC0415
        import line_pet_act  # noqa: PLC0415
        try:
            with self._lock:
                extra = line_pet_act.saved_moves(self.db)  # 桌寵多出來、自動取名的動作
                only = app_moves.offered(self.db) if item.get("channel") == "app" else None  # 手機房間的清單
            body, picked = line_pet_act.split(body, time.time(), strict=True, extra=extra, only=only)
        except Exception as exc:  # noqa: BLE001 - 只是加分，不能擋回話
            LOG.warning("xl_host: pet act skipped (%s)", type(exc).__name__)
            return body
        if item.get("author") == "owner" and (picked["anim"] or picked["spot"]):
            with self._cond:
                self.acts[item["request_id"]] = picked
                while len(self.acts) > SEEN_CAP:
                    self.acts.popitem(last=False)
        return body

    def _note_unsent(self, item, body, info):
        """安全底線擋下她的話時，她的紀錄多一筆主題（不留原句）。遮金鑰在送出那一步做，這裡只看有沒有。"""
        if self.db is None:
            return
        import line_guard  # noqa: PLC0415
        import xl_idle  # noqa: PLC0415
        what = [name for name, hit in (("backstage", info["dropped"]), ("secret", line_guard.redact(body)[1])) if hit]
        if not what:
            return
        with self._lock:  # db 和 HTTP 執行緒共用，要鎖
            for name in what:
                xl_idle.note_unsent(self.db, name, self.clock())

    def _delivered(self, item, result, text):
        """rotation.record 在大腦回來時記的是原文；送出前清理完再換成實際送出的文字。"""
        rotation = getattr(self, "rotation", None)
        if rotation is None or not hasattr(rotation, "delivered"):
            return
        try:
            whole = "\n\n".join(x for x in (*((result or {}).get("live") or ()), text) if x)
            if rotation.delivered(self._base_of(item, result), _full_text(result), whole):
                self.stats["history_delivered"] += 1
        except Exception as exc:  # noqa: BLE001 - 換不到就留原文，不影響送出
            LOG.warning("xl_host: delivered history skipped (%s)", type(exc).__name__)

    def _note_voice(self, item, result):
        """她這輪叫了 voice_reply → 選的跟著最後一個泡泡交給薄轉接層（voice）。"""
        if self.db is None or item.get("author") != "owner":
            return
        try:
            with self._lock:  # db 和 HTTP 執行緒共用，要鎖
                want = xl_voice.picked(self.db, result.get("tools_called"))
        except sqlite3.Error as exc:
            LOG.warning("xl_host: voice pick skipped (%s)", type(exc).__name__)
            return
        if want is None:
            return
        with self._cond:
            self.voices[item["request_id"]] = want
            while len(self.voices) > SEEN_CAP:
                self.voices.popitem(last=False)

    def _note_place(self, item, result):
        """她這輪叫了 map_button → 那個地方跟著最後一個泡泡交出去（map；只有手機 App 會用）。"""
        if self.db is None or item.get("author") != "owner":
            return
        try:
            with self._lock:  # db 和 HTTP 執行緒共用，要鎖
                place = xl_map.picked(self.db, result.get("tools_called"))
        except sqlite3.Error as exc:
            LOG.warning("xl_host: map pick skipped (%s)", type(exc).__name__)
            return
        if place is None:
            return
        with self._cond:
            self.places[item["request_id"]] = place
            while len(self.places) > SEEN_CAP:
                self.places.popitem(last=False)

    def _note_whole(self, item, body, bubbles):
        """拆成好幾則的話，把沒拆的那份跟著最後一個泡泡交出去；要不要附成檔由 App 那邊照長度決定
        （拆開之後每一則都不長，到那邊才看就看不出來了）。"""
        if item.get("channel") != "app" or len(bubbles) < 2:
            return
        with self._cond:
            self.wholes[item["request_id"]] = body
            while len(self.wholes) > SEEN_CAP:
                self.wholes.popitem(last=False)

    def _note_pending(self, item, result):
        """這輪有授權碼（閘門開著、他的話）而且她列了〔待確認動作〕→ 記著，最後一個泡泡交給
        薄轉接層時一起帶（pending），由那邊記下來放「✅ 照這樣做」（PENDING 在 bridge 那個行程）。"""
        if item.get("author") != "owner" or not item.get("authz"):
            return
        try:
            import line_authz  # noqa: PLC0415
            items = line_authz.parse_pending(str(result.get("text") or ""))
        except Exception as exc:  # noqa: BLE001 - 解析不了：不放按鈕（她沒拿到授權，什麼都不會做）
            LOG.warning("xl_host: pending actions skipped (%s)", type(exc).__name__)
            return
        if not items:
            return
        with self._cond:
            self.pending_actions[item["request_id"]] = [list(pair) for pair in items]
            while len(self.pending_actions) > SEEN_CAP:
                self.pending_actions.popitem(last=False)

    def _task_status(self, item, result):
        """這一輪是交辦工作就記進 ob_work（只記他的；DSH 回 duplicate＝之前記過，不重記）。"""
        if item.get("author") != "owner" or result.get("duplicate"):
            return None
        try:
            work = xl_work.start(self.db, item, result, now=self.clock())
        except Exception as exc:  # noqa: BLE001 - 記帳壞掉不能拖垮回覆
            LOG.warning("xl_host: work ledger skipped (%s)", type(exc).__name__)
            return None
        if work is not None:
            self.stats["work_" + work["status"]] += 1
            with self._lock:  # 她做過的電腦工作也是她自己的事（db 共用，要鎖）
                line_selfmem.record_work(self.db, _principal(self), work["request_id"], work["outcome"],
                                         work["tools"], item.get("text") or "",
                                         _strip_later(result.get("text") or result.get("error") or ""), at=self.clock())
                if work["outcome"] == "done":
                    try:
                        import xl_mind  # noqa: PLC0415
                        # 只關掛在這一輪 request_id 上的那一列，不再用字面相似度關別的承諾
                        xl_mind.complete_ref(self.db, _principal(self), f"req:{work['request_id']}",
                                             src="work_done", now=self.clock())
                    except Exception as exc:  # noqa: BLE001
                        LOG.warning("xl_host: mind complete skipped (%s)", type(exc).__name__)
        return work

    def _fail_line(self, item, result, work=None):
        """大腦這輪失敗，他要看到一句（照卡在哪一步說）；別人的聊天室不說。
        交辦工作照狀態說（做到一半／還在跑／沒做成），和 ob_work 的帳一致。
        回傳有沒有放泡泡。"""
        if item.get("author") != "owner":
            return False
        if result.get("error_class") == "cap" and result.get("error"):
            lines = [str(result["error"])]
        elif work is not None and not item.get("attachments"):
            lines = [xl_work.fail_text(work)]
        else:
            import line_deliver  # noqa: PLC0415 - 只用它的固定句
            stage = "media" if item.get("attachments") else ("dsh" if result.get("tools_called") else "write")
            lines = [line_deliver.failure_text(stage, retry_hint=False)]
        note = xl_guard.fail_note(result)  # 主腦和備援都壞了：他要知道是什麼壞了
        if note:
            lines[-1] += "\n" + note
        with self._cond:
            self.voices[item["request_id"]] = False  # 程式的固定句不用她的聲音念
        self.enqueue_reply(item["request_id"], lines)
        self.stats["fail_line"] += 1
        return True

    def _silent(self, request_id):
        """[SILENT]：這輪不說話。帳上記一筆 blocked（看得出是她選擇不說，不是送失敗）。"""
        with self._cond:
            dest = self.reply_to.get(request_id)
            if dest is not None and self.db is not None:
                for key in line_outbox.reserve(request_id, dest["channel"], dest["target"], 1, sender=dest["sender"],
                                               db=self.db, now=self.clock()):
                    line_outbox.mark(key, "blocked", db=self.db, now=self.clock())
            self.stats["silent"] += 1

    def _draw(self, spec):
        """一張圖表 → 本機 PNG 路徑（line_chart 在本機畫，不叫任何模型）；畫不出來回 None。"""
        import line_chart  # noqa: PLC0415
        return line_chart.file_for(line_chart.render(spec))

    def _charts(self, item, body):
        """回覆裡的 ```chart 區塊 → 畫成圖附上。受限會話（不是他）不能畫：區塊拿掉、不畫
        （受限 profile 沒有圖表工具）。"""
        if "```" not in body:
            return body, []
        import line_chart  # noqa: PLC0415
        text, specs = line_chart.extract(body)
        if not specs:
            return text, []
        if item.get("author") != "owner":
            self.stats["chart_blocked"] += 1
            return text, []
        files = []
        for spec in specs:
            try:
                path = self._draw(spec)
            except Exception as exc:  # noqa: BLE001 - 畫不出來就只回文字
                LOG.warning("xl_host chart render failed (%s)", type(exc).__name__)
                continue
            if path:
                files.append(str(path))
        self.stats["charts"] += len(files)
        return text, files

    def flag(self, kind, request_id=""):
        """記一個要讓人知道的問題（例如送出前清理失敗、這輪沒回）；ALERT_KEEP 內 /health 會帶 alert。"""
        with self._lock:
            self.flags[str(kind)] = (self.clock(), str(request_id or ""))

    def _error(self, request_id, error):
        with self._lock:
            self.stats["brain_error"] += 1
            self.errors.append({"request_id": request_id, "error": str(error)[:200], "at": self.clock()})

    # --- 送出帳 ---
    def enqueue_reply(self, request_id, bubbles, files=()):
        """把一輪的泡泡記進 ob_outbox（pending）＋記憶體內容。回給誰只看回給表，不看別的。"""
        with self._cond:
            dest = self.reply_to.get(request_id)
            if dest is None:
                self.errors.append({"request_id": request_id, "error": "no_reply_target", "at": self.clock()})
                return []
            keys = line_outbox.reserve(request_id, dest["channel"], dest["target"], len(bubbles),
                                       sender=dest["sender"], db=self.db, now=self.clock())
            fresh = []
            for seq, (key, text) in enumerate(zip(keys, bubbles)):
                if self.db is not None and line_outbox.state(key, db=self.db) != "pending":
                    continue  # 同一個 request_id 之前已經處理過（DSH 回 duplicate）：已送、送失敗的都不再送
                self.items[key] = {"key": key, "request_id": request_id, "seq": seq, "total": len(keys),
                                   "channel": dest["channel"], "target": dest["target"], "text": text,
                                   "sender": dest["sender"], "author": dest.get("author", "unknown"),
                                   "received_at": dest.get("at"), "since": dest.get("since"),
                                   "files": list(files) if seq == len(keys) - 1 else [],  # 圖附在最後一個泡泡
                                   "state": "pending", "handed_at": None}
                fresh.append(key)
            if fresh:
                self.groups[request_id] = fresh
                self._time("once", request_id, queued=self.clock())
            elif keys:  # 這一輪帳上早就送過（或送失敗）了，一個都不再送 → 讓 bridge 收尾、停「輸入中…」
                self._close(request_id)
            self.stats["bubbles"] += len(fresh)
            self._cond.notify_all()
            return fresh

    def _ready(self, channel):
        """每一組只放第一個還沒送的泡泡（上一則 ok 才放下一則）。中途說的話（~m1、~m2…）和最後那段照先後一組一組放。"""
        out, begun = [], set()
        for request_id, keys in self.groups.items():
            turn = request_id.partition("~m")[0]
            if turn in begun:
                continue
            begun.add(turn)
            for key in keys:
                item = self.items.get(key)
                if item is None:
                    continue
                if item["state"] == "pending" and (channel is None or item["channel"] == channel):
                    out.append(item)
                break  # 這一組前面那則還在送（或剛被拿走）：後面的先不放
        return out

    def take(self, channel=None, wait=0.0):
        """長輪詢：有可以送的就立刻回，沒有就等到 wait 秒（上限 25）。拿到的標成 sending。"""
        wait = max(0.0, min(float(wait or 0), POLL_CAP))
        deadline = time.monotonic() + wait
        with self._cond:
            self._sweep_locked()
            for key, item in list(self.overdue.items()):
                # 送的人又回來拿了＝上一則他已經處理完，只是沒回報到（回報丟了、重開過）：那一則不重送，後面的照順序放
                if channel is None or item["channel"] == channel:
                    self.overdue.pop(key)
                    self._unpark(item["request_id"])
            while True:
                self._sweep_locked()
                ready = self._ready(channel)
                if ready or self._stop.is_set() or self._closed_for(channel):
                    break
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._cond.wait(min(left, 1.0))
            out = []
            for item in ready:
                if self.db is not None and not line_outbox.mark(item["key"], "sending", db=self.db, now=self.clock()):
                    self._drop(item["key"])  # 帳上已經不是 pending（別人送過、被擋）：不送
                    continue
                item["state"], item["handed_at"] = "sending", self.clock()
                handed = {k: item[k] for k in ("key", "request_id", "seq", "total", "channel", "target", "text",
                                               "sender", "author", "received_at", "files")}
                if item.get("since"):  # 先停過、接著做的那件：從這時候算有沒有被他打斷
                    handed["since"] = item["since"]
                act = self.acts.pop(item["request_id"], None)  # 第一個交出去的泡泡帶著
                if act:
                    handed["act"] = act
                if item["seq"] >= item["total"] - 1:  # 〔待確認動作〕跟著最後一個泡泡
                    pending = self.pending_actions.pop(item["request_id"], None)
                    if pending:
                        handed["pending"] = pending
                    if item["request_id"] in self.voices:
                        handed["voice"] = self.voices.pop(item["request_id"])
                    whole = self.wholes.pop(item["request_id"], None)
                    if whole:
                        handed["whole"] = whole
                    place = self.places.pop(item["request_id"], None)
                    if place:
                        handed["map"] = place
                out.append(handed)
            self.stats["handed"] += len(out)
            return out

    def ack(self, key, ok, result=None, ids=None, paced=0.0):
        """paced：送這一則時刻意等了幾秒（讀、打字），只給計時用。
        薄轉接層回報。只有 ok 是 True 才算送到；其他一律照 result，而且同一組後面還沒放出去的泡泡全部取消（not_sent），
        文字交回薄轉接層排重試：not_sent 連這則一起，unknown 只交回後面的。
"""
        with self._lock:
            item = self.items.get(key) or self.overdue.get(key)
        out = self._ack(key, ok, result)
        if item is not None and self.times is not None and out.get("state") == "sent":
            self.times.spoke(item["request_id"], self.clock(), len(item["text"]), float(paced or 0.0))
        if isinstance(out, dict) and out.get("ok") and out.get("state") in ("sent", "not_sent", "unknown", "blocked"):
            try:
                state = "carried" if result == CARRIED else out["state"]
                with xl_sqlite.hold(self.db):  # HTTP 執行緒的讀-改-寫，和大腦那條的寫入用同一把鎖
                    row = xl_work.on_ack(self.db, key, state, ids if isinstance(ids, (list, tuple)) else (),
                                         now=self.clock())
                if row is not None:
                    out["work"] = xl_work.shown_status(row)  # 交辦現在的狀態（xl_channel 的 #設定 通知照這個說）
            except Exception as exc:  # noqa: BLE001 - 狀態帳壞掉不能拖垮送出帳
                LOG.warning("xl_host: work ack skipped (%s)", type(exc).__name__)
            if out["state"] == "not_sent":
                out["request_id"] = xl_work.request_of(key)  # 薄轉接層重試時帶著（discord_outbox kind）
        return out

    def _ack(self, key, ok, result=None):
        with self._cond:
            item = self.items.get(key)
            if ok is not True and result == CARRIED:
                return self._carry(key, item)
            if ok is True:
                state = "sent"
            else:
                state = line_outbox.ALIASES.get(result, result) if result else "unknown"
                if state not in ("not_sent", "unknown", "blocked"):
                    state = "unknown"
            if item is not None and item["state"] != "sending":
                return {"ok": False, "key": key, "error": "not_handed_out"}
            late = item is None
            if late:
                # 已經逾時改成 unknown、或重開過：帳上照樣更正（unknown→sent／not_sent 是合法的）
                item = self.overdue.pop(key, None)
                changed = self.db is not None and line_outbox.mark(key, state, db=self.db, now=self.clock())
                if item is None:
                    return {"ok": True, "key": key, "state": state if changed else "ignored", "late": True}
                self._unpark(item["request_id"])  # 結果總算來了，後面的照下面同一套處理
            elif self.db is not None:
                line_outbox.mark(key, state, length=len(item["text"]), db=self.db, now=self.clock())
            if state == "unknown":
                self._keep_unsure(item)
            self._drop(key)
            cancelled, texts = [], []
            if state != "sent":
                cancelled = self._cancel_tail(item["request_id"], texts)
            self.stats[state] += 1
            self._cond.notify_all()
            out = {"ok": True, "key": key, "state": state, "cancelled": cancelled, **({"late": True} if late else {})}
            if state == "not_sent":
                # 確定沒送出去的（這則＋同組後面被取消的）：交回給薄轉接層放進 discord_outbox 重試，
                # 不另開一套重試。
                out["texts"] = [item["text"], *texts]
                out["sender"] = item["sender"]
            elif state == "unknown" and texts:
                # 這則不知道送到沒（不交回），但後面被取消的確定還沒送 → 交回去，接著重試
                out["texts"], out["sender"], out["request_id"] = list(texts), item["sender"], item["request_id"]
            return out

    def _carry(self, key, item):
        """
        帳上記 blocked（她沒說、不是送失敗）、後面的取消，文字交回薄轉接層（reply_pacing.carry_put）。
        後面有附件（圖表）的不留（附件不能丟）：回 error，薄轉接層照常送。鎖已經拿著（ack 裡）。"""
        if item is None or item["state"] != "sending":
            return {"ok": False, "key": key, "error": "not_handed_out"}
        tail = [self.items.get(k) for k in self.groups.get(item["request_id"], ())]
        tail = [t for t in tail if t is not None and t["state"] == "pending"]
        if item.get("files") or any(t.get("files") for t in tail):
            return {"ok": False, "key": key, "error": "has_files"}
        if self.db is not None:
            line_outbox.mark(key, "blocked", length=len(item["text"]), db=self.db, now=self.clock())
        self._drop(key)
        texts = []
        cancelled = self._cancel_tail(item["request_id"], texts, state="blocked")  # 沒說出口，不算送失敗
        self.stats["carried"] += 1
        self._cond.notify_all()
        return {"ok": True, "key": key, "state": "blocked", "cancelled": cancelled,
                "carried": [item["text"], *texts], "sender": item["sender"]}

    def _cancel_tail(self, request_id, texts=None, state="not_sent"):
        cancelled = []
        for key in list(self.groups.get(request_id, ())):
            item = self.items.get(key)
            if item is None or item["state"] != "pending":
                continue
            if self.db is not None:
                line_outbox.mark(key, state, db=self.db, now=self.clock())
            if texts is not None:
                texts.append(item["text"])
            self._drop(key)
            cancelled.append(key)
        return cancelled

    def _unpark(self, request_id):
        for key in self.groups.get(request_id, ()):
            if self.items[key]["state"] == "parked":
                self.items[key]["state"] = "pending"

    def _drop(self, key):
        item = self.items.pop(key, None)
        if item is None:
            return
        keys = self.groups.get(item["request_id"])
        if keys is not None:
            if key in keys:
                keys.remove(key)
            if not keys:
                self.groups.pop(item["request_id"], None)

    def sweep(self):
        with self._cond:
            return self._sweep_locked()

    def _keep_unsure(self, item):
        self._unsure[item["key"]] = item["text"]
        while len(self._unsure) > KEPT_TURNS:
            self._unsure.popitem(last=False)

    def _sweep_locked(self):
        """送出去超過 xlh_ack_timeout 秒沒回報的：記 unknown、不重送。同組後面的先停著（parked），不丟：
        遲到的回報來了照結果處理（送到了接著送、沒送到交給重試），或送的人又來拿東西時照順序放出去。"""
        limit = self.cfg("xlh_ack_timeout")
        now = self.clock()
        expired = [item for item in self.items.values()
                   if item["state"] == "sending" and item["handed_at"] is not None and now - item["handed_at"] > limit]
        for item in expired:
            if self.db is not None:
                line_outbox.mark(item["key"], "unknown", db=self.db, now=now)
                try:
                    with xl_sqlite.hold(self.db):  # 讀-改-寫整段上鎖
                        xl_work.on_ack(self.db, item["key"], "unknown", now=now)  # 不確定送到沒＝pending
                except Exception as exc:  # noqa: BLE001
                    LOG.warning("xl_host: work sweep skipped (%s)", type(exc).__name__)
            self._drop(item["key"])
            for key in self.groups.get(item["request_id"], ()):
                if self.items[key]["state"] == "pending":
                    self.items[key]["state"] = "parked"
            self.overdue[item["key"]] = item
            self._keep_unsure(item)
            while len(self.overdue) > SEEN_CAP:
                self._unpark(self.overdue.popitem(last=False)[1]["request_id"])
            self.stats["ack_timeout"] += 1
        return len(expired)

    # --- 心跳、狀態 ---
    def heartbeat(self, body):
        if not isinstance(body, dict):
            raise ValueError("body must be an object")
        name = safe_id(body.get("adapter") or "adapter", 40)
        with self._lock:
            self.heartbeats[name] = {"at": self.clock(), "snapshot": _clip_snapshot(body.get("snapshot") or {})}
            return {"ok": True, "adapter": name, "commands": [], "queue": len(self.queue),
                    "outbox": sum(1 for item in self.items.values() if item["state"] == "pending"),
                    "server_time": self.clock()}

    def health(self):
        backup = None
        try:
            backup = xl_guard.health(self.db, self.clock())  # 現在用備援、原因、從什麼時候
        except Exception as exc:  # noqa: BLE001 - /health 不能因為這個壞掉
            LOG.warning("health backup skipped (%s)", type(exc).__name__)
        with self._lock:
            now = self.clock()
            oldest = min(self.working.values()) if self.working else None
            age = round(now - oldest, 1) if oldest is not None else None
            stuck = age is not None and age > STUCK_AFTER
            waking = self.waking_since  # 閒時醒來（另一把鎖、不算 inflight）：redeploy 也要當成「生成中」
            alert = (["stuck"] if stuck else []) + sorted(k for k, (at, _rid) in self.flags.items()
                                                          if now - at < ALERT_KEEP)
            return {"ok": True, **build_info.fields(), "queue": len(self.queue),
                    "inflight": len(self.working), "inflight_age_s": age, "stuck": stuck,
                    "waking": 1 if waking is not None else 0,
                    "waking_age_s": round(now - waking, 1) if waking is not None else None,
                    **({"alert": alert} if alert else {}),
                    **({"backup_brain": backup} if backup else {}),
                    "pending": sum(1 for i in self.items.values() if i["state"] == "pending"),
                    "sending": sum(1 for i in self.items.values() if i["state"] == "sending"),
                    "adapters": {name: {"age_s": round(now - beat["at"], 1),
                                        "stale": now - beat["at"] > HEARTBEAT_STALE}
                                 for name, beat in self.heartbeats.items()},
                    "stats": dict(self.stats), "errors": len(self.errors),
                    "rotations": list(self.rotation.log)[-5:]}

    # --- 閒時醒來（bridge 的 line_idle 排好時間、帶事實來叫；這裡只負責叫大腦） ---
    def wake(self, body):
        """POST /wake {wake_id, kind: wake|diary, facts}。接在和他聊的那段對話，排在他的訊息後面；
        author＝owner（她自己的時間，不是別人跟她說話）。同時只醒一次（第二個直接回 busy）。
        用量記成 ownlife_idle（算進她的生活每日帳，bridge 記每日帳）。設定「醒來用自己的一段」打開就走 _wake_alone。"""
        import xl_idle  # noqa: PLC0415
        body = body if isinstance(body, dict) else {}
        wake_id = safe_id(body.get("wake_id") or "", 40)
        kind = body.get("kind") if body.get("kind") in ("wake", "diary") else "wake"
        facts = str(body.get("facts") or "")[:6000]
        images = [str(x) for x in body.get("images") or () if x]  # 剛滑到的那幾張圖（路徑）；收不收由大腦服務檢查
        if not wake_id:
            raise ValueError("wake_id is required")
        if not self._idle_lock.acquire(blocking=False):
            return dict(WAKE_BUSY)
        try:
            if self.cfg("ob_wake_own") == "on":
                return self._wake_alone(wake_id, kind, facts, images)
            return self._in_line(lambda: self._wake_here(wake_id, kind, facts, images))
        finally:
            self._idle_lock.release()

    def _in_line(self, run):
        """排進大腦那條隊伍：他的訊息都回完了才輪到。等 WAKE_QUEUE_WAIT 秒還沒輪到就算了，晚點再醒。"""
        if self._worker is None or not self._worker.is_alive():
            return run()
        job = {"run": run, "started": threading.Event(), "done": threading.Event(), "result": None}
        with self._cond:
            self._wake_job = job
            self._cond.notify_all()
        if not job["started"].wait(WAKE_QUEUE_WAIT):
            with self._cond:
                if self._wake_job is job:
                    self._wake_job = None
                    return dict(WAKE_BUSY)
        while not job["done"].wait(1.0):
            if self._stop.is_set() and not self._worker.is_alive():
                break
        return job["result"] or {"ok": False, "error": "stopped"}

    def _run_wake_job(self):
        with self._cond:
            job, self._wake_job = self._wake_job, None
        if job is None:
            return
        job["started"].set()
        try:
            job["result"] = job["run"]()
        except Exception as exc:  # noqa: BLE001 - 醒來失敗不影響聊天
            LOG.exception("xl_host: wake failed")
            job["result"] = {"ok": False, "error": type(exc).__name__}
        finally:
            job["done"].set()

    def _wake_here(self, wake_id, kind, facts, images=()):
        """接在和他聊的那段對話裡醒來。standby 開著就不醒。"""
        import xl_idle  # noqa: PLC0415
        if self._standby_on():
            return dict(WAKE_BUSY)
        base, rid = MAIN_SESSION, f"{REQUEST_PREFIX}idle-{wake_id}"
        item = {"author": "owner", "channel": (self._base_item.get(base) or {}).get("channel") or "discord",
                "sender": self.sender, "request_id": rid, "text": "", "images": list(images)}
        self.waking_since = self.clock()
        try:
            prompt = xl_idle.wake_prompt(facts, kind, one_talk=True)
            session, result = self._wake_turn(item, base, prompt, facts, rid)
            if result.get("rotate") or (xl_rotate.long_input(result) and not result.get("tools_called")
                                        and self.rotation.resend(base, role="wake")):
                session, result = self._wake_turn(item, base, prompt, facts, resend_id(rid))  # 換新的一段再醒一次，只這一次
            self.stats["idle_wakes"] += 1
            return self._wake_answer(session, result)
        finally:
            self.waking_since = None

    def _wake_turn(self, item, base, prompt, facts, rid):
        """醒來的一輪：換代、換代便條、核心層、備援那邊聊的，都和聊天同一套；沒有他的話，也就沒有授權、沒有召回。"""
        import xl_idle  # noqa: PLC0415
        self._prepare_handoff(item, base)
        until = self.rotation.forced_info(base).get("to")
        session, why = self.rotation.session(base)
        said, carried = "", set()
        if why:
            self._persona_generation()
            said, carried = self._talk_copy(item, base, why, until)
            self.stats["rotated"] += 1
        handoff = self.rotation.take_handoff(base, said, *self._not_copied(item, base, why)) if why else ""
        missed, missed_done = self._other_side(item, base, backup=None, whole=False, carried=carried) \
            if getattr(self.brain, "profile", None) == "main" else ("", None)
        if why or self.rotation.first_turn(base):
            self._core_due[base] = session
            self._said_lines.drop(session)
        lines, place, opening = self._said_lines.get(session)
        core, due = "", self._core_due.get(base) == session
        front = xl_front.lead(self, session, lines, self.clock(), fresh=due)
        if due:
            core = _core_lead(self, item, self.clock(), front)
            xl_notes.remember(core, lines)
        core = "\n\n".join(x for x in (core, front.text) if x)
        note = xl_notes.fresh(xl_idle.wake_note(self.db, _principal(self)), lines)
        xl_notes.remember(facts, lines)
        self._keep_evidence((rid, item["request_id"]), session, core=core if due or front.every else "", parts=(missed, facts, front.text))
        text = "\n\n".join(x for x in (core, handoff, missed, note, xl_notes.CLOCK_HELP if opening else "", prompt) if x)
        turn = {"request_id": rid, "session_id": session, "author": "owner", "prompt": text, "channel": item["channel"],
                "test": False, "round": "wake", **({"images": item["images"]} if item.get("images") else {}), **({"rotated": why} if why else {})}
        result = self._call_brain(turn)
        result = result if isinstance(result, dict) else {}
        self._idle_usage(result)
        if result.get("gave_way"):
            self.stats["wake_gave_way"] += 1
        self.rotation.record(base, prompt, {**result, "text": "\n\n".join(result.get("said") or ())} if result.get("gave_way") else result,
                             rid=rid, role="wake")
        if result.get("images"):
            self.rotation.drop_images(base)
        if result.get("ok"):
            if missed_done:
                missed_done()
            front.save(self, session)
            if self._core_due.get(base) == session:
                self._core_due.pop(base, None)
            self._said_lines.put(session, lines, place, self.clock())
        if result.get("compaction"):
            self._compacted(session)
        return session, result

    def _compacted(self, session):
        """引擎把這個會話前面的對話濃縮過：說過一次就不重複的，下一輪再帶。"""
        self._said_lines.drop(session)
        xl_front.again(self, session)
        self._carried.put(session, xl_skills.CARRIED, ["-"], self.clock(), only=True)

    @staticmethod
    def _wake_answer(session, result):
        return {"ok": bool(result.get("ok")), "session": session, "text": str(result.get("text") or "")[:2000],
                "tools_called": list(result.get("tools_called") or [])[:60], "usage": result.get("usage") or {},
                "model": result.get("model") or "", "error": str(result.get("error") or "")[:200],
                "busy": bool(result.get("busy")), "gave_way": bool(result.get("gave_way")), "gave_why": str(result.get("gave_why") or ""),
                "images": int(result.get("images") or 0)}

    def _wake_alone(self, wake_id, kind, facts, images=()):
        """每次醒來自己的會話（idle profile，obi-xl-idle-YYYYMMDD-HHMMSS），和聊天分開上鎖：聊天不等閒時。"""
        import xl_idle  # noqa: PLC0415
        try:
            stamp = self.clock()
            self.waking_since = stamp
            day = time.strftime('%Y%m%d', time.localtime(stamp))
            # 醒來一次一個新會話。整天同一個會話時，她看著自己前幾次「這次先休息」就照著寫下去。
            # 今天做過、說過、想做的由醒來的事實帶進來，不靠會話裡的舊回覆；一次一個會話也就不用換代、不用寫便條。
            session = f"{xl_idle.SESSION}-{day}-{time.strftime('%H%M%S', time.localtime(stamp))}{self._idle_suffix(day)}"
            turn = {"prompt": xl_idle.wake_prompt(facts, kind), "session_id": session, "profile": xl_idle.PROFILE,
                    "request_id": f"{REQUEST_PREFIX}idle-{wake_id}", "author": "owner",
                    "round": "wake", **({"images": list(images)} if images else {})}
            try:
                result = self.brain.run(turn) or {}
            except Exception as exc:  # noqa: BLE001 - 醒來失敗不影響聊天
                LOG.warning("xl_host: idle wake failed (%s)", type(exc).__name__)
                result = {"ok": False, "error": type(exc).__name__}
            self._idle_usage(result)
            self.stats["idle_wakes"] += 1
            return self._wake_answer(session, result)
        finally:
            self.waking_since = None

    def _idle_usage(self, result):
        """閒時會話的用量記成 ownlife_idle（算進她的生活每日帳）。"""
        import xl_idle  # noqa: PLC0415
        result = result if isinstance(result, dict) else {}
        if not result.get("usage") or result.get("duplicate"):
            return
        try:
            import dsh  # noqa: PLC0415
            with line_usage.purpose(xl_idle.PURPOSE), line_usage.task("idle"):
                dsh.report_usage({"usage": result.get("usage"), "model": result.get("model")})
        except Exception as exc:  # noqa: BLE001
            LOG.warning("xl_host: idle usage record skipped (%s)", type(exc).__name__)

    def _idle_suffix(self, day):
        """退回後閒時會話的名字帶 -r<change_id>（force_rotate 的 sessions 有 idle），當天都帶、隔天拿掉，
        看得出是退回之後的醒來（每次醒來本來就是新會話）。同一個 change_id 只記一次。"""
        try:
            info = self._force_flag("idle")
            if info:
                self._mark_forced("idle", info, day=day)
                self.stats["force_rotate_idle"] += 1
                LOG.info("xl_host force rotate idle change_id=%s", info["change_id"])
            done = xl_selfchange.flag(self.db, "force_rotate_done:idle") if self._ledger_ok() else None
            done = json.loads(done) if done else {}
            if done.get("day") == day and done.get("change_id") is not None:
                return f"-r{done['change_id']}"
        except (ValueError, TypeError, AttributeError, sqlite3.Error) as exc:
            LOG.warning("xl_host: idle force_rotate skipped (%s)", type(exc).__name__)
        return ""

    # --- 測試入口 ---
    def test_inbound(self, body):
        """本機測試：假訊息直接叫大腦（另一個會話），同步回泡泡和格式檢查；不進佇列、不寫送出帳、不記最近聊天。"""
        body = body if isinstance(body, dict) else {}
        event = self.normalize({"channel": "discord", "chat": "test", "sender": "test",
                                "message_id": f"t{int(self.clock() * 1000)}{secrets.token_hex(3)}", **body})
        author = body.get("author") if body.get("author") in line_audience.AUTHORS else "owner"
        item = {"request_id": f"{REQUEST_PREFIX}test-{safe_id(event['message_id'], 90)}", **event, "author": author}
        started = time.monotonic()
        result = self.think(item, test=True)
        body, info = xl_spoken.gate(result.get("text")) if result.get("ok") else ("", {})
        bubbles = split_bubbles(body, max_chars=CHANNEL_MAX_CHARS.get(event["channel"], 2000)) if result.get("ok") else []
        problems = check_bubbles(bubbles, event["channel"]) if result.get("ok") else [f"大腦失敗：{result.get('error')}"]
        if result.get("ok") and (info.get("dropped") or info.get("stripped")
                                 or INTERNAL_MARKS.search(str(result.get("text") or ""))):
            # 測試入口要看得到「大腦原文其實寫了內部記號」，即使正文關卡已經拿掉、使用者不會看到
            problems.append(f"大腦原文有內部記號（正文關卡拿掉 {info.get('dropped', 0)} 句、"
                            f"{info.get('stripped', 0)} 處）")
        return {"ok": not problems, "request_id": item["request_id"], "bubbles": bubbles, "problems": problems,
                "seconds": round(time.monotonic() - started, 2), "usage": result.get("usage") or {},
                "model": result.get("model")}

    # --- 背景執行緒 ---
    def start(self):
        if self._worker is None:
            self._worker = threading.Thread(target=self._work, name="xl-host-brain", daemon=True)
            self._worker.start()
            self._sweeper = threading.Thread(target=self._sweep_loop, name="xl-host-sweep", daemon=True)
            self._sweeper.start()
        return self

    def stop(self):
        self._stop.set()
        with self._cond:
            self._cond.notify_all()
        for thread in (self._worker, self._sweeper):
            if thread is not None:
                thread.join(timeout=5)
        if self.recall_sem is not None:  # 語意模型的子程序一起關
            self.recall_sem.close()

    def _work(self):
        while not self._stop.is_set():
            with self._cond:
                while not self.queue and self._wake_job is None and not self._stop.is_set():
                    self._cond.wait(1.0)
            if self._stop.is_set():
                break
            try:
                if self.queue:  # 他的訊息先
                    self.process_one()
                else:
                    self._run_wake_job()
            except Exception:  # noqa: BLE001
                LOG.exception("xl_host worker error")

    def _prepare_soon(self):
        """請她寫便條要十幾秒，不佔住 sweep：另開一條背景執行緒，一次一條。"""
        if self._preparer is not None and self._preparer.is_alive():
            return

        def run():
            try:
                self.prepare_rotation()
            except Exception:  # noqa: BLE001 - 備不好就等下一次；真的要換時原話照帶
                LOG.exception("xl_host prepare rotation error")
        self._preparer = threading.Thread(target=run, name="xl-host-note", daemon=True)
        self._preparer.start()

    def _sweep_loop(self):
        beat = looked = quiet = time.monotonic()
        while not self._stop.wait(1.0):
            try:
                self.sweep()
                if self.times is not None:
                    self.times.finish(self._time_going)
                if self.recall_sem is not None and time.monotonic() - looked >= EMBED_CHECK_EVERY:
                    looked = time.monotonic()
                    self.recall_sem.tend()
                if time.monotonic() - quiet >= PREPARE_EVERY:
                    self._prepare_soon()
                    quiet = time.monotonic()
                if time.monotonic() - beat >= ALIVE_EVERY:
                    beat = time.monotonic()
                    with self._lock:
                        self.rotation.alive()
            except Exception:  # noqa: BLE001
                LOG.exception("xl_host sweep error")


# ---------- HTTP ----------
def load_or_create_token(path=None) -> str:
    path = Path(path) if path is not None else TOKEN_PATH
    try:
        token = path.read_text(encoding="utf-8").strip()
        if len(token) >= 32:
            return token
    except OSError:
        pass
    token = secrets.token_urlsafe(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(token + "\n", encoding="utf-8")
    return token


class HostHandler(BaseHTTPRequestHandler):
    host: Host = None  # make_server 會換成真的
    token: str = ""
    server_version = "xl-host/0"

    def log_message(self, fmt, *args):  # noqa: D401  # 安靜：不把網址（可能有 id）印到主控台
        LOG.debug("xl_host http: " + fmt, *args)

    def _send(self, code, payload):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _allowed(self, method):
        host = (self.headers.get("Host") or "").strip().lower()
        port = self.server.server_address[1]
        if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            self._send(403, {"ok": False, "error": "forbidden host"})
            return False
        header = self.headers.get("Authorization") or ""
        scheme, _, supplied = header.partition(" ")
        if not (scheme.lower() == "bearer" and hmac.compare_digest(
                supplied.strip().encode("utf-8", "replace"), self.token.encode("utf-8"))):
            self._send(401, {"ok": False, "error": "unauthorized"})
            return False
        if method == "POST":
            media = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if media != "application/json":
                self._send(415, {"ok": False, "error": "content-type must be application/json"})
                return False
        return True

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > BODY_LIMIT:
            raise ValueError("invalid request body length")
        value = json.loads(self.rfile.read(length))
        if not isinstance(value, dict):
            raise ValueError("body must be an object")
        return value

    def do_GET(self):  # noqa: N802
        try:
            if not self._allowed("GET"):
                return
            parsed = urllib.parse.urlsplit(self.path)
            query = urllib.parse.parse_qs(parsed.query)
            if parsed.path == "/health":
                self._send(200, self.host.health())
                return
            if parsed.path == "/outbox":
                channel = (query.get("channel") or [None])[0]
                if channel is not None and channel not in CHANNELS:
                    raise ValueError(f"channel must be one of {', '.join(CHANNELS)}")
                raw = (query.get("wait") or [None])[0]
                wait = self.host.cfg("xlh_poll_wait") if raw is None else float(raw)
                items = self.host.take(channel, wait)
                self._send(200, {"ok": True, "count": len(items), "items": items,
                                 "closed": self.host.take_closed(channel)})
                return
            self._send(404, {"ok": False, "error": "not found"})
        except ValueError as exc:
            self._send(400, {"ok": False, "error": str(exc)[:300]})
        except Exception as exc:  # noqa: BLE001
            LOG.exception("xl_host GET error")
            self._send(500, {"ok": False, "error": type(exc).__name__})

    def _embed(self, body):
        """把文字算成向量給 bridge（它不再自己載模型）。"""
        texts, kind = body.get("texts"), body.get("kind")
        if not isinstance(texts, list) or len(texts) > 64 or not all(isinstance(t, str) for t in texts) \
                or kind not in ("query", "passage"):
            raise ValueError("texts (up to 64 strings) and kind are required")
        sem = self.host.recall_sem
        try:
            vectors = sem.vectors(texts, kind) if sem is not None else None
        except Exception as exc:  # noqa: BLE001 - 不走外面的 LOG.exception，免得文字進紀錄
            LOG.warning("xl_host: embed failed (%s)", type(exc).__name__)
            vectors = None
        if vectors is None:
            self._send(503, {"ok": False, "error": "down" if sem is not None else "off"})
            return
        self._send(200, {"ok": True, "vectors": vectors})

    def do_POST(self):  # noqa: N802
        try:
            if not self._allowed("POST"):
                return
            path = urllib.parse.urlsplit(self.path).path
            body = self._body()
            if path == "/early":  # 還在等他講完，先找記憶
                self._send(200, self.host.look_early(body))
                return
            if path == "/receive":
                try:
                    self._send(200, self.host.receive(body))
                except QueueFull:
                    self._send(429, {"ok": False, "error": "queue_full", "reason": "queue_full"})
                return
            if path == "/outbox/ack":
                acks = body.get("acks") if isinstance(body.get("acks"), list) else [body]
                results = []
                for entry in acks[:50]:
                    if not isinstance(entry, dict) or not isinstance(entry.get("key"), str):
                        raise ValueError("key is required")
                    paced = entry.get("paced")
                    results.append(self.host.ack(entry["key"], entry.get("ok"), entry.get("result"), entry.get("ids"),
                                                 **({"paced": paced} if type(paced) in (int, float) else {})))
                self._send(200, {"ok": True, "results": results})
                return
            if path == "/embed":
                self._embed(body)
                return
            if path == "/heartbeat":
                self._send(200, self.host.heartbeat(body))
                return
            if path == "/test-inbound":
                self._send(200, self.host.test_inbound(body))
                return
            if path == "/wake":
                self._send(200, self.host.wake(body))
                return
            if path == "/tasks":  # App「交代的事」。帶 stop 就停那一件
                stop = body.get("stop")
                self._send(200, {"ok": True, "was": self.host.tasks.stop(str(stop), str(body.get("helper") or ""))} if stop else
                           {"ok": True, "items": self.host.tasks.list()})
                return
            if path == "/rotate":
                base = body.get("base") or MAIN_SESSION
                if not isinstance(base, str) or not base.startswith("ob-xl-"):
                    raise ValueError("base must be an ob-xl- session")
                self._send(200, self.host.rotate(base))
                return
            self._send(404, {"ok": False, "error": "not found"})
        except (ValueError, json.JSONDecodeError) as exc:
            self._send(400, {"ok": False, "error": str(exc)[:300]})
        except Exception as exc:  # noqa: BLE001
            LOG.exception("xl_host POST error")
            self._send(500, {"ok": False, "error": type(exc).__name__})


def make_server(host, token, port=DEFAULT_PORT):
    """只綁 127.0.0.1。port=0 給測試用（系統挑空的埠）。"""
    handler = type("BoundHostHandler", (HostHandler,), {"host": host, "token": token})
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.daemon_threads = True
    return server


NATIVE_PACKAGE = "dsh-windows-mcp"
EXIT_NATIVE_MISSING = 3


def native_store() -> Path:
    """大腦 profile main 用的 native store（和 dsh_service.OB_NATIVE_STORE 同一個位置、同一個環境變數）。"""
    raw = os.environ.get("DSH_LINE_OB_NATIVE_STORE")
    return Path(raw) if raw else ROOT / "runtime" / "dsh-onebrain" / "native"


def line_native_package() -> Path:
    """dsh_service 另一組設定（dsh-line）用的同一份套件（dsh-windows-mcp 0.2.9）。大腦要和它同版：
    0.2.15 改成看 settings 的 defaultGrant、不再讀 state.json，複製桌面版會讓桌面工具整組被藏起來。"""
    return ROOT / "runtime" / "dsh-line" / "home" / "profiles" / "sdk" / "node_modules" / NATIVE_PACKAGE


def desktop_native_package() -> Path:
    """複製來源：線上 LINE 那份優先，沒有才用桌面版 DSH 的。"""
    line = line_native_package()
    if (line / "package.json").is_file():
        return line
    return Path(os.environ.get("USERPROFILE") or Path.home()) / ".dsh" / "profiles" / "desktop" / "node_modules" / NATIVE_PACKAGE


def _package_version(folder: Path) -> str:
    try:
        return str(json.loads((folder / "package.json").read_text(encoding="utf-8")).get("version") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def pinned_native_version(listing=None) -> str:
    """這個專案指定的版本（安裝程式也照這個檔下載）。檔案讀不到回空字串，就不比版本。"""
    try:
        items = json.loads(Path(listing or ROOT / "stack" / "setup" / "downloads.json").read_text(encoding="utf-8"))["items"]
        return next(str(item["version"]) for item in items if item["to"].endswith("/" + NATIVE_PACKAGE))
    except (OSError, ValueError, KeyError, StopIteration):
        return ""


def native_check(store=None, desktop=None, want=None) -> dict:
    """啟動檢查：native store 缺 dsh-windows-mcp，大腦第一次呼叫就會 OneBrainError startup。
    版本只跟這個專案指定的比，電腦上另外裝的桌面版 DSH 是哪一版都沒關係（那一份只當複製來源）。
    缺件時回 ok=False＋白話原因＋修法，讓看門狗日誌、/health 一眼看得出來。"""
    store = Path(store) if store is not None else native_store()
    desktop = Path(desktop) if desktop is not None else desktop_native_package()
    target = store / "node_modules" / NATIVE_PACKAGE
    if (target / "package.json").is_file():
        have, want = _package_version(target), pinned_native_version() if want is None else want
        if want and have and have != want:
            return {"ok": False, "reason": "version_mismatch", "package": str(target), "desktop": str(desktop),
                    "have": have, "want": want,
                    "message": f"大腦的 {NATIVE_PACKAGE} 是 {have or '?'}，這個專案指定的是 {want}；版本不同，桌面工具的授權方式可能不一樣。",
                    "fix": f"先把 {target} 移到 runtime/backups，再" + (
                        f'robocopy "{desktop}" "{target}" /E' if _package_version(desktop) == want else "跑一次 setup.ps1（會下載指定的版本）")}
        return {"ok": True, "package": str(target), "version": have}
    want = pinned_native_version() if want is None else want
    # 不是指定的版本就不叫人複製：裝了也過不了上面那一關
    fix = (f'robocopy "{desktop}" "{target}" /E' if (desktop / "package.json").is_file() and _package_version(desktop) in ("", want)
           else "跑一次 setup.ps1（會下載指定的版本）")
    return {"ok": False, "reason": "native_missing", "package": str(target), "desktop": str(desktop),
            "desktop_has_it": (desktop / "package.json").is_file(),
            "message": f"大腦的 native store 缺 {NATIVE_PACKAGE}（{target}），第一次呼叫會 OneBrainError startup。",
            "fix": fix}


def copy_native_from_desktop(store=None, desktop=None) -> dict:
    """只有明確給 --copy-native-from-desktop 才做：把桌面版 DSH 的套件整包複製過來（不覆蓋已經有的）。"""
    import shutil  # noqa: PLC0415
    store = Path(store) if store is not None else native_store()
    desktop = Path(desktop) if desktop is not None else desktop_native_package()
    target = store / "node_modules" / NATIVE_PACKAGE
    if (target / "package.json").is_file():
        return {"ok": True, "copied": False, "package": str(target)}
    if not (desktop / "package.json").is_file():
        return {"ok": False, "copied": False, "error": f"desktop package missing: {desktop}"}
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(desktop, target, dirs_exist_ok=True)
    return {"ok": (target / "package.json").is_file(), "copied": True, "package": str(target)}


def log_to(path):
    """--log 的檔案確實寫得進去：`__main__` 先叫過 basicConfig（或別的模組 import 時設過 root logger），
    再叫一次不加 force 會什麼都不做，線上 xl-host.log 就一直沒產生。"""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=str(path), level=logging.INFO, encoding="utf-8",
                        format="%(asctime)s %(levelname)s %(message)s", force=True)


def main(argv=None) -> int:
    """起一個 xl-host。正式由看門狗用隱藏視窗起（runtime\\xl-host\\enabled.flag 存在才起，見 LineWatchdog.ps1）。
    --db 不給就只在記憶體跑（測試用）。--brain dsh 會先做 native store 檢查，缺件就結束（代碼 3）並寫清楚怎麼修。"""
    import argparse  # noqa: PLC0415
    parser = argparse.ArgumentParser(description="xl-host")
    parser.add_argument("--port", type=int, default=None, help=f"default {DEFAULT_PORT}")
    parser.add_argument("--db", help="sqlite path holding ob_outbox (omit = memory only)")
    parser.add_argument("--owner", action="append", default=[], help="owner platform id (repeatable)")
    parser.add_argument("--owners-from-db", action="store_true", help="also read owner ids from transports/owners")
    parser.add_argument("--brain", choices=("echo", "dsh"), default="echo")
    parser.add_argument("--dsh-url", default="http://127.0.0.1:18792")
    parser.add_argument("--token-file", default=None, help=f"default {TOKEN_PATH}")
    parser.add_argument("--bridge-url", default="", help="bridge that asks her model before she replies (default: the live one, only on the default port)")
    parser.add_argument("--log", help="log file (watchdog launch is hidden, so logs go here)")
    parser.add_argument("--copy-native-from-desktop", action="store_true",
                        help="copy dsh-windows-mcp from the desktop DSH profile when the native store lacks it")
    parser.add_argument("--check", action="store_true", help="only run the startup checks and print them")
    args, extra = parser.parse_known_args(argv)
    if args.log:
        log_to(args.log)
    if not args.check:  # 啟動前的檢查不是真的啟動，而且會印在使用者的視窗裡
        LOG.info("xl-host starting (brain=%s) commit=%s", args.brain, build_info.read_commit() or "?")
    if extra:
        parser.error("unrecognized arguments: " + " ".join(extra))
    args.port = DEFAULT_PORT if args.port is None else args.port
    args.token_file = args.token_file or str(TOKEN_PATH)
    if args.brain == "dsh":
        if args.copy_native_from_desktop:
            LOG.info("native copy: %s", copy_native_from_desktop())
        check = native_check()
        if args.check:
            print(json.dumps(check, ensure_ascii=False))
            return 0 if check["ok"] else EXIT_NATIVE_MISSING
        if not check["ok"]:
            LOG.error("xlhost=native-missing %s 修法：%s", check["message"], check["fix"])
            print(json.dumps(check, ensure_ascii=False), file=sys.stderr)
            return EXIT_NATIVE_MISSING
    elif args.check:
        print(json.dumps({"ok": True, "brain": args.brain}, ensure_ascii=False))
        return 0
    db = xl_sqlite.connect(args.db) if args.db else None  # 多執行緒共用一條連線，每個呼叫上鎖
    if db is not None:  # 她讀的筆記／滑的／他分享的（line_ownlife）也要帶進大腦；和 bridge 同一個開關
        import her_log  # noqa: PLC0415
        import line_deliver  # noqa: PLC0415
        import line_ownlife  # noqa: PLC0415
        line_deliver.STANDBY_ON = lambda owner: her_log.told_standby(db, owner)
        line_ownlife.ENABLED = os.getenv("LINE_OWNLIFE", "1") != "0"
    owners = list(args.owner) + (owner_ids_from_db(db) if (db is not None and args.owners_from_db) else [])
    brain = DshTaskBrain(args.dsh_url) if args.brain == "dsh" else EchoBrain()
    import xl_after  # noqa: PLC0415
    import xl_turn  # noqa: PLC0415
    token = load_or_create_token(args.token_file)
    # 獨立行程沒有 app 的指令表：runner 不接（指令在 Discord 那邊 xl_channel.route 就留在舊路徑）。
    turn = xl_turn.TurnFlow(db=db, after_answer=xl_after.Writer(db) if db is not None else None)
    host = Host(brain, db=db, owner_ids=list(dict.fromkeys(owners)), turn=turn)
    usage_sink = None
    if db is not None:  # xl-host 接上封存用量 sink 與每月花費上限閘門
        archive_src = _archive_source(host)
        if archive_src is not None:
            import dsh  # noqa: PLC0415
            usage_sink = ArchiveUsageSink(archive_src)
            dsh.set_usage_sink(usage_sink.record_usage)
            host.times = xl_times.Times(usage_sink.put)
    if os.getenv("XL_RECALL_SEMANTIC", "1") != "0":  # 找記憶的模型只在這裡開一份，一直開著；背景先開、先算好向量
        import line_embed  # noqa: PLC0415
        import xl_recall_sem  # noqa: PLC0415
        host.recall_sem = xl_recall_sem.Semantic(line_embed.Embedder())
    if args.bridge_url or args.port == DEFAULT_PORT:  # 沙盒（別的埠）沒指定就不問，免得問到正式的 bridge
        import xl_recall_think  # noqa: PLC0415
        host.recall_think = xl_recall_think.Asker(token, args.bridge_url or xl_recall_think.BRIDGE)
    host.start()
    if host.recall_sem is not None:
        host.recall_sem.kick(lambda: _recall_pool(host), _archive_source(host))
    server = make_server(host, token, args.port)
    LOG.info("xl-host listening on 127.0.0.1:%s (brain=%s)", server.server_address[1], args.brain)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        host.stop()
        if usage_sink is not None:
            import dsh  # noqa: PLC0415
            dsh.set_usage_sink(None)
            host.times.finish()
            usage_sink.close()
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(main())
