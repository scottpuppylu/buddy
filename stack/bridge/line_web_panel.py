"""夥伴設定頁的後端：現在的設定（state）和按下去做什麼（act）。畫面在 line_control_page.py。

包含：她用的模型（只顯示）、夥伴的個性（主見程度）、深度研究、工作模式（開關、DSH 模型、努力程度）、語音、提醒、記憶（新增、搜尋、刪除、備份與鏡像）、
到價通知、每日早報、主動通知、每週品質評測。

手機的網址是 https://<臨時連線>/panel#k=<金鑰>（panel_tunnel：按了才開、沒人用就關）。金鑰放在 # 後面（不會送進伺服器紀錄），
頁面用 X-Panel-Key 標頭呼叫 /panel/api；只有主人的金鑰有效。
"""
import asyncio
import hmac
import json
import os
import time

import her_name
from her_name import HER
import line_care
import line_usage
import line_evals
import line_deliver
import reply_pacing
import line_feedback
import line_authz
import xl_persona
import xl_guard
import ob_brain
import ob_options
import xl_scene
import xl_host
import xl_turn
import xl_times
import xl_life
import line_inner
import line_mood
import line_style
import line_topics
import line_nightly
import line_memcheck
import line_memview
import line_reachout
import line_fish
import line_gpu_flag
import line_gpu_guard
import line_pet
import line_pet_presence
import line_memory_backup
import line_kmerge
import line_memreuse
import line_layered
import app_phone
import line_month
import line_spend
import line_ownlife
import line_slots
import line_schedule
import deep_dsh
import line_voice
import panel_tunnel
import web_boost
import panel_presets
import pause_notes

CHANNEL = "line"
BRAIN_OPS = ("brain_model", "brain_effort")


def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS panel_keys (sender TEXT PRIMARY KEY, key TEXT NOT NULL, "
               "created_at REAL NOT NULL)")


KEY_DAYS = 30  # 設定頁金鑰每 30 天自動換新，下次按「⚙️ 設定頁」拿到的就是新的


def key_for(db, sender, now=None):
    row = db.execute("SELECT key, created_at FROM panel_keys WHERE sender=?", (sender,)).fetchone()
    if row and (now or time.time()) - float(row[1]) < KEY_DAYS * 86400:
        return row[0]
    key = os.urandom(24).hex()
    with db:
        db.execute("INSERT OR REPLACE INTO panel_keys VALUES (?, ?, ?)", (sender, key, now or time.time()))
    return key


def sender_for(db, key, now=None):
    """過了 KEY_DAYS 的舊金鑰不再通（key_for 只在下次要網址時才換新，舊連結不能一直有效）。"""
    if not isinstance(key, str) or len(key) != 48 or not key.isascii():
        return None
    fresh = (now or time.time()) - KEY_DAYS * 86400
    for sender, stored, created in db.execute("SELECT sender, key, created_at FROM panel_keys").fetchall():
        if hmac.compare_digest(stored, key):
            return sender if float(created) >= fresh else None
    return None


def truthy(value):
    """設定頁傳來的開關：字串 "false"、"0"、"off" 也算關（bool("false") 是 True）。"""
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false", "off", "no", "none", "null")
    return bool(value)


async def url_for(db, sender):
    """手機要用的設定頁網址；對外連線沒開就先開。開不成回 None。"""
    base = await panel_tunnel.open_base()
    return f"{base}/panel#k={key_for(db, sender)}" if base else None


def reminders(db, sender):
    rows = db.execute("SELECT id, text, due, repeat FROM reminders WHERE channel=? AND sender=? AND done=0 "
                      "ORDER BY due LIMIT 30", (CHANNEL, sender)).fetchall()
    return [{"id": r["id"], "text": r["text"],
             "when": line_schedule.fmt_when(r["due"]) + (
                 f"・{line_schedule.REPEATS[r['repeat']]}" if r["repeat"] != "none" else "")} for r in rows]


def alerts(db, sender):
    rows = db.execute("SELECT id, label, op, target FROM price_alerts WHERE channel=? AND sender=? AND done=0 "
                      "ORDER BY id LIMIT 30", (CHANNEL, sender)).fetchall()
    return [{"id": r["id"], "text": f"{r['label']} {'漲到' if r['op'] == 'above' else '跌到'} {r['target']:g}"}
            for r in rows]


async def optional(hooks, name, *args):
    return await hooks[name](*args) if name in hooks else None


async def state(db, webui, sender, hooks, reveal=False):
    morning = line_schedule.morning_row(db, CHANNEL, sender)
    usage = await optional(hooks, "usage")
    return {
        "brain": await optional(hooks, "brain", sender),
        "dsh": await optional(hooks, "dsh_state"),
        "memories": await optional(hooks, "memories"),
        "usage": {**usage, "rows": purpose_rows(usage)} if isinstance(usage, dict) else usage,
        "mem_events": await optional(hooks, "memory_events"),
        "backup": line_memory_backup.latest(),
        "backup_age": line_memory_backup.health(db),
        "mirror": line_memory_backup.mirror_settings(db),
        "evals": line_evals.panel_state(db),
        "discord": await optional(hooks, "discord_state"),  # Discord 開關和狀態（沒有 hook 時是 None）
        "discord_routes": await optional(hooks, "discord_routes_state"),  # 頻道分工、保留時間、配對按鈕
        "lookup": web_boost.panel_state(db),
        "deepcfg": deep_dsh.panel_state(db),
        "voice": line_voice.mode(db, CHANNEL, sender),
        "inner": {**line_inner.panel_state(db, sender), **line_feedback.panel_state(db, sender),
                  **line_reachout.panel_state(db, sender), **line_style.panel_state(db, sender),
                  "topic_list": line_topics.panel_state(db, sender),
                  "mood": line_mood.panel_state(db, sender)},  # 只看事件；三個設定在 life 卡
        "deliver": line_deliver.panel_state(db, sender),
        "pacing": reply_pacing.panel_state(db, sender),
        "pet": await optional_pet(db, sender, hooks, usage),
        "nightly": line_nightly.panel_state(getattr(webui, "context", None)),
        "memview": await line_memview.state(webui),
        "memtune": line_memcheck.panel_state(db, sender),
        "slots": line_slots.panel_state(db, sender, getattr(webui, "context", None)),
        "memreuse": line_memreuse.panel_state(db, sender, getattr(webui, "context", None)),
        "layered": line_layered.panel_state(db, sender, getattr(webui, "context", None)),
        "kruns": line_kmerge.panel_state(getattr(webui, "context", None)),
        "month": line_month.panel_state(db, sender, getattr(webui, "context", None)),
        "spend": line_spend.panel_state(getattr(webui, "context", None), line_schedule.now_taipei()),
        "ownlife": line_ownlife.panel_state(db, sender, getattr(webui, "context", None), line_schedule.now_taipei()),
        "deep": hooks["research_on"](sender),
        "work": hooks["work_on"](sender),
        "pause": pause_notes.panel_state(hooks),  # 「這段先不要記」
        "gpu": line_gpu_guard.panel_state(db, sender),  # 三段模式＋自動讓路（預設關）的參數
        "authz": line_authz.panel_state(db, sender),
        "guard": xl_guard.panel_state(db, sender),  # 備援狀態和 xl-host 同一個 db
        "obagents": _ob_state(db, sender),
        "hername": her_name.panel_state(),  # options.json；重開後生效
        **({"herword": her_name.word_state()} if her_name.OPEN else {}),  # 她、他、TA
        "persona": xl_persona.panel_state(db, sender) | {"scene": xl_scene.panel_state(db, sender)},
        "xlturn": xl_turn.panel_state(db, sender),  # 連發合併
        "turntimes": xl_times.summary(getattr(getattr(webui, "context", None), "db", None), time.time()),
        "xllife": her_life(db, sender),
        "xlhost": xl_host.panel_state(db, sender),  # 接上 Discord
        "models": [[ident, row["name"]] for ident, row in ob_brain.MODELS.items()],  # 評測挑模型用；她現在用哪個只看 brain
        "reminders": reminders(db, sender),
        "alerts": alerts(db, sender),
        "morning": {"enabled": bool(morning["enabled"]), "at": morning["at"], "city": morning["city"],
                    "watch": " ".join(json.loads(morning["watch"] or "[]"))},
        "cities": ["台北", "新北", "基隆", "桃園", "新竹", "苗栗", "台中", "彰化", "南投", "雲林", "嘉義",
                   "台南", "高雄", "屏東", "宜蘭", "花蓮", "台東", "澎湖", "金門", "馬祖"],
        "notify": [{"key": label, "on": line_care.enabled(db, CHANNEL, sender, key)}
                   for label, key in line_care.SWITCHES.items()],
        "status": await optional(hooks, "status", sender),  # 控制面板首頁（line_control_status）
    }


def her_life(db, sender):
    """她自己的生活那張卡；「她自己調過的」再加上她關掉的手機通知，按一下就改回。"""
    life = xl_life.panel_state(db, sender)
    return life | {"hers": sorted([*life.get("hers", ()), *app_phone.panel_rows(db)], key=lambda row: -row["at"])}


def purpose_rows(usage):
    """今天各用途：[[名稱, 次數, tokens, 佔今天 tokens 的 %]]，用最多的排前面。"""
    rows = (usage or {}).get("purpose") or {}
    total = sum(prompt + completion for _, prompt, completion in rows.values()) or 1
    labels = {**line_usage.LABELS, **PET_LABELS}
    out = [[labels.get(key, key), count, prompt + completion, round((prompt + completion) * 100 / total)]
           for key, (count, prompt, completion) in rows.items()]
    return sorted(out, key=lambda row: -row[2])


PET_LABELS = {"pet": "桌寵泡泡", "pet_chat": "桌面對話"}
PET_GROUPS = (  # 設定頁「桌寵」的分組：(標題, 單選／開關, 清單)
    ("開關", ("pet_on", "autostart", "using"), ()),
    ("讀什麼（只在這台電腦的記憶體裡，不寫 log、不進記憶）", ("apps", "poll", "titles"), ("never", "name_only", "sensitive")),
    ("在不在電腦前", ("idle_min", "phone", "phone_recent", "phone_idle", "back_after"), ("watch",)),
    ("泡泡",
     ("bubble", "bubble_reachout", "busy_min", "bubble_dismiss",
      "bubble_hold", "hold_max", "bubble_pause", "pause_sec"), ()),
    ("表情跟著心情", ("mood_anim", "mood_stay", "mood_react", "status_anim", "touch_say"), ("mood_map",)),
    ("語音＋看螢幕（快捷鍵叫她、念出來、定時讀字）",
     ("voice_on", "tts_model", "tts_latency", "tts_speed", "tts_timeout", "asr_on", "asr_model",
      "asr_timeout", "speak_pc", "speak_max", "line_speak_max",
      "silence_ms", "listen_max",
      "look_on_hotkey", "model_side", "ocr_on", "ocr_every", "ocr_same", "ocr_same_diff", "screens", "shot_daily", "voice_daily", "daily_note", "game_corner",
      "voice_move", "line_activity"), ("hotkey", "voice_id")),
    ("桌面對話", ("chat_hint", "chat_look"), ()),
    ("桌寵自己動（回話時選動作／位置、閒著照「小日常」做事）",
     ("self_act", "self_move", "self_line", "self_idle", "self_every", "self_hourly", "idle_weights", "mood_idle"), ()),
    # 原本 dsh-pet 右鍵「桌寵設置」那頁（搬過來）；dsh-pet 的 AI、碎碎念、語音、通知那些夥伴已經自己做，不放
    ("桌寵外觀（原本右鍵「桌寵設置」那頁；改了桌寵會閃一下重開）",
     ("n1_size", "n1_corner", "n1_margin_x", "n1_margin_y", "n1_fixed", "n1_walk", "n1_font", "n1_font_follow",
      "n1_click_sound", "n1_confine", "n1_tray"), ()),
    ("丟她、撞到邊緣的手感", ("n1_throw", "n1_bounce", "n1_gravity", "n1_friction", "n1_ceiling"), ()),
)
UNIT_LABELS = {"model_side": " 像素", "silence_ms": " 毫秒", "listen_max": " 秒", "ocr_every": " 分鐘",
               "tts_timeout": " 秒", "asr_timeout": " 秒", "tts_speed": " 倍",
               "shot_daily": " 次", "voice_daily": " 則", "speak_max": " 字", "line_speak_max": " 字",
               "n1_size": " 像素", "n1_margin_x": " 像素", "n1_margin_y": " 像素", "n1_throw": " 倍",
               "hold_max": " 件", "ocr_same_diff": " 格", "pause_sec": " 秒"}
N1_LABELS = {"bottom-right": "右下", "bottom-left": "左下", "top-right": "右上", "top-left": "左上",
             "less": "少一點", "normal": "普通", "more": "多一點"}
PET_MANUAL = {"auto": ("auto", None), "here": ("here", None), "away": ("away", None),
              "dnd1": ("dnd", 1), "dnd2": ("dnd", 2), "dnd4": ("dnd", 4)}


async def pet_state(db, sender, hooks, usage):
    """設定頁的桌寵區：全部設定、執行狀態（純記憶體）、今天泡泡次數和花費。"""
    runtime = hooks["pet"]() if "pet" in hooks else None
    choice = {"on": "開", "off": "關"}

    def option_label(name, value):
        if name in ("shot_daily", "voice_daily") and value == "0":
            return "不限"
        if name == "speak_max" and value == "0":
            return "全部念"
        if name == "screens":
            return {"all": "全部", "1": "只有主螢幕", "2": "只有第二個"}.get(value, value)
        if name == "tts_latency":
            return {"balanced": "比較快（balanced）", "normal": "比較穩（normal）"}.get(value, value)
        if name in ("n1_corner", "n1_walk"):
            return N1_LABELS.get(value, value)
        if name in UNIT_LABELS:
            return value + UNIT_LABELS[name]
        return choice.get(value, value)

    groups = []
    for title, names, lists in PET_GROUPS:
        groups.append([title,
                       [[name, line_pet_presence.SETTINGS[name][0],
                         [[v, option_label(name, v)] for v in line_pet_presence.SETTINGS[name][1]],
                         line_pet_presence.setting(db, sender, name)] for name in names],
                       [[name, line_pet_presence.LISTS[name][0], line_pet_presence.setting(db, sender, name)]
                        for name in lists]])
    rows = (usage.get("purpose") or {}) if isinstance(usage, dict) else {}
    spent = {key: {"calls": (rows.get(key) or (0, 0, 0))[0],
                   "tokens": sum((rows.get(key) or (0, 0, 0))[1:])} for key in PET_LABELS}
    return {"groups": groups, "health": runtime.health() if runtime else None, "voice": voice_state(db, hooks),
            "running": await asyncio.to_thread(line_pet.running),
            "bubbles": runtime.today(time.time())["count"] if runtime else 0, "spent": spent,
            "quota": quota_state(db, sender),
            "manuals": [["auto", "恢復自動判斷"], ["here", "我在用電腦"], ["away", "我離開一下"],
                        ["dnd1", "勿擾 1 小時"], ["dnd2", "勿擾 2 小時"], ["dnd4", "勿擾 4 小時"]]}


def quota_state(db, sender):
    """今天她主動了幾次（Discord 訊息、泡泡、主動訊息冷卻）；讀不到回 None。"""
    try:
        return line_pet_presence.quota_today(db, sender, time.time())
    except Exception:  # noqa: BLE001
        return None


def voice_state(db, hooks):
    """設定頁「語音＋看螢幕」的用量：今天／本月 Fish 次數和花費、今天送了幾次截圖。"""
    try:
        desk = hooks["desk"]() if "desk" in hooks else None
        stats = desk.stats() if desk else {}
    except Exception:  # noqa: BLE001
        stats = {}
    day, month = line_fish.today(db), line_fish.month(db)
    return {"today_usd": day["usd"], "month_usd": month["usd"], "today_tts": day["tts"]["count"],
            "today_asr": day["asr"]["count"], "month_text": line_fish.usage_text(db),
            "shots": stats.get("shots", 0), "key": bool(line_fish.key()), "desk": bool(stats),
            "hotkey": stats.get("hotkey", ""), "reads": stats.get("reads", 0), "error": line_fish.last_error(),
            "latency": stats.get("latency") or {}, "cut": stats.get("cut", 0)}


async def optional_pet(db, sender, hooks, usage):
    try:  # 桌寵壞了不能讓整個設定頁打不開
        return await pet_state(db, sender, hooks, usage)
    except Exception:  # noqa: BLE001
        return None


async def pet_act(db, sender, op, value, hooks):
    runtime = hooks["pet"]() if "pet" in hooks else None
    if op.startswith("pet_s_") or op.startswith("pet_l_"):
        return line_pet_presence.set_option(db, sender, op[6:], value)
    if op == "pet_manual" and value in PET_MANUAL:
        if not runtime:
            return "桌寵背景工作沒開。"
        mode, hours = PET_MANUAL[value]
        runtime.set_manual(mode, hours)
        return "改成自動判斷了。" if mode == "auto" else "好，照你說的。"
    if op == "pet_start":
        return await asyncio.to_thread(line_pet.start)
    if op == "pet_stop":
        return await asyncio.to_thread(line_pet.stop)
    return "這個動作我不認得。"


def clean(text):
    lines =[line for line in str(text or "").splitlines() if line.strip() and "傳「" not in line]
    return "\n".join(lines)[:600]


def _ob_state(db, sender):
    """ob_options 只用標準庫，填不了的字（她的名字）在這裡填。"""
    state = ob_options.panel_state(db, sender)
    state["workdir"]["problem"] = state["workdir"]["problem"].replace("{her}", HER)
    return state


async def act(db, webui, sender, body, hooks):
    """執行一個設定動作，回傳給頁面顯示的一句話（或早報預覽全文）。"""
    op = str(body.get("op") or "")
    value = body.get("value")
    text = " ".join(str(value or "").split())[:300]
    now = line_schedule.now_taipei()
    if op == "preset_apply":  # 逐項走原本的動作（各鍵原本的檢查照舊），只收白名單鍵
        parsed = panel_presets.parse(value)
        if isinstance(parsed, str):
            return parsed
        label, items = parsed
        done, bad = [], []
        for item_op, item_value in items:
            try:  # 一項丟錯不要讓前面改好的變成整包 400：記成失敗，繼續下一項
                said = await act(db, webui, sender, {"op": item_op, "value": item_value}, hooks)
            except (ValueError, TypeError):
                said = "值的格式不對"
            (bad if panel_presets.failed(said) else done).append((item_op, said))
        return panel_presets.summary(label, done, bad)
    if op == "social_profile_back":  # 她改過的 IG 自介、大頭貼：改回舊的
        import social_self  # noqa: PLC0415
        return social_self.put_back(db, value)
    if op == "social_that_is_me":  # 追蹤她的人裡哪個是他
        import social_dm  # noqa: PLC0415
        return social_dm.that_is_me(db, sender, value)
    if op.startswith(line_ownlife.PREFIX):  # 她自己的生活
        return line_ownlife.panel_act(db, sender, op, value)
    if op == "voice" and value in ("off", "auto", "on"):
        line_voice.command(db, CHANNEL, sender, f"/語音 {value}")
        return line_voice.CHANGED[value]
    if op == "inner_selfmem":
        return line_inner.set_switch(db, sender, op.removeprefix("inner_"), str(value))
    if op.startswith("style_"):
        return line_style.set_option(db, sender, op.removeprefix("style_"), str(value))
    if op == "nightly_now":
        context = getattr(webui, "context", None)
        if context is None or not hasattr(context, "ask_manual_nightly"):
            return "記憶庫還沒準備好。"
        context.ask_manual_nightly()
        return "好，下一輪排程（大約一分鐘內）開始跑夜間整理；跑完這裡的「上次整理」會更新。"
    if op == "core_rollback":
        context = getattr(webui, "context", None)
        return line_nightly.rollback_core(context.db) if context is not None else "記憶庫還沒準備好。"
    # 心情：沒有歸零、沒有公式和數字；三個設定 mood_quiet_days／mood_mention_watch／mood_wait_cap_min
    # 走下面 xl_life.set_any。收尾只有她能改（line_mood.set_closure）。
    if op == "inner_self_del":
        return line_inner.delete_fact(db, sender, int(value))
    if op == "feedback":
        return line_feedback.set_mode(db, sender, str(value))
    if op.startswith("pet_"):
        return await pet_act(db, sender, op, value, hooks)
    if op.startswith("dlv_"):
        return line_deliver.set_option(db, sender, op.removeprefix("dlv_"), value)
    if op.startswith("rp_"):
        return reply_pacing.set_option(db, sender, op.removeprefix("rp_"), value)
    if op == "hush_del":
        import line_cooldown  # noqa: PLC0415
        return line_cooldown.delete(db, sender, str(value or ""))
    if op == "hush_clear":
        import line_cooldown  # noqa: PLC0415
        return line_cooldown.clear(db, sender)
    if op == "topic_release":  # 話題狀態「解除」：只動指定的那一件
        if not isinstance(value, str) or not value.strip() or len(value) > 40:
            return "要解除哪件事？"
        return line_topics.release(db, sender, value)
    if op.startswith(app_phone.BACK):  # 她關掉的手機通知：改回會跟她說
        return app_phone.panel_back(db, sender, op)
    if op == "reachout":
        return line_reachout.set_option(db, sender, op, value)
    if op == "deep":
        value = truthy(value)
        hooks["set_research"](sender, value)
        return "深度研究開了，記得用完關掉（很耗 token）。" if value else "深度研究關了。"
    if op == "gpu_gaming":  # 真＝我在玩遊戲，假＝回到平常（頁面已改三段，留給舊連結）
        said = line_gpu_flag.panel_act(value)
        await optional(hooks, "gpu_changed")
        return said
    if op == "gpu_mode":  # 平常／我在玩遊戲／強制可用；Discord 狀態欄跟著更新
        said = line_gpu_flag.panel_mode(value)
        await optional(hooks, "gpu_changed")
        return said
    if op in line_gpu_guard.OPS:  # 自動讓路的開關、數字、名單
        said = line_gpu_guard.set_option(db, sender, op, value)
        if op == "gpu_auto":
            await optional(hooks, "gpu_changed")
        return said
    if op in xl_persona.SETTINGS:
        return xl_persona.set_option(db, sender, op, value)
    if op in xl_persona.ACTIONS:
        return xl_persona.panel_act(db, sender, op, value)
    if op in xl_scene.SETTINGS:
        return xl_scene.set_option(db, sender, op, value)
    if op in xl_turn.SETTINGS:
        return xl_turn.set_option(db, sender, op, value)
    if op in xl_host.SETTINGS:
        return xl_host.set_option(db, sender, op, value)
    if op in xl_life.settings_names():
        return xl_life.set_any(db, sender, op, value)
    if op in xl_guard.SETTINGS:
        return xl_guard.set_option(db, sender, op, value)
    if op in ob_options.SETTINGS or op in ob_options.PATHS:
        return ob_options.set_option(db, sender, op, value).replace("{her}", HER)
    if op == pause_notes.OP:
        return pause_notes.panel_act(hooks, truthy(value))
    if op == "her_name":
        return her_name.set_name(value)
    if op == "her_word":
        return her_name.set_word(value)
    if op in line_authz.SETTINGS:  # 改動閘門和 DSH 備份天數
        return line_authz.set_option(db, sender, op, value)
    if op == "work":
        value = truthy(value)
        hooks["set_work"](sender, value)
        return (f"工作模式開了：幾秒後{HER}就能在電腦上幫你做事。" if value
                else f"工作模式關了：{HER}照常聊天，下一則起不能動電腦。")
    if op in BRAIN_OPS and "set_brain" in hooks:  # 見 app.panel_hooks
        return await hooks["set_brain"](op.removeprefix("brain_"), text)
    if op.startswith("eval_"):
        return line_evals.panel_act(db, op.removeprefix("eval_"), value)
    if op == "discord_enabled" and "discord_switch" in hooks:  # Discord 開關：存進資料庫，當場起／停（不必重啟）
        return await hooks["discord_switch"](truthy(value))
    if (op.startswith("discord_") or op == "notify_channel") and "discord_op" in hooks:
        # 頻道 ID、保留時間、配對 Discord、取消登記；主動訊息和通知送哪邊
        return await hooks["discord_op"](op, value)
    if op.startswith("lookup_"):
        return web_boost.panel_act(db, op.removeprefix("lookup_"), value)
    if op.startswith("deepcfg_"):
        return deep_dsh.panel_act(db, op.removeprefix("deepcfg_"), value)
    if op.startswith("mirror_"):
        return line_memory_backup.mirror_act(db, op.removeprefix("mirror_"), value)
    if op == "backup_now":
        return await line_memory_backup.backup_now(db, webui)
    if op == "memory_del" and "forget" in hooks:
        return await hooks["forget"](text)
    if op == "memory_edit" and isinstance(value, dict):
        return await line_memview.edit(webui, str(value.get("id") or ""), str(value.get("text") or ""))
    if op == "memory_held_keep":
        return await line_memview.keep_held(webui, value)
    if op == "memory_held_drop":
        return line_memview.drop_held(webui, value)
    if op.startswith("memtune_"):
        return line_memcheck.set_option(db, sender, op.removeprefix("memtune_"), value)
    if op.startswith("spend_"):  # 💰 本月花費：每月上限、價目表、80% 提醒、這個月先放行
        return line_spend.panel_act(getattr(webui, "context", None), op.removeprefix("spend_"), value, now)
    if op.startswith("kmerge_"):  # 重複記憶加出處合併，整晚回滾
        return line_kmerge.panel_act(getattr(webui, "context", None), op.removeprefix("kmerge_"), value)
    if op.startswith("k_month_") or op == "k_sw_month_chapter":  # 月度章節
        return line_month.panel_act(db, sender, getattr(webui, "context", None), op.removeprefix("k_"), value)
    if op.startswith("k_"):  # 分層核心（L2）的開關、退回上一版
        return line_layered.panel_act(db, sender, getattr(webui, "context", None), op.removeprefix("k_"), value)
    if op.startswith("memreuse_"):  # 記憶零件開關、閾值、詞表、稱呼對照表、整併回滾
        return line_memreuse.panel_act(db, sender, getattr(webui, "context", None), op.removeprefix("memreuse_"), value)
    if op.startswith("slots_"):  # 狀態槽、雙邊抽取、過期行程
        return line_slots.panel_act(db, sender, getattr(webui, "context", None), op.removeprefix("slots_"), value)
    if op == "memory_invalid":
        return await line_memview.invalidate(webui, str(value or ""))
    if op == "memory_undo" and "undo_memory" in hooks:
        return await hooks["undo_memory"](int(value))
    if op == "remember":
        return clean(await hooks["remember"](text)) if text else "先輸入要記住的事。"
    if op == "remind_add":
        if not text:
            return "先輸入要提醒什麼、什麼時候。"
        return clean(await line_schedule.add_reminder(db, webui, CHANNEL, sender, text, now))
    if op == "remind_del":
        return line_schedule.cancel_reminder(db, CHANNEL, sender, int(value))
    if op == "alert_add":
        import line_panels
        reply = await line_panels.add_alert(db, webui, CHANNEL, sender, text)
        return clean(reply) if reply else "認不出這個股票或貨幣，例如「台積電 2400」「日圓低於 0.2」。"
    if op == "alert_del":
        return clean(await line_care.handle(db, webui, CHANNEL, sender, f"取消到價 {int(value)}"))
    if op == "morning":
        command = {"on": "開", "off": "關", "time": "時間"}.get(text.split(" ")[0])
        if command:
            return clean(await line_schedule.morning_command(db, webui, CHANNEL, sender,
                                                             " ".join([command, *text.split(" ")[1:]]), now))
    if op == "morning_city":
        return clean(await line_schedule.morning_command(db, webui, CHANNEL, sender, f"城市 {text}", now))
    if op == "morning_watch":
        return clean(await line_schedule.morning_command(db, webui, CHANNEL, sender,
                                                         f"關注 {text or '清空'}", now))
    if op == "morning_now":
        return await line_schedule.morning_command(db, webui, CHANNEL, sender, "現在", now)
    if op == "notify" and isinstance(value, dict) and value.get("key") in line_care.SWITCHES:
        return line_care.notify_command(db, CHANNEL, sender, f"{value['key']} {'on' if value.get('on') else 'off'}")
    return "這個動作我不認得。"
