"""閒時會話的排程端（取代 xl_lifeself.what_now、心跳寫手、after_read；舊碼刪除、不留開關）。

排程每輪叫 kick()（single-flight）：
1. 先做她上一次醒來排好的動作（say／pet／social／alias；工具只排、這裡做，安全底線在這裡守）。
2. 不在睡覺、不在玩遊戲、時間到（不規則間隔）或有事（他在等、桌寵看到、答應他的事到了、剛滑完 IG／脆）→ 醒一次：
   wake_id 去重 → 花費閘門（ownlife 每日帳、模型要在 model_map、fail-open 一天超過 3 次就停）→
   xl-host POST /wake（idle profile；只給事實，沒有選項清單）→ 記帳 → 做這次排的動作 → 歸類 outcome。
3. 一天一次（22 點後第一次醒來）是「整理日記」；聊天不受這裡任何限制。

安全底線：
- STANDBY：standby 開著時不醒、不送。
- 遊戲中：不醒、說的話先排著（不打斷遊戲）；排太久（ACT_HOLD_S）就不自己補送，附原文跟她說一次，要不要再傳由她。
- 同一個動作最多送一次（xl_idle.claim_act）：送到一半當掉、重新起來不會重複送。傳幾則、內容一不一樣由她自己決定。
- REACHOUT_OFF：他在設定頁把「主動找你」關掉（他自己的開關）。
- 花費：每天的額度用完是一句事實，要不要繼續她自己決定；每月上限送出前就擋（line_spend.turn_gate）。

抄誰：
- OpenClaw 的 heartbeat（https://github.com/openclaw/openclaw，HEARTBEAT.md：定時叫醒 agent、沒事就回 HEARTBEAT_OK）
  → 定時醒來、只給現況、她自己決定做不做；我們不用 OK 字串，outcome 由程式看紀錄歸類。
  固定間隔現在只是保底：下次幾點醒由她自己定（抄 dsh-world 的 plan_next，MIT）。
- dsh-fish lib/proactive.js（MIT）→ 醒來出錯另記、過一陣子再試，不當成她休息過。
- Letta sleep-time agents（https://github.com/letta-ai/letta，sleeptime agent：主對話以外的背景會話整理記憶）
  → 閒時會話和聊天分開的 session、共用同一份記憶。
- 同 repo line_heartbeat.Heartbeat.beat 的送出尾段（遮罩→語音→send_proactive→record_proactive→reachout_log）照搬。
"""
from __future__ import annotations

import asyncio
import datetime
import logging
import os
import random
import time
from pathlib import Path

import her_now
import line_deliver
import line_guard
import own_writing
import self_view
import social_look
import ob_brain
import xl_idle
import xl_mirror
import xl_postcard
import xl_shelf
import xl_tidy

LOG = logging.getLogger("line_idle")
ACT_HOLD_S = 7200.0                  # 遊戲中排著的話最多留 2 小時（過了不自己補送，附原文跟她說一次）
FIRST_GAP_S = (60.0, 600.0)          # 剛啟動、從沒醒過：1～10 分鐘後第一次醒來（不要一重啟就叫模型）
SENDS = ("say", "card", "pet", "post")  # 會送到他看得到的地方的動作：送之前先佔住，最多送一次
_TASK = None


# ---------- 排程入口 ----------
def kick(sched, now):
    """排程每輪叫一次（line_schedule.Scheduler.tick）。同時只跑一個。"""
    global _TASK
    import line_ownlife  # noqa: PLC0415
    if not line_ownlife.ENABLED or getattr(sched, "db", None) is None:
        return None
    try:
        line_ownlife.maybe_purge(sched, now)
    except Exception as exc:  # noqa: BLE001
        LOG.warning("purge failed (%s)", type(exc).__name__)
    if _TASK is not None and not _TASK.done():
        return None
    _TASK = asyncio.get_running_loop().create_task(_job(sched, now))
    return "idle"


async def _job(sched, now):
    try:
        await run_once(sched, now)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - 不能拖垮橋接
        LOG.warning("idle run failed (%s)", type(exc).__name__)
        _push_back(sched, exc)


FAIL_GAP_S = 1200.0  # 醒來中途出錯：20 分鐘後再試，不要每分鐘重醒、重花錢
SWAP_GAP_S = 20.0    # 對話太長先停的那次：沒有人在等，馬上換一段接著醒
BUSY_GAP_S = 180.0   # 正在跟他聊、輪不到醒來：不是壞掉，過幾分鐘再來


def _push_back(sched, exc):
    db = getattr(sched, "db", None)
    if db is None:
        return
    try:
        xl_idle.fail_wake(db, error=type(exc).__name__)
        _retry_later(db)
    except Exception as exc2:  # noqa: BLE001
        LOG.warning("idle push back failed (%s after %s)", type(exc2).__name__, type(exc).__name__)


def _retry_later(db, gap=None):
    """出錯之後不管原本為什麼叫醒她（時間到、他在等、到期的事）都等 FAIL_GAP_S 再試；那些理由沒收掉，到時候還在。"""
    again = time.time() + (FAIL_GAP_S if gap is None else gap)
    xl_idle.state_set(db, "retry_at", again)
    if xl_idle._num(xl_idle.state_get(db, "next_at"), 0.0) <= time.time():  # noqa: SLF001
        xl_idle.state_set(db, "next_at", again)


def workspace():
    """她的工作資料夾，和 dsh_service.XL_WORKSPACE 同一個算法（同一個環境變數、同一個預設）。
    不 import dsh_service：bridge 的 venv 沒有 deepseek_harness，import 會 ModuleNotFoundError。"""
    root = Path(__file__).resolve().parents[2]
    return Path(os.environ.get("DSH_LINE_XL_WORKSPACE", str(root / "runtime" / "buddy-workspace"))).resolve()


def stop():
    global _TASK
    if _TASK is not None and not _TASK.done():
        _TASK.cancel()
    _TASK = None


def _host(sched):
    host = getattr(sched, "idle_host", None)
    if host is not None:
        return host
    import xl_channel  # noqa: PLC0415
    return xl_channel.HttpHost(getattr(sched, "http", None))


def _standby(owner):
    import xl_mind  # noqa: PLC0415
    return xl_mind._is_standby(owner)  # noqa: SLF001


def _spend_target(sched):
    return getattr(getattr(sched, "webui", None), "context", None) or getattr(sched, "db", None)


def _num(db, owner, key, default):
    try:
        import line_ownlife  # noqa: PLC0415
        return line_ownlife.num(db, owner, key)
    except Exception:  # noqa: BLE001
        return default


# ---------- 一輪 ----------
async def run_once(sched, now, *, rng=random):
    """回這一輪的結果字串（測試和 log 用）：quiet／not_due／spend:<原因>／dup／busy／error／woke:<outcome>。"""
    db = sched.db
    owner = sched.care.owner()
    if not owner:
        return "no_owner"
    if _standby(owner):
        return "standby"
    stamp = now.timestamp()
    xl_idle.settle_invites(db, owner, stamp)
    xl_idle.scan_his_links(db, owner, stamp)
    quiet = xl_idle.asleep(db, owner, now) or xl_idle.gaming()
    plan = xl_idle.next_plan(db, owner)
    xl_idle.note_open_time(db, stamp, quiet or bool(plan and plan["due"] > stamp))  # 她自己定了晚一點醒，不算停擺
    await do_acts(sched, db, owner, now)
    if quiet:
        return "quiet"
    promises = _due_promises(db, owner, now)
    why = wake_reason(db, stamp, promises, rng=rng)
    if not why:
        return "not_due"
    model = ob_brain.model()
    target = _spend_target(sched)
    cap, projected = _life_cap(db, owner, target, now)
    _month_slow(db, owner, cap, projected, now)
    ok, reason = xl_idle.spend_check(db, target, owner, model, cap, stamp)
    if not ok:
        xl_idle.state_set(db, "next_at", stamp + xl_idle.next_gap(rng))
        return f"spend:{reason}"
    over = reason == "over"
    kind = "wake"
    day = now.strftime("%Y-%m-%d")
    if now.hour >= xl_idle.DIARY_DAILY_HOUR and xl_idle.state_get(db, "diary_day") != day:
        kind = "diary"
    wake_id = xl_idle.wake_id_for(stamp)
    if not xl_idle.claim_wake(db, wake_id, stamp, kind):
        return "dup"
    pet, waits = xl_idle.pet_event(db, stamp), xl_idle.due_waits(db, stamp)  # 事實裡帶的是這幾件；醒著時又發生的留給下一次
    _note_reading(db, stamp)
    spent_line = _spend_line(target, cap, stamp, floor=_num(db, owner, "day_min", None),
                             usual=_num(db, owner, "day_cap", None) if projected is not None else None, projected=projected)
    xl_idle.state_set(db, "spend_line", spent_line and f"{spent_line}（{now:%m/%d %H:%M} 算的）")  # 她想看時用 my_log 的 life 看
    screen, shown = social_look.waiting(db, stamp), []
    archive = _archive(sched)
    if own_writing.remind(db, kind == "diary", stamp):
        shown = _unwritten(db, archive, owner, stamp)
    mirror = xl_mirror.pick(db, owner, stamp, xl_shelf.visits(db))  # 她說過、還沒有下文的，一次最多一件
    tidy = xl_tidy.pick(db, owner, archive, stamp)  # 她記著的兩條很像，一次幾對、外加幾條太長的
    held = xl_idle.held_back(db, stamp)  # 排太久沒送出去的
    mine, left = self_view.pick(db, owner, stamp), xl_idle.left_facts(db)  # 寫的我和最近的我；程式要讓她知道的事
    if screen and "shown" not in screen:  # 最上面幾則連圖直接給她看；圖抓不到就只有文字
        try:
            screen = social_look.lay_out(db, screen, await asyncio.to_thread(social_look.fetch_top, screen))
        except Exception as exc:  # noqa: BLE001 - 少了那幾則，畫面照樣開著
            LOG.warning("top posts skipped (%s)", type(exc).__name__)
    daily = () if xl_idle.state_get(db, "day_told") == day else xl_idle.day_lines(
        db, archive, stamp, spent=_spent_day_before(target, now), floor=_num(db, owner, "day_min", None))
    facts = xl_idle.wake_facts(db, owner, stamp, mine=mine, daily=daily, due=_due_lines(db, owner, promises, mirror), mirror=mirror, tidy=tidy, held_acts=held, spent=spent_line if over else "", screen=social_look.screen_lines(screen, woke=why == "feed") if screen else (),
                               unwritten=own_writing.due_lines(archive, shown) if shown else ())
    images = social_look.shown_images(screen) if screen else []
    started = time.time()
    try:
        result = await _host(sched).wake({"wake_id": wake_id, "kind": kind, "facts": facts,
                                          **({"images": images} if images else {})})
    except Exception as exc:  # noqa: BLE001 - xl-host 沒開：這次算失敗，下一輪照常排
        result = {"ok": False, "error": type(exc).__name__}
    result = result if isinstance(result, dict) else {}
    ok = bool(result.get("ok"))
    gave_way = bool(result.get("gave_way"))  # 做到一半他傳訊息來，先回他了
    if ok:  # 她真的看到了才算；先記好，後面記帳、送出出錯也不會整個重來
        if kind == "diary" and not (gave_way and not _wrote_diary(db, started)):  # 日記還沒寫到就停了：等一下再寫
            xl_idle.state_set(db, "diary_day", day)
        xl_idle.state_set(db, "promise_seen", ",".join(_promise_keys(promises)))  # 只留還開著的，不會越長越長
        if pet:
            xl_idle.state_set(db, "pet_event_seen", pet["at"])
        if waits:
            xl_idle.close_waits(db, time.time(), [w["id"] for w in waits])
        xl_idle.state_set(db, "day_told", day)
        xl_mirror.mark(db, mirror, wake_id, stamp)
        xl_tidy.mark(archive, tidy, stamp)
        xl_idle.held_told(db, held)
        self_view.mark(db, mine, stamp)
        xl_idle.facts_told(db, left)
        if screen:
            xl_idle.state_set(db, "screen_seen", screen["at"])  # 同一個畫面只提早叫醒她一次
        xl_idle.state_set(db, "once_lines", "")
        xl_idle.state_set(db, "gave_way", (result.get("gave_why") or "1") if gave_way else "")  # 下次醒來的事實會寫一句
        xl_idle.use_plan(db, plan, stamp)
        xl_idle.woke(db)
    usd = _record(target, result, model, now)
    acts = await do_acts(sched, db, owner, now + datetime.timedelta(seconds=time.time() - started), wake_id=wake_id)
    said = any(kind_ == "say" and state == "sent" for kind_, state in acts)
    if said:  # 真的說出口了：他在等的算跟他說過了（就算後面出錯）。到期的事是哪一件、算不算做完由她說
        xl_idle.close_waits(db, time.time())
    if not ok:  # 沒醒成：另記「出錯」，20 分鐘後再試。正在跟他聊、沒輪到（busy）不是壞掉，過一下再來
        busy = bool(result.get("busy"))
        error = "busy" if result.get("busy") else str(result.get("error") or "")
        _settle_looks(db, result, started, day, kind, screen, shown)
        xl_idle.fail_wake(db, wake_id, error=error, usd=usd, model=result.get("model") or model, now=time.time())
        _retry_later(db, BUSY_GAP_S if busy else None)
        if busy:
            LOG.info("idle wake %s %s waits: she is talking with him", wake_id, why)
            return "busy"
        LOG.warning("idle wake %s %s failed (%s); again in %d min", wake_id, why, error or "no reply", FAIL_GAP_S // 60)
        return "error"
    tools = list(result.get("tools_called") or [])
    fallback = max(stamp, time.time()) + xl_idle.next_gap(rng)  # 她沒定就照原本的不規則間隔；醒來可能跑幾分鐘，從跑完算
    if not gave_way and not xl_idle.next_plan(db, owner) and xl_idle.spend_check(db, target, owner, model, cap, stamp)[0]:
        more, cost = await _ask_plan(sched, target, owner, now, wake_id, result, model, fallback)
        tools, usd = tools + more, usd + cost
    if kind == "diary" and not gave_way and xl_idle.spend_check(db, target, owner, model, cap, stamp)[0]:
        more, cost = await _ask_me(sched, db, target, owner, now, wake_id, model)
        tools, usd = tools + more, usd + cost
    seen = {**result, "tools_called": tools, **({"ok": False, "error": "做到一半對話太長，先換一段" if result.get("gave_why") else "做到一半他傳訊息來，先回他了"} if gave_way else {})}
    _settle_looks(db, seen, started, day, kind, screen, shown)  # 讓路時沒做到的不是她選擇不做，下次再給她看
    outcome = xl_idle.classify(db, started, tools=tools, workspace=workspace(),
                               acts=sum(1 for _k, state in acts if state == "sent"))
    fams = xl_idle.families(tools, [k for k, state in acts if state == "sent"])
    xl_idle.finish_wake(db, wake_id, outcome=outcome, fams=fams, tools=len(tools), usd=usd,
                        model=result.get("model") or model, error=str(result.get("error") or "")[:120],
                        note=str(result.get("text") or "")[:400], now=time.time())
    plan = xl_idle.next_plan(db, owner)
    xl_idle.state_set(db, "next_at", plan["due"] if plan and plan["timed"] else fallback)
    if gave_way:  # 他聊完之後再接著做；要不要接、接哪件她自己決定
        again = time.time() + (SWAP_GAP_S if result.get("gave_why") == "long" else BUSY_GAP_S)
        if xl_idle._num(xl_idle.state_get(db, "next_at"), 0.0) > again and not (plan and plan["timed"]):  # noqa: SLF001
            xl_idle.state_set(db, "next_at", again)
    _daily(db, owner, now, archive)
    LOG.info("idle wake %s %s -> %s (%s tools, %d acts, $%.4f)", wake_id, why, outcome, len(tools), len(acts), usd)
    return f"woke:{outcome}"


def _archive(sched):
    """封存庫（日記、週記、月回顧在那裡）；沒接上就 None。"""
    return getattr(getattr(getattr(sched, "webui", None), "context", None), "db", None)


def _unwritten(db, archive, owner, stamp):
    if archive is None:
        return []
    try:
        return own_writing.due(db, archive, owner, stamp)
    except Exception:  # noqa: BLE001 - 少一格事實，照常醒來
        LOG.warning("unwritten list skipped", exc_info=True)
        return []


def _wrote_diary(db, since):
    import xl_diary  # noqa: PLC0415
    return xl_diary.wrote_since(db, since)


def _settle_looks(db, result, started, day, kind, screen, shown):
    """滑到的畫面、日記、週月回顧：各記一筆「做了／她選擇不做／程式出錯」。"""
    try:
        if screen:
            social_look.close_screen(db, result, screen["at"])
        if kind == "diary":
            own_writing.settle_diary(db, day, result, started)
        own_writing.settle(db, shown, result, started)
    except Exception:  # noqa: BLE001 - 記帳失敗不影響這次醒來
        LOG.warning("look outcome not recorded", exc_info=True)


def _record(target, result, model, now):
    """這次叫模型的花費記進生活帳，回多少錢。"""
    if not result.get("usage"):
        return 0.0
    import line_spend  # noqa: PLC0415
    import line_usage  # noqa: PLC0415
    # DSH 回的 usage 是 input／cache_read／…；帳本吃 prompt_tokens／…。沒轉就算成 0（只剩 xl-host 另記的便條輪）
    return line_spend.day_record(target, xl_idle.PURPOSE, result.get("model") or model,
                                 line_usage.dsh_usage(result["usage"]) or result["usage"], now)


async def _ask_plan(sched, target, owner, now, wake_id, result, model, fallback):
    """收尾還沒定下次什麼時候醒：問她一次，就這一次（問不成就照 fallback）。回 (她用的工具, 花費)。"""
    if _standby(owner) or xl_idle.gaming():
        return [], 0.0
    try:
        did = result.get("text") if str(result.get("session") or "").startswith(xl_idle.SESSION) else ""  # 同一段對話就看得到
        got = await _host(sched).wake({"wake_id": wake_id + "q", "kind": "wake",
                                       "facts": xl_idle.ask_facts(did, fallback, now.timestamp())})
        got = got if isinstance(got, dict) else {}
        return list(got.get("tools_called") or []), _record(target, got, model, now)
    except Exception as exc:  # noqa: BLE001 - 問不成不影響剛才那次醒來
        LOG.warning("idle plan question failed (%s)", type(exc).__name__)
        return [], 0.0


async def _ask_me(sched, db, target, owner, now, wake_id, model):
    """收完日記，單獨問她一次現在是怎樣的人（還沒問過，或又多說了幾句才問）。放在醒來的事實、日記工具的欄位、
    日記寫完的回覆裡順便問，她不會用工具，所以跟問下次幾點醒一樣單獨問。回 (她用的工具, 花費)。"""
    try:
        choose = [] if _standby(owner) or xl_idle.gaming() else her_now.ask(db, owner)
        if not choose:
            return [], 0.0
        got = await _host(sched).wake({"wake_id": wake_id + "m", "kind": "wake", "facts": xl_idle.ask_me_facts(choose)})
        got = got if isinstance(got, dict) else {}
        if got.get("ok") and not got.get("gave_way"):
            her_now.asked(db, choose)
        return list(got.get("tools_called") or []), _record(target, got, model, now)
    except Exception as exc:  # noqa: BLE001 - 問不成不影響剛才那次醒來，下次收日記再問
        LOG.warning("idle now-me question failed (%s)", type(exc).__name__)
        return [], 0.0


def wake_reason(db, stamp, promises=(), *, rng=random):
    """這一輪要不要醒、為什麼（空字串＝不用）。時間到（不規則間隔）、他在等、桌寵看到新的事、剛滑完、答應他的事到了。"""
    if stamp < xl_idle._num(xl_idle.state_get(db, "retry_at"), 0.0):  # noqa: SLF001 - 剛出過錯
        return ""
    next_at = xl_idle._num(xl_idle.state_get(db, "next_at"), 0.0)  # noqa: SLF001
    if not next_at:  # 剛啟動：上次醒來後還沒過最短間隔就接著排；從沒醒過就幾分鐘後
        last = xl_idle.last_wake(db)
        next_at = (last + xl_idle.next_gap(rng)) if last else stamp + rng.uniform(*FIRST_GAP_S)
        xl_idle.state_set(db, "next_at", next_at)
    if xl_idle.due_waits(db, stamp):
        return "wait"
    pet = xl_idle.pet_event(db, stamp)
    if pet and float(pet["at"]) > xl_idle._num(xl_idle.state_get(db, "pet_event_seen"), 0.0):  # noqa: SLF001
        return "pet"
    screen = social_look.waiting(db, stamp)
    if screen and str(screen["at"]) != str(xl_idle.state_get(db, "screen_seen") or ""):  # 剛滑完：趁還記得就看，不用等到下一次醒
        return "feed"
    if _unseen(db, promises):  # 同一件到期的事只提前叫醒她一次；之後照平常的間隔醒，事實裡一直看得到
        return "promise"
    return "time" if stamp >= next_at else ""


def _promise_keys(promises):
    return [f"{sid}:{nth}" for sid, _text, _late, nth in promises]


def _unseen(db, promises):
    seen = str(xl_idle.state_get(db, "promise_seen") or "").split(",")
    return [key for key in _promise_keys(promises) if key not in seen]


def _due_promises(db, owner, now):
    try:
        import xl_reach  # noqa: PLC0415
        return xl_reach.due_sched(db, owner, now)
    except Exception as exc:  # noqa: BLE001
        LOG.info("due promises unavailable (%s)", type(exc).__name__)
        return []


def _due_lines(db, owner, promises, mirror=None):
    """到點的事一件一行；這次已經照在鏡子裡的那件不重複。她自己在心事裡記「晚點再看」的，就不寫成答應過他。"""
    import xl_mind  # noqa: PLC0415
    out = []
    for sid, text, late, _nth in promises:
        source = str((db.execute("SELECT source FROM life_sched WHERE id=?", (sid,)).fetchone() or [""])[0] or "")
        mine = source.startswith("xl_mind") and not _promised(db, source)
        number = xl_mind.of_sched(db, owner, sid, source)
        if mirror and number and number == mirror.get("id"):
            continue
        notes = [f"晚了 {_late(late)}"] if late >= 120 else []
        notes += [f"mind_note 用 id={number}"] if number else []
        out.append((f"我之前說要回來看的「{text}」" if mine else f"我答應他「{text}」") + "，時間到了"
                   + (f"（{'；'.join(notes)}）" if notes else ""))
    return out


def _late(seconds):
    return (f"{int(seconds // 60)} 分鐘" if seconds < 7200 else f"{int(seconds // 3600)} 小時" if seconds < 2 * 86400
            else f"{int(seconds // 86400)} 天")


def _promised(db, source):
    """這件心事本身就是「答應過」的（她記成 promise 又往後排）。"""
    try:
        row = db.execute("SELECT kind FROM xl_mind WHERE id=?", (int(source.rpartition(":")[2]),)).fetchone()
    except Exception:  # noqa: BLE001 - 舊的列沒有編號
        return False
    return bool(row) and row[0] == "promise"


def _note_reading(db, stamp):
    """她自己用 webread 讀過的網頁收進帳（下次醒來知道自己讀過哪篇）。程式不替她找、不擺標題。"""
    try:
        xl_shelf.settle(db, xl_shelf.visits(db), stamp)
        xl_idle.close_read_links(db, xl_shelf.visits(db), stamp)
    except Exception as exc:  # noqa: BLE001
        LOG.warning("reading log skipped (%s)", type(exc).__name__)


def _life_cap(db, owner, target, now):
    """她今天的生活額度；設定讀不到就當沒有上限，和以前一樣。"""
    try:
        import line_ownlife  # noqa: PLC0415
        return line_ownlife.life_cap(db, owner, target, now)
    except Exception:  # noqa: BLE001
        return None, None


def _month_slow(db, owner, cap, projected, now):
    """額度剛降下來時留一筆紀錄；每個月告訴她一次這件事實，要不要跟他說由她。"""
    if projected is None:
        if xl_idle.state_get(db, "month_slow_on"):
            xl_idle.state_set(db, "month_slow_on", "")
        return
    month = now.strftime("%Y-%m")
    if xl_idle.state_get(db, "month_slow_on") != month:
        xl_idle.state_set(db, "month_slow_on", month)
        xl_idle.log_block(db, "MONTH_SLOW", "life", "lower", f"月推估 US${projected:.0f}，生活每天先用到 US${cap:.2f}",
                          now.timestamp())
    if xl_idle.state_get(db, "month_slow_told") == month:
        return
    xl_idle.state_set(db, "month_slow_told", month)
    xl_idle.leave_fact(db, "month_slow", f"這個月照目前花法大約會到 US${projected:.0f}，我自己的生活額度從 {now.month}/{now.day} 起先降到每天 US${cap:.1f}；跟他聊天不受影響")


def _spent_day_before(target, now):
    """昨天她的生活花了多少；讀不到回 None。"""
    try:
        import line_spend  # noqa: PLC0415
        return line_spend.day_spent(target, xl_idle.BOOK, now - datetime.timedelta(days=1))["total"]
    except Exception:  # noqa: BLE001
        return None


def _spend_line(target, cap, stamp, floor=None, usual=None, projected=None):
    try:
        import line_spend  # noqa: PLC0415
        spent = line_spend.day_spent(target, xl_idle.BOOK, datetime.datetime.fromtimestamp(stamp))["total"]
    except Exception:  # noqa: BLE001
        return ""
    if cap is None:
        return f"今天我自己的生活花了 US${spent:.2f}"
    if spent >= float(cap):
        return (f"今天我自己的生活花了 US${spent:.2f}，他說好的一天 US${float(cap):.2f} 用完了。這是提醒，不會擋我；要繼續還是明天再說我自己決定"
                f"（每個月另外有一個上限，到了才真的會停）")
    left = max(0.0, float(cap) - spent)
    plan = f"；他每天至少留 US${float(floor):.2f} 給我用" if floor else ""
    slow = (f"（這個月照目前花法大約 US${projected:.0f}，所以今天是 US${float(cap):.2f}，本來 US${float(usual):.2f}）"
            if projected is not None and usual is not None else "")
    return f"今天我自己的生活花了 US${spent:.2f}，還有 US${left:.2f} 可以用{slow}{plan}"


def _daily(db, owner, now, archive=None):
    """一天一次：興趣生命週期（開始／升溫／淡掉進改變帳）。"""
    day = now.strftime("%Y-%m-%d")
    if xl_idle.state_get(db, "lifecycle_day") == day:
        return
    xl_idle.state_set(db, "lifecycle_day", day)
    file = (db.execute("PRAGMA database_list").fetchone() or ("", "", ""))[2]
    if now.weekday() == 4 and file:  # 每週一段摘要：只寫檔，不通知他
        try:
            xl_mirror.write_weekly(db, owner, Path(file).parent, now.timestamp(), archive=archive)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("mirror weekly skipped (%s)", type(exc).__name__)
    try:
        xl_idle.interest_lifecycle(db, owner, now=now.timestamp())
    except Exception as exc:  # noqa: BLE001
        LOG.warning("interest lifecycle failed (%s)", type(exc).__name__)


# ---------- 動作（工具排、這裡做） ----------
async def do_acts(sched, db, owner, now, *, wake_id=""):
    """做排著的動作；回 [(kind, state)]。state：sent／done／queued（先留著）／blocked／expired／off／failed。"""
    out = []
    stamp = now.timestamp()
    xl_idle.settle_unsure(db, stamp)  # 同時只有一輪在跑（kick）：還停在「送到一半」的就是上次斷掉的
    # 滑社群要好幾分鐘：排最後，她要說的話、泡泡先送出去
    for act in sorted(xl_idle.pending_acts(db), key=lambda a: a["kind"] == "social"):
        kind = act["kind"]
        if stamp - float(act["at"]) > ACT_HOLD_S:
            xl_idle.finish_act(db, act["id"], "expired", "排太久沒送出", stamp)
            xl_idle.log_block(db, "HOLD_EXPIRED", kind, "block", "", stamp)  # 原文由 xl_idle.held_back 跟她說一次
            out.append((kind, "expired"))
            continue
        try:
            handler = {"say": _say, "card": _card, "pet": _pet, "social": _social, "alias": _alias, "post": _post}[kind]
            extra = {"claim": lambda act_id=act["id"]: xl_idle.claim_act(db, act_id)} if kind in SENDS else {}
            state, note = await handler(sched, db, owner, now, act["payload"], **extra)
        except Exception as exc:  # noqa: BLE001
            state, note = "failed", type(exc).__name__
            LOG.warning("idle act %s failed (%s)", kind, note)
        if state != "queued":
            xl_idle.finish_act(db, act["id"], state, note, time.time())
        if kind == "say" and state == "sent" and act["payload"].get("settles"):
            _settle_said(db, owner, act, now)
        out.append((kind, state))
    return out


def _settle_said(db, owner, act, now):
    """這一則真的送到了，她也說了講完哪一件就算做完：結掉那一件，證據是這一則。沒送到就還開著。"""
    try:
        import xl_mind  # noqa: PLC0415
        for item in act["payload"]["settles"]:
            xl_mind.transition(db, owner, item, "done", why=act["payload"].get("settled_why") or "", refs=[f"act:{act['id']}"],
                               src="mind_note", now=now.timestamp(), session="idle", clear_due=True)
    except Exception as exc:  # noqa: BLE001 - 結不了就還開著，她下次看得到
        LOG.warning("said item not settled (%s)", type(exc).__name__)


def _where(sched, owner):
    targets = getattr(sched, "targets", None)
    if targets is not None:
        try:
            return tuple(targets(owner, "chat"))
        except Exception as exc:  # noqa: BLE001
            LOG.info("targets failed (%s); using discord", type(exc).__name__)
    return ("discord",)


async def _card(sched, db, owner, now, payload, claim=lambda: True):
    """她寄的明信片（xl_postcard）：和她主動說話走同一條路，多一張圖，也收進手機的手帳。"""
    card = xl_postcard.get(db, payload.get("card"))
    if card is None:
        return "failed", "找不到這張明信片"
    if not xl_postcard.usable(db, owner):
        xl_idle.log_block(db, "CARD_OFF", "card", "block", "他把手機 App 或「寄明信片」關了", now.timestamp())
        return "blocked", "CARD_OFF"

    def leaving():  # 先記「寄了」再送：送到一半斷掉，手帳裡也找得到
        if not claim():
            return False
        xl_postcard.mark(db, card["id"], now.timestamp())
        return True

    state, note = await _say(sched, db, owner, now, {"text": card["text"]}, leaving, card)
    if state != "sent":
        xl_postcard.mark(db, card["id"], None)
    return state, note


async def _say(sched, db, owner, now, payload, claim=lambda: True, card=None):
    """她用 say_to_him 決定要說的話：安全底線過了就照「送哪邊」送出（送出尾段照 line_heartbeat）。card：這則是明信片。"""
    import line_heartbeat  # noqa: PLC0415
    import line_reachout  # noqa: PLC0415
    text = str(payload.get("text") or "").strip()
    stamp = now.timestamp()
    if not text:
        return "failed", "沒有內容"
    kind = "card" if card else "say"
    if _standby(owner):
        xl_idle.log_block(db, "STANDBY", kind, "block", "不主動傳", stamp)
        if card:
            xl_postcard.blocked_standby("line_idle.card")
        return "blocked", "STANDBY"
    if xl_idle.gaming():
        return "queued", ""
    if line_reachout.setting(db, owner, "reachout") == "off":
        xl_idle.log_block(db, "REACHOUT_OFF", kind, "block", "他把「主動找你」關了", stamp)
        return "blocked", "REACHOUT_OFF"
    where = _where(sched, owner)
    clean = line_guard.redact_outgoing(text)  # 推播不經過一般回覆的遮罩，這裡自己遮金鑰／個資
    if clean != text:
        xl_idle.note_unsent(db, "secret", stamp)  # 她要知道哪一段沒送出去
    text = clean
    send = getattr(sched, "send_proactive", None)
    if send is not None and card:
        card = xl_postcard.clean(db, card, line_guard.redact_outgoing)
        if not claim():
            return "queued", ""
        import line_schedule  # noqa: PLC0415
        token = line_schedule.PUSH_KEY.set(line_schedule.push_key("card", card["id"]))  # 同一張重送還是同一則
        try:
            sent = tuple(await send(owner, text, f"{xl_postcard.KIND}:{card['id']}", allowed=where) or ())
        finally:
            line_schedule.PUSH_KEY.reset(token)
    elif send is not None:
        import proactive_voice  # noqa: PLC0415
        voice = await proactive_voice.attach(sched, db, owner, text, now, "reachout", where, want=bool(payload.get("voice")))
        if not claim():
            return "queued", ""
        sent = await send(owner, text, "reachout", allowed=where, **({"attachments": voice} if voice else {}))
        sent = tuple(sent) if isinstance(sent, (tuple, list)) else (where if sent else ())
        proactive_voice.sent(db, owner, now, voice, sent)
    else:
        sent = ()
    if not sent:
        return "failed", "送不出去"
    for channel in sent:
        line_deliver.record_proactive(db, owner, line_heartbeat.KIND, stamp, channel=channel)
    line_heartbeat.log(db, owner, now, "sent", "idle", None, text, sent)  # 設定頁「最近幾輪」照舊看這本
    if card:
        line_reachout.said(db, owner, xl_postcard.told(card), "said:card", stamp)
    else:
        line_reachout.init(db)
        with db:  # 【剛說過】和設定頁「最近傳的」照舊從這裡看
            db.execute("INSERT INTO reachout_log (channel, sender, at, text) VALUES (?, ?, ?, ?)",
                       (line_reachout.CHANNEL, owner, stamp, text))
    if payload.get("invite"):
        his, ref = xl_idle.his_now(db, owner, stamp)
        xl_idle.record_invite(db, "her", sent[0], at=stamp, his=his, ref=ref)
    await _record_history(sched, db, owner, text)
    return "sent", ",".join(sent)


async def _record_history(sched, db, owner, text):
    """她閒時傳的話寫進封存庫（以前寫 Open WebUI 對話，10 分鐘後才同步進封存）。"""
    context = getattr(getattr(sched, "webui", None), "context", None)
    if context is None or not hasattr(context, "record_turn"):
        return
    import line_heartbeat  # noqa: PLC0415
    import line_reachout  # noqa: PLC0415
    import xl_after  # noqa: PLC0415
    try:
        xl_after.record_said(db, context, line_reachout.CHANNEL, owner, line_heartbeat.MARKER, text)
    except Exception as exc:  # noqa: BLE001
        LOG.warning("idle history save failed (%s)", type(exc).__name__)


async def _pet(sched, db, owner, now, payload, claim=lambda: True):
    """她決定在桌寵冒泡泡（桌寵自己不開口）。"""
    text = str(payload.get("text") or "").strip()
    if not text:
        return "failed", "沒有內容"
    say = getattr(sched, "pet_say", None)
    if say is None:
        return "off", "桌寵沒開"
    if not claim():
        return "queued", ""
    got = await say(owner, text)
    if got == "shown":
        return "sent", "pet"
    if got == "held":  # 遊戲中／勿擾／不在電腦前：桌寵自己收著、之後補講，這裡不重送
        return "sent", "pet held"
    return "off", str(got or "off")


async def _social(sched, db, owner, now, payload):
    """她看了滑的時候跳出來的那段字，決定先不去（scroll 的 stop）。滑本身是她一步一步叫 scroll，不走這裡。"""
    import social_feed  # noqa: PLC0415
    if not social_feed.ENABLED or getattr(sched, "webui", None) is None:
        return "off", "社群來源沒開"
    import line_ownlife  # noqa: PLC0415
    if not line_ownlife.is_on(db, owner, "src_social_login"):  # 停機或他關掉：不硬闖
        return "off", "社群現在停著"
    if not payload.get("leave"):  # 上線前就排著的舊「去滑一次」：她現在自己滑
        return "done", "改成自己用 scroll 滑"
    return ("done", "先停下來，請他看") if social_feed.leave(db, owner, str(payload.get("why") or "")) else ("done", "沒有在等她決定的")


async def _post(sched, db, owner, now, payload, claim=lambda: True):
    """她自己決定貼到日常頻道（取代舊的 post_round 寫手：文字是她寫的，程式只負責送）。"""
    import line_ownlife  # noqa: PLC0415
    text = str(payload.get("text") or "").strip()
    stamp = now.timestamp()
    if not text:
        return "failed", "沒有內容"
    if _standby(owner):
        xl_idle.log_block(db, "STANDBY", "post", "block", "不貼日常", stamp)
        return "blocked", "STANDBY"
    if not line_ownlife.is_on(db, owner, "post_on"):  # 他自己在設定頁關了日常貼文
        xl_idle.log_block(db, "POST_OFF", "post", "block", "他把「日常頻道貼文」關了", stamp)
        return "blocked", "POST_OFF"
    if not claim():
        return "queued", ""
    status = await line_ownlife.post_daily(db, owner, text, now)
    return ("sent" if status == "posted" else "done"), status


async def _alias(sched, db, owner, now, payload):
    """名字對應由她決定：照設定頁同一條路走，改變帳記 actor=her。"""
    import line_aliases  # noqa: PLC0415
    store = getattr(getattr(sched, "webui", None), "context", None)
    store = getattr(store, "db", None)
    if store is None:
        return "failed", "記憶系統沒有連上"
    note = line_aliases.decide(store, db, owner, payload.get("id"), bool(payload.get("accept")),
                               source="her:idle", session="idle", reason=str(payload.get("why") or ""))
    return "done", note
