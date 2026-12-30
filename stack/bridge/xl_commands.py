"""大腦入口（xl-host）的指令表：每個指令寫成一列資料，xl-host 查表分流。

為什麼是表：舊 bridge 的 `app.process_turn` 一路 if 下去（約 40 處），收發站只要知道「這句是不是指令、
要不要叫大腦」。表裡每一列＝一個舊分支：編號、怎麼認、走哪條道、舊程式在哪。

道（kind）：
- fast：確定性指令（卡片、開關、查詢、記住、提醒…）。xl-host 直接回，不叫大腦、不排在主會話後面、
  不寫進主會話歷史、不 followup。
- helper：分派是確定的，但會在背景叫別的模型（深查 /deep <問題>）。不進主會話。
- brain：交給主會話（DSH 一個大腦）。/dsh <工作>、/task 等的下一句、追問按鈕送回來的句子。

- shell：薄轉接層自己處理（Discord Modal、slash、/pair 配對、常駐控制台），不會進 xl-host，列出來只為了逐條勾。

抄誰：OpenClaw 的 command registry（指令先比對、命中就不進 agent loop）、微信橋（cc-connect）的
`/` 指令在 bridge 層攔截；出處見 stack/third_party/NOTICES.md。

這裡只判斷，不執行：真正的處理沿用舊程式（xl_turn 的 runner 叫 `app.process_turn` 的指令分支），
邏輯只有一份，舊路徑和新路徑回一樣的東西。
"""
import re
from dataclasses import dataclass, field

from her_name import HER
import line_authz
import line_care
import line_feedback
import line_menu
import line_panels
import line_schedule
import line_voice
import research

FAST, HELPER, BRAIN, SHELL = "fast", "helper", "brain", "shell"
KINDS = (FAST, HELPER, BRAIN, SHELL)

RESULT_LABEL = "看結果"  # app.RESULT_LABEL（打字和按鈕一樣）
REMEMBER_PREFIXES = ("記住：", "記住:")
# 他中途說「算了」——只有這一輪還在想的時候才算取消；沒有在跑的輪就照一般聊天
CANCEL_TURN_WORDS = ("算了", "不用了", "算了不用了", "取消", "先不用了", "不用了謝謝", "停", "停下來")
_CANCEL_TRIM = re.compile(r"[\s，,。.!！~～啦啊喔哦欸]+$")
_CANCEL_PUNCT = re.compile(r"[\s，,、。.!！~～]+")  # 「算了，不用了」「算了 不用了」：中間的標點空白不算


def _head(text):
    return text.partition(" ")[0]


def _arg(text):
    return text.partition(" ")[2].strip()


@dataclass(frozen=True)
class Command:
    id: str            # 表裡的名字
    parity: str        # 編號
    kind: str          # fast／helper／brain／shell
    test: object       # test(text) -> bool；text 已經 strip
    legacy: str        # 舊程式在哪（app.py 分支），報告和測試對照用
    samples: tuple = ()  # 測試用的代表句（每一條都要有）
    room: str = HER   # Discord 回在哪個頻道：夥伴／設定
    note: str = ""
    needs: tuple = field(default=())  # 處理時要用到的東西（host＝功能宿主／dsh），只做說明


def _deep_fast(text):
    low = text.lower()
    return (low in research.COMMANDS or research.parse_switch(text) is not None
            or low == f"{line_menu.DEEP_PANEL} ask")


def _deep_question(text):
    if _deep_fast(text):
        return False
    return research.is_command(text)


def _dsh_fast(text):
    return (text in line_menu.DSH_COMMANDS or text == f"{line_menu.DSH_PANEL} new"
            or _head(text) in line_menu.DSH_SWITCH_PANELS)


TABLE = (
    Command("postback_bad", "C1", FAST, lambda t: t.startswith(line_menu.POSTBACK_PREFIX)
            and line_menu.postback_prompt(t) is None,
            "transport.py:461-477 白名單外的 postback 直接丟", ("buddy:/rm -rf",),
            note="白名單內的 postback 先換成指令再查表（normalize），白名單外的回一句失效、不叫大腦"),
    Command("menu", "C2", FAST, lambda t: t in (line_menu.MENU_PANEL, line_menu.MORE_PANEL, "/選單"),
            "app.py process_turn MENU_PANEL／MORE_PANEL", ("/menu", "/more"), room="設定"),
    Command("help", "C3", FAST, lambda t: t == line_menu.HELP_PANEL,
            "app.py process_turn HELP_PANEL（Discord 用 discord_routes.help_text）", ("/help",), room="設定"),
    Command("new_chat", "C4", FAST, lambda t: t == line_menu.NEW_CHAT,
            "app.py process_turn NEW_CHAT", ("/new",),
            note="清暫存附件和等下一句；大腦主會話下一句換代（Host.rotate，三個入口共用一起換）"),
    Command("models", "C5", FAST, lambda t: _head(t) in (line_menu.MODELS_PANEL, line_menu.MODEL_PANEL,
                                                         line_menu.REASONING_PANEL),
            "app.py process_turn /models、/model、REASONING_PANEL", ("/models", "/model", "/model -", "/reasoning"),
            room="設定", needs=("host",)),
    Command("memory", "C6", FAST, lambda t: _head(t) == line_menu.MEMORY_PANEL,
            "app.py process_turn MEMORY_PANEL → memory_panel", ("/memory", "/memory search 生日"),
            room="設定", needs=("host",)),
    Command("remember", "C6", FAST, lambda t: t.startswith(REMEMBER_PREFIXES) and bool(t[3:].strip()),
            "app.py process_turn 記住：→ memory_panel remember", ("記住：我週三要去看牙醫",), needs=("host",)),
    Command("dsh_panel", "C7", FAST, _dsh_fast, "app.py process_turn DSH_COMMANDS／DSH_SWITCH_PANELS → dsh_panel",
            ("/dsh", "/dsh on", "/dsh off", "/dsh-model", "/dsh-effort high"), room="設定", needs=("dsh",)),
    Command("task_panel", "C7", FAST, lambda t: _head(t) == line_menu.TASK_PANEL,
            "app.py process_turn TASK_PANEL（設等下一句；舊路徑後面帶的字也不看）", ("/task", "/task 整理桌面"),
            room="設定"),
    Command("dsh_work", "C7", BRAIN, lambda t: _head(t) == line_menu.DSH_PANEL and bool(_arg(t))
            and t not in line_menu.DSH_COMMANDS and t != f"{line_menu.DSH_PANEL} new",
            "app.py process_turn /dsh <工作> → route_reply／old_dsh", ("/dsh 幫我整理桌面的截圖",),
            note="一個大腦：工作交給主會話（帶電腦工具），去掉 /dsh 前綴"),
    Command("deep_panel", "C8", FAST, _deep_fast, "app.py process_turn research.COMMANDS／parse_switch／DEEP_PANEL ask",
            ("/deep", "/deep on", "/deep off", "/deep ask"), room="設定"),
    Command("deep_question", "C8", HELPER, _deep_question, "app.py process_turn research trigger（深查背景跑）",
            ("/deep 台灣電價怎麼算",), note=f"背景跑深查（另一組模型），結果直接送 #{HER}"),
    Command("ui_panel", "C9", FAST, lambda t: line_panels.is_command(t),
            "app.py process_turn line_panels.handle", ("/ui remind", "/ui voice"), room="設定", needs=("host",)),
    Command("care", "C11", FAST, lambda t: line_care.is_care_command(t),
            "app.py process_turn line_care.handle（到價、通知）", ("/notify", "我的到價", "取消到價 3"), needs=("host",)),
    Command("schedule", "C11", FAST, lambda t: line_schedule.is_schedule_command(t),
            "app.py process_turn line_schedule.handle（提醒、早報）",
            ("/remind 明天八點 倒垃圾", "我的提醒", "取消提醒 2", "/morning"), needs=("host",),
            note="只有固定格式；用講的（「明天八點提醒我…」）是聊天，由她用 reminder 工具設"),
    Command("voice", "C12", FAST, lambda t: line_voice.is_command(t) or _head(t) == line_menu.VOICE_COMMAND,
            "app.py process_turn line_voice.command／VOICE_COMMAND fetch_voice", ("/語音", "/voice on", "/voice-get"),
            room="設定"),
    Command("result", "C13", FAST, lambda t: t in (line_menu.RESULT_COMMAND, RESULT_LABEL),
            "app.py process_turn RESULT_COMMAND claim_held", ("/result", "看結果")),
    Command("approve", "C16", FAST, lambda t: line_authz.is_approval(t),
            "app.py process_turn line_authz.is_approval → run_approved", ("\x01dsh-go 1a2b3c4d",),
            note="授權檢查是確定的（一次性、本人、10 分鐘）；通過後的工作由 run_approved 接手"),
    Command("feedback", "C17", FAST, lambda t: line_feedback.is_command(t),
            "app.py process_turn line_feedback（👍👎、原因）", ("/fb up 12", "/fb why 12 太客套")),
    Command("pc", "C18", FAST, lambda t: _head(t) in ("/pc", "/pc-control"),
            "app.py process_turn /pc → PC_GUIDANCE", ("/pc",)),
    Command("pair", "C19", SHELL, lambda t: _head(t) == "/pair", "app.py 收訊段 /pair（薄轉接層 DM）", ("/pair 123456",)),
)


PENDING_KINDS = {"remind": FAST, "alert": FAST, "watch": FAST, "city": FAST, "remember": FAST, "search": FAST,
                 "deep": HELPER, "task": BRAIN}


def normalize(text):
    """按鈕 postback（白名單內）換成指令；其他原樣（去頭尾空白）。"""
    text = str(text or "").strip()
    if text.startswith(line_menu.POSTBACK_PREFIX):
        return line_menu.postback_prompt(text) or text
    return text


def match(text):
    """回第一個對到的 Command；一般聊天回 None。"""
    text = normalize(text)
    if not text:
        return None
    for command in TABLE:
        try:
            if command.test(text):
                return command
        except Exception:  # noqa: BLE001 - 判斷壞掉就當一般句子（交大腦，不會吞掉）
            continue
    return None


def pending_kind(channel, sender, text, *, now=None):
    """按了按鈕、正在等下一句時，這一句走哪條道（取消字、別的斜線指令照原本規則）。沒在等回 None。"""
    try:
        action = line_menu.peek_pending(channel, sender, now=now)
    except Exception:  # noqa: BLE001
        return None
    if not action:
        return None
    text = normalize(text)
    if text in line_menu.CANCEL_WORDS:
        return FAST
    if text.startswith("/"):
        return None  # 打別的指令：舊路徑會清掉 pending，照表處理
    return PENDING_KINDS.get(action, BRAIN)


def kind_of(text, *, owner=True, channel="discord", sender=None, now=None):
    """這一句走哪條道。別人（不是他）的話沒有指令可用（舊路徑 has_controls 只給主人），一律交受限的大腦。"""
    if not owner:
        return BRAIN
    if sender is not None:
        pending = pending_kind(channel, sender, text, now=now)
        if pending:
            return pending
    command = match(text)
    return command.kind if command else BRAIN


def is_fast(text):
    """和 app.is_fast 同一組判斷（卡片、開關、查詢）；給收件時決定要不要插隊。"""
    command = match(text)
    return bool(command) and command.kind == FAST


def is_cancel(text):
    text = _CANCEL_PUNCT.sub("", _CANCEL_TRIM.sub("", str(text or "").strip()))
    return text in CANCEL_TURN_WORDS


def strip_work_prefix(text):
    """/dsh <工作>：交給主會話時去掉 /dsh 前綴（一個大腦不分工作模式）。"""
    text = str(text or "").strip()
    return _arg(text) if _head(text) == line_menu.DSH_PANEL and _arg(text) else text

