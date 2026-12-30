"""設定頁（/panel）的「設定說明表」：工具和檢查。

說明表本身在 settings_doc_rows.py（ROWS、FAMILIES）。這個檔做三件事：
1. live(state)：從各模組自己的設定表（SETTINGS、NUMBERS、SWITCHES…）和新使用者的面板狀態，
   算出「現在程式裡實際有的參數」：名稱、預設值、範圍。
2. check(state)：拿說明表跟 live 比，回傳問題清單（少一列、多一列、預設值不同、範圍不同、名稱不同、說明空白）。
3. page_js()：給兩個頁面嵌進去的一小段 JS（SETTINGS_DOC 表＋docTips）。只幫有 op 的控制項補 title 提示，不改版面。

新增參數的做法寫在 settings_doc_rows.py 開頭。
命令列：python -X utf8 settings_doc.py --todo   → 印出說明表缺的列（骨架，名稱／預設／範圍已填好，只要補類別和白話說明）。
"""
import json

import deep_dsh
import discord_routes
import her_name
import line_authz
import line_memory_backup
import xl_guard
import ob_brain
import ob_options
import xl_persona
import xl_scene
import xl_host
import xl_turn
import xl_life
import xl_mind
import self_view
import xl_want
import xl_app_run
import xl_reach
import xl_interest
import line_care
import line_deliver
import line_evals
import line_feedback
import line_gpu_guard
import line_inner
import line_layered
import line_memcheck
import line_memory
import line_memreuse
import line_month
import line_mood
import line_ownlife
import line_pet_presence
import line_reachout
import line_slots
import line_spend
import line_style
import reply_pacing
from settings_doc_rows import CATEGORIES, FAMILIES, ROWS
from settings_doc_g4 import ROWS as _G4_ROWS

if her_name.OPEN:  # 她、他、TA
    ROWS["her_word"] = (CATEGORIES[0], her_name.WORD_LABEL, her_name.ANY, "／".join(her_name.WORDS), her_name.WORD_HINT)
if not line_evals.SUITES:  # 沒有考題就沒有每週評測，那幾列也不列
    for _name in [name for name in ROWS if name.startswith("eval_")]:
        del ROWS[_name]
    ROWS["notify"] = tuple(cell.replace("／評測退步", "").replace("、評測退步", "").replace("六種", "五種") if isinstance(cell, str) else cell
                           for cell in ROWS["notify"])
ROWS.update(_G4_ROWS)

# 按鈕動作（做一件事，不是可調的參數）：不需要說明列，但頁面送出的名字要認得。
# 只列頁面真的有的按鈕（後端還認得、但沒按鈕的 inner_mood_reset、spend_unrelease 不列）。
ACTIONS = frozenset("""
persona_rollback
alert_add alert_del backup_now core_rollback discord_pair discord_unregister eval_now hush_clear hush_del
social_profile_back social_that_is_me inner_self_del kmerge_revert k_rollback k_month_off k_month_on k_month_redo
k_month_rollback memory_del memreuse_revert memory_edit memory_held_drop memory_held_keep memory_invalid memory_undo
morning_now nightly_now pause_notes pet_start pet_stop preset_apply remember remind_add remind_del slots_add
slots_reset spend_model spend_release topic_release
""".split())
# 預設值跟著環境走（模型清單、環境變數），不拿來比對預設值。
DYNAMIC = frozenset({"discord_enabled"})

# 這幾項現在管到哪裡：一般聊天的上下文由大腦自己組，另一套（LineContext.build、prepare_history）
# 一般聊天不叫。兩個頁面都在那一項下面寫出來；哪天接回一般聊天，就從這裡拿掉。
UNUSED = "現在沒有地方在用，改了沒差。"
SCOPE = {
    **dict.fromkeys("""
k_sw_dedupe_by_id memreuse_n_episode_chars memreuse_n_episode_top
memreuse_sw_query_split memreuse_w_recall_noise memtune_diary_chars memtune_diary_hours memtune_focus_chars
memtune_focus_days memtune_history_batch_high memtune_history_batch_low memtune_month_chars
memtune_month_inject memtune_month_last memtune_month_suffix memtune_month_vague memtune_search_crowd_gap10
memtune_search_crowd_guard memtune_search_crowd_k memtune_search_crowd_lex_gap memtune_search_crowd_min_pool
memtune_search_hub_norm memtune_search_hub_pct memtune_search_hub_qgate memtune_search_lex_need2
memtune_search_rescue_rel10 memtune_recall_lex_pct slots_n_elapsed_days slots_n_elapsed_items style_core_items
style_core_tokens style_history_mode style_history_tokens style_history_turns style_small_recall
""".split(), UNUSED),
    "memreuse_sw_version_mark": "一般聊天不會標；夜裡找「同一件事的新舊兩種說法」也看這格。",
    "style_certainty": "一般聊天不會標。",
    "style_core_mode": "一般聊天固定帶分層那一份，改這格聊天不會變；夜間整理照這格。",
    "style_core_total": "一般聊天不看這格，只有夜間整理在用。",
}

ON, OFF = "開", "關"
TEXT, WORDS = "文字", "文字清單（逗號分開）"


def plain(value):
    """預設值／選項寫成給人看的樣子：on／off、True／False → 開／關；數字去掉多餘的 .0。"""
    if value is True or value in ("on",):
        return ON
    if value is False or value in ("off",):
        return OFF
    if isinstance(value, float):
        return f"{value:g}"
    return "" if value is None else str(value)


def choices(values):
    return "／".join(plain(v) for v in values)


def span(lo, hi):
    return f"{plain(lo)}～{plain(hi)}"


def switch(value):
    return ON if value in (True, "1", "on", 1) else OFF


def live(state):
    """{op: (名稱或 None, 預設值, 範圍)}。state：新使用者的 line_web_panel.state()（沙盒上算的）。"""
    out = {}

    def table(prefix, settings):  # key: (label, choices, default)
        for key, (label, opts, default) in settings.items():
            out[prefix + key] = (label, plain(default), choices(opts))

    table("style_", line_style.SETTINGS)
    table("dlv_", line_deliver.SETTINGS)
    table("rp_", reply_pacing.SETTINGS)
    table("pet_s_", line_pet_presence.SETTINGS)
    table("", discord_routes.SETTINGS)
    table("", line_authz.SETTINGS)
    table("", xl_persona.SETTINGS)
    table("", xl_scene.SETTINGS)
    table("", xl_host.SETTINGS)
    table("", xl_turn.SETTINGS)
    table("", xl_guard.SETTINGS)
    table("", ob_options.SETTINGS)
    out["her_name"] = (her_name.LABEL, her_name.DEFAULT, her_name.RANGE)
    if her_name.OPEN:
        out["her_word"] = (her_name.WORD_LABEL, her_name.ANY, choices(her_name.WORDS))
    table("", ob_options.PATHS)
    table("", xl_life.SETTINGS)
    table("", xl_reach.SETTINGS)
    table("", xl_interest.SETTINGS)
    table("", xl_mind.SETTINGS)
    table("", xl_want.SETTINGS)  # 她可以自己調的設定
    table("", self_view.SETTINGS)
    table("", xl_app_run.SETTINGS)
    for key, (label, default) in line_pet_presence.LISTS.items():
        out["pet_l_" + key] = (label, plain(default), WORDS)
    for key, (label, default, lo, hi) in line_memcheck.NUMBERS.items():
        out["memtune_" + key] = (label, plain(default), span(lo, hi))
    for key, (label, default) in line_memcheck.WORDS.items():
        out["memtune_" + key] = (label, plain(default), WORDS)
    # 心情（只剩三個設定，跟 xl_life 同一張卡）
    table("", line_mood.SETTINGS)
    # 記憶：狀態槽、分層核心、月度章節、網頁副本、備份
    for key, (label, on) in line_slots.SWITCHES.items():
        out["slots_sw_" + key] = (label, switch(on), choices((ON, OFF)))
    for key, (label, default, lo, hi) in line_slots.NUMBERS.items():
        out["slots_n_" + key] = (label, plain(default), span(lo, hi))
    for settings in (line_layered.SWITCHES, line_month.SWITCHES):
        for key, (label, on) in settings.items():
            out["k_sw_" + key] = (label, switch(on), choices((ON, OFF)))
    # 記憶零件
    for key, (label, on) in line_memreuse.SWITCHES.items():
        out["memreuse_sw_" + key] = (label, switch(on), choices((ON, OFF)))
    for key, (label, default, lo, hi) in line_memreuse.NUMBERS.items():
        out["memreuse_n_" + key] = (label, plain(default), span(lo, hi))
    for key, (label, default) in line_memreuse.WORDS.items():
        out["memreuse_w_" + key] = (label, plain(default), WORDS)
    out["memreuse_alias"] = (None, line_memreuse.ALIAS_DEFAULT, "一行一組，同一組用「、」隔開")
    mirror = state["mirror"]
    out["mirror_on"] = (None, switch(mirror["on"]), choices((ON, OFF)))
    out["mirror_path"] = (None, line_memory_backup.HOME_MIRROR, "資料夾路徑")
    # 她自己的生活
    for key, label, _hint in line_ownlife.SWITCHES:
        on = {k: v for k, _l, v, _h in state["ownlife"]["switches"]}[key]
        out[line_ownlife.PREFIX + key] = (label, switch(on), choices((ON, OFF)))
    for key, (label, default, opts, _hint) in line_ownlife.CHOICES.items():
        out[line_ownlife.PREFIX + key] = (label, plain(default), choices(opts))
    for key, (label, default, _hint) in line_ownlife.TEXTS.items():
        out[line_ownlife.PREFIX + key] = (label, plain(default), TEXT)
    # 個性、主動訊息、回饋
    for key, default in line_inner.DEFAULTS.items():
        out["inner_" + key] = (None, switch(default), choices((ON, OFF)))
    out["feedback"] = (None, line_feedback.DEFAULT, choices(line_feedback.MODES))
    reach = line_reachout.DEFAULTS
    out["reachout"] = (None, reach["reachout"], choices(k for k, _ in state["inner"]["reachouts"]))
    # 查資料、深度研究、評測
    look = state["lookup"]
    for key in ("requery", "anchor"):
        out["lookup_" + key] = (None, switch(look[key]), choices((ON, OFF)))
    out["lookup_news_days"] = (None, plain(look["news_days"]), choices(look["news_choices"]))
    out["lookup_stat_days"] = (None, plain(look["stat_days"]), choices(look["stat_choices"]))
    deep = deep_dsh.DEFAULTS
    out["deepcfg_seconds"] = (None, plain(deep["seconds"]), choices(deep_dsh.SECONDS))
    out["deepcfg_tools"] = (None, plain(deep["tools"]), choices(deep_dsh.TOOLS))
    out["deepcfg_ratio"] = (None, plain(deep["ratio"]), choices(deep_dsh.RATIOS))
    out["deepcfg_recheck"] = (None, switch(deep["recheck"]), choices((ON, OFF)))
    evals = state["evals"]
    if evals:
        out["eval_auto"] = (None, switch(evals["auto"]), choices((ON, OFF)))
        out["eval_day"] = (None, evals["days"][evals["day"]], choices(evals["days"]))
        # 人格漂移：開關兩個，門檻照 line_evals.DRIFT_NUMBERS / DRIFT_CHOICES
        out["eval_drift"] = (None, switch(evals.get("drift", True)), choices((ON, OFF)))
        out["eval_drift_rebase"] = (None, switch(evals.get("drift_rebase", False)), choices((ON, OFF)))
        for name, _flag, default, _lo, _hi in line_evals.DRIFT_NUMBERS:
            out["eval_" + name] = (line_evals.DRIFT_LABELS[name], plain(evals.get(name, default)),
                                   choices(line_evals.DRIFT_CHOICES[name]))
    # 花費
    for acct, (label, default, lo, hi) in line_spend.CAPS.items():
        out["spend_cap_" + acct] = (label, plain(default), span(lo, hi))
    for name, (label, default, lo, hi) in (("spend_cap_claude_sonnet", line_spend.SONNET_CAP), ("spend_warn_claude_sonnet", line_spend.SONNET_WARN)):
        out[name] = (label, plain(default), span(lo, hi))
    out["spend_warn"] = (line_spend.SWITCH_LABELS["warn"], switch(state["spend"]["warn"]), choices((ON, OFF)))
    out["cost_rate"] = (None, plain(state["status"]["spend"]["rate"]), "數字（0＝只顯示美元）")
    # 早報、提醒、語音、模型、工作模式、系統
    morning = state["morning"]
    out["morning"] = (None, (ON if morning["enabled"] else OFF) + " " + morning["at"], "開／關＋時間（HH:MM）")
    out["morning_city"] = (None, morning["city"], choices(state["cities"]))
    out["morning_watch"] = (None, morning["watch"], WORDS)
    out["notify"] = (None, "全部" + ON, choices(line_care.SWITCHES))
    out["voice"] = (None, state["voice"], "off／auto")
    names = {item: row["name"] for item, row in ob_brain.MODELS.items()}
    words = ob_brain.EFFORT_LABELS
    out["brain_model"] = (None, names[ob_brain.DEFAULT[0]], "／".join(names.values()))
    out["brain_effort"] = (None, words[ob_brain.DEFAULT[1]], "低／中／高（DeepSeek：低／高／最高）")
    out["deep"] = (None, switch(state["deep"]), choices((ON, OFF)))
    out["work"] = (None, switch(state["work"]), choices((ON, OFF)))
    # 顯卡三段模式（預設自動判斷；自動讓路本身預設關）＋自動讓路的參數
    out["gpu_mode"] = (None, "auto", "auto／yield／free")
    for key, (label, on) in line_gpu_guard.SWITCHES.items():
        out[key] = (label, switch(on), choices((ON, OFF)))
    for key, (label, default, lo, hi) in line_gpu_guard.NUMBERS.items():
        out[key] = (label, plain(default), span(lo, hi))
    for key, (label, default) in line_gpu_guard.WORDS.items():
        out[key] = (label, plain(default), WORDS)
    out["discord_enabled"] = (None, OFF, choices((ON, OFF)))
    for name in ("chat", "settings"):
        out["discord_route_" + name] = (None, "", "Discord 頻道 ID（數字）")
    out["pet_manual"] = (None, "auto", "auto／on／off")
    return out


def family_of(op):
    return next((prefix for prefix in FAMILIES if op.startswith(prefix)), None)


def known(op):
    """這個名字說明表（或動作清單、範圍外）認得嗎？"""
    return op in ROWS or op in ACTIONS or family_of(op) is not None


def check(state):
    """說明表 vs 程式裡實際的參數。回傳問題清單（空的＝一致）。"""
    problems = []
    now = live(state)
    for op in sorted(set(now) - set(ROWS)):
        problems.append(f"說明表少了 {op}（程式裡有這個參數；跑 settings_doc.py --todo 拿骨架）")
    for op in sorted(set(ROWS) - set(now)):
        problems.append(f"說明表多了 {op}（程式裡已經沒有這個參數）")
    for op in sorted(set(now) & set(ROWS)):
        category, name, default, rng, text = ROWS[op]
        label, real_default, real_range = now[op]
        if op not in DYNAMIC and default != real_default:
            problems.append(f"{op} 預設值不同：說明表寫「{default}」，程式是「{real_default}」")
        if rng != real_range:
            problems.append(f"{op} 範圍不同：說明表寫「{rng}」，程式是「{real_range}」")
        if label is not None and name != label:
            problems.append(f"{op} 名稱不同：說明表寫「{name}」，程式是「{label}」")
    for op, (category, name, _default, _range, text) in {**ROWS, **FAMILIES}.items():
        if category not in CATEGORIES:
            problems.append(f"{op} 的類別「{category}」不在 CATEGORIES 裡")
        if not str(name).strip():
            problems.append(f"{op} 沒有名稱")
        if not str(text).strip() or "TODO" in str(text):
            problems.append(f"{op} 還沒有白話說明")
    return problems


def tip(op):
    """給畫面用的一句提示：名稱＋說明＋預設＋範圍。"""
    row = ROWS.get(op) or FAMILIES.get(family_of(op) or "")
    if not row:
        return ""
    category, name, default, rng, text = row
    extra = "・".join(x for x in (f"預設：{default}" if default != "" else "", f"範圍：{rng}" if rng else "") if x)
    return SCOPE.get(op, "") + f"{name}：{text}" + (f"（{extra}）" if extra else "")


def page_js():
    """嵌進設定頁的 JS：SETTINGS_DOC（op → 提示）和 docTips(root)：補 title；
    SCOPE 裡的項目另外在那一項下面寫一行管到哪裡。"""
    table = {op: tip(op) for op in ROWS}
    table.update({prefix + "*": tip(prefix + "x") for prefix in FAMILIES})
    data = json.dumps(table, ensure_ascii=False, sort_keys=True).replace("</", "<\\/")
    scope = json.dumps(SCOPE, ensure_ascii=False, sort_keys=True).replace("</", "<\\/")
    return ("const SETTINGS_DOC=" + data + ";\nconst SETTINGS_SCOPE=" + scope + ";\n"
            "function docScope(root,el,op){const t=SETTINGS_SCOPE[op];if(!t||root.querySelector('[data-scope=\"'+op+'\"]'))return;"
            "const p=document.createElement(\"p\");p.className=\"hint\";p.dataset.scope=op;p.textContent=\"⚠ \"+t;"
            "const row=el.closest(\".row\");if(row)row.firstElementChild.append(p);else (el.closest(\".add,.seg\")||el).after(p)}\n"
            "function docTip(op){if(!op)return \"\";if(SETTINGS_DOC[op])return SETTINGS_DOC[op];"
            "for(const k in SETTINGS_DOC)if(k.endsWith(\"*\")&&op.startsWith(k.slice(0,-1)))return SETTINGS_DOC[k];return \"\"}\n"
            "function docTips(root){if(!root||!root.querySelectorAll)return;"
            "root.querySelectorAll(\"[data-doc],[data-op],select[id],input[id]\").forEach(el=>{"
            "const d=el.dataset||{},op=d.doc||d.op||el.id;docScope(root,el,op);if(el.title)return;const t=docTip(op);if(t)el.title=t})}\n")


def skeleton(state):
    """說明表缺的列（Python 原始碼），名稱／預設／範圍已照程式填好。"""
    now = live(state)
    lines = []
    for op in sorted(set(now) - set(ROWS)):
        label, default, rng = now[op]
        lines.append(f"    {op!r}: ({'TODO_類別'!r}, {label or 'TODO_名稱'!r}, {default!r}, {rng!r},\n"
                     f"        {'TODO 白話說明'!r}),")
    return "\n".join(lines)


if __name__ == "__main__":
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent / "tests"))
    import settings_doc_fixture  # noqa: E402  # 只有命令列用得到（沙盒狀態）
    state = settings_doc_fixture.full_state()
    if "--todo" in sys.argv:
        print(skeleton(state) or "# 說明表沒有缺的列")
    else:
        print("\n".join(check(state)) or "說明表和程式一致")
