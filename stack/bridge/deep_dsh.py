"""深查引擎「dsh」：受限 DSH 研究員查 → 橋接逐條核對引文 → 只用通過的主張寫回覆。

研究員就是她的同一個大腦（設定頁選的模型）另開一個會話去查：DSH 主服務的 `deep` profile。
唯讀、沒有 shell 和檔案工具、fetch 擋內網，最後一則訊息只交 JSON（claims＋原樣複製的 quote）。橋接不相信它的自評：
每個 quote 都要真的出現在網頁全文（webread 的 cache，沒有才安全地重抓），主張裡的數字也要在 quote 裡。

"""
from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid
from datetime import datetime
from pathlib import Path

import deep_verify
import xl_quick
import line_usage
import research
from dsh import Dsh, DshError, brain_fields

LOG = logging.getLogger("deep_dsh")

ROOT = Path(__file__).resolve().parents[2]
URL = os.getenv("DSH_URL", "http://127.0.0.1:18792")
PROFILE = "deep"
CACHE = Path(os.getenv("DSH_DEEP_CACHE", str(ROOT / "runtime" / "dsh-deep" / "cache")))

RETRY_JSON = ("你上一則沒有照格式交卷。不要再搜尋，直接用你已經讀過的頁面，"
              "最後一則訊息只放規定的那個 JSON 物件（claims 的 quote 要從 fetch 結果原樣複製）。")

SYNTH_NOTE = ("下面的 findings 每條都已由程式回到網頁全文核對過：「原文」確實出現在該網址的頁面裡。"
              "沒通過核對的主張已經刪掉，所以不要自己補上 findings 以外的事實。")


# 設定頁「查資料 → 深度研究」的選項（line_care.mark 存，全域）
SECONDS = (300, 600, 900)
TOOLS = (20, 40, 80)
RATIOS = (30, 50, 70)
DEFAULTS = {"seconds": 600, "tools": 40, "ratio": 50, "recheck": True}


def settings(db):
    import line_care

    def pick(name, choices, default):
        value = line_care.mark(db, f"deep_{name}")
        return int(value) if value.isdigit() and int(value) in choices else default

    return {"seconds": pick("seconds", SECONDS, DEFAULTS["seconds"]),
            "tools": pick("tools", TOOLS, DEFAULTS["tools"]),
            "ratio": pick("ratio", RATIOS, DEFAULTS["ratio"]),
            "recheck": line_care.mark(db, "deep_recheck") != "0"}


def panel_state(db):
    return {**settings(db), "seconds_choices": list(SECONDS),
            "tools_choices": list(TOOLS), "ratio_choices": list(RATIOS)}


def panel_act(db, op, value):
    import line_care
    choices = {"seconds": SECONDS, "tools": TOOLS, "ratio": RATIOS}
    if op == "recheck":
        line_care.mark(db, "deep_recheck", "1" if value else "0")
        return ("深查成稿會再對一次已讀到的正文：找不到的數字標成估計、肯定否定相反的句子拿掉。" if value
                else "深查成稿不再做最後的數字和否定詞核對。")
    if op in choices and str(value) in {str(c) for c in choices[op]}:
        line_care.mark(db, f"deep_{op}", str(value))
        return {"seconds": f"DSH 研究員每題最多 {value} 秒。",
                "tools": f"DSH 研究員每題最多用 {value} 次工具。",
                "ratio": f"引文核對通過不到 {value}% 就標「查證不足」。"}[op]
    return "這個設定我不認得。"


class Researcher:
    """同一個大腦的深查會話：送的東西一律帶 profile=deep、是他要的（owner）。"""

    def __init__(self, dsh):
        self.dsh = dsh

    async def health(self):
        """深查那個 profile 現在的狀態（{"has_key", "busy", "error", …}）；讀不到回 {}。"""
        state = await self.dsh.health()
        if not isinstance(state, dict) or state.get("service", "dsh") != "dsh":
            return {}  # 沒開，或同一個埠上是別的服務
        profile = ((state.get("onebrain") or {}).get("profiles") or {}).get(PROFILE)
        return profile if isinstance(profile, dict) else {}

    async def task(self, prompt, session, **kw):
        return await self.dsh.task(prompt, session, profile=PROFILE, author="owner", **brain_fields(PROFILE), **kw)


def client(http):
    return Researcher(Dsh(http, URL))


async def available(http):
    """開得起來而且沒有別的深查在跑才用；連不上、沒有金鑰或忙碌都回 False（呼叫端照實說沒查成）。"""
    try:
        state = await client(http).health()
    except Exception:  # noqa: BLE001 - 沒開就是沒開
        return False
    return bool(state.get("has_key") and not state.get("busy"))


WRAP_UP = ("工具預算用完了，研究到此為止。不要再搜尋或讀頁，直接用你已經讀過的頁面交卷："
           "最後一則訊息只放規定的那個 JSON 物件（claims 的 quote 要從 fetch 結果原樣複製；沒查完的寫進 gaps）。")
SOFT_SHARE = 0.7  # 提示裡要它用到七成就收尾（Anthropic 多代理研究：在提示裡寫明投入量；預算到了強制交卷）


def task_prompt(question, now, max_tools=None):
    budget = ""
    if max_tools:
        budget = (f"工具預算：搜尋加讀頁合計最多 {max_tools} 次，超過會被強制中止。"
                  f"用到大約 {max(3, int(max_tools * SOFT_SHARE))} 次就停止搜尋，用已讀過的頁面交卷。\n")
    return (f"今天是 {now:%Y-%m-%d}（台北時間）。研究題目：{question}\n{budget}"
            "照你的研究協定做，最後一則訊息只交 JSON。")


async def wrap_up(dsh, session):
    """要研究員交卷：引擎剛被停下，會先重開再接回同一個會話，電腦忙的時候開一次要一兩分鐘。"""
    return await dsh.task(WRAP_UP, session, timeout=420, max_seconds=180, max_tools=1)


def hit_limit(exc):
    """服務端的 TaskGuard 因為工具次數或時間上限停下任務（不是連線或引擎壞掉）。"""
    return "工具呼叫超過" in str(exc) or bool(re.search(r"超過 \d+ 分鐘", str(exc)))


def as_findings(verified, data):
    """把通過核對的主張排成 research 綜整看得懂的 findings（一條主張一段，附網址與原文）。"""
    lines = []
    for claim in verified["claims"]:
        lines.append(f"- {claim['text']}（可信度 {claim.get('confidence') or '不明'}）")
        for source in claim["sources"]:
            note = "原文照抄" if source["match"] == "exact" else "原文近似（有小差異）"
            lines.append(f"  來源：{source['url']}（{source.get('published') or '日期不明'}）")
            lines.append(f"  原文：{source['quote']}〔程式核對：{note}〕")
    extra = []
    for conflict in data.get("conflicts") or []:
        if isinstance(conflict, dict) and conflict.get("note"):
            extra.append(f"- 來源不一致：{conflict['note']}")
    gaps = [str(g) for g in data.get("gaps") or [] if str(g).strip()]
    if gaps:
        extra.append("沒查到：" + "；".join(gaps[:6]))
    return [{"sub_question": data.get("answer_outline") or "研究結果",
             "findings": "\n".join(lines + extra)}]


def footnote(stats):
    lines = ["", "——", "🔎 深度查證（DSH 研究員，唯讀、只讀公開網頁）"]
    lines.append(f"研究員交了 {stats['claims']} 條主張，回網頁核對引文後留下 {stats['kept']} 條"
                 + (f"，丟掉 {stats['claims'] - stats['kept']} 條對不上原文的。" if stats["claims"] > stats["kept"] else "。"))
    if stats.get("limit"):
        lines.append("研究員用滿這題的工具額度，用已經讀過的頁面提前收尾，可能還有沒查完的部分。")
    if stats["status"] == "weak":
        lines.append("⚠ 通過核對的比例偏低，這次的結論查證不足，請當參考。")
    note = deep_verify.recheck_note(stats.get("recheck"))
    if note:
        lines.append(note)
    return "\n".join(lines)


@line_usage.tagged("deep")
async def run(webui, http, model, question, *, max_seconds=600, max_tools=40, min_ratio=0.5, now=None,
              recheck=True):
    """回傳 (報告文字, 統計)。研究員交卷失敗、或連一條都沒通過核對時丟 RuntimeError，呼叫端照實說沒查成。"""
    now = now or datetime.now()
    started = time.monotonic()
    dsh = client(http)
    session = f"obd-{now:%Y%m%d}-{uuid.uuid4().hex[:8]}"
    try:
        text = await dsh.task(task_prompt(question, now, max_tools), session, timeout=max_seconds + 240,
                              max_seconds=max_seconds, max_tools=max_tools)
    except DshError as exc:
        if not hit_limit(exc):
            raise
        # 同一個 session 接著要它交卷（已讀過的頁面還在對話裡），只給 1 次工具的額度。
        LOG.info("deep researcher hit its limit (%s); asking it to hand in", exc)
        stats_limit = str(exc)
        text = await wrap_up(dsh, session)
    else:
        stats_limit = ""
        if getattr(text, "finish_reason", "") == "limit":
            # dsh 用戶端現在把「被上限停下」的半成品當 partial 文字交回（不再丟例外）：一樣要它交卷
            LOG.info("deep researcher hit its limit (%s); asking it to hand in", getattr(text, "limit", ""))
            stats_limit = getattr(text, "limit", "") or "limit"
            text = await wrap_up(dsh, session)
    try:
        data = deep_verify.parse_result(text)
    except (ValueError, json.JSONDecodeError):
        LOG.info("deep reply was not JSON; asking once more")
        text = await dsh.task(RETRY_JSON, session, timeout=180, max_seconds=120, max_tools=3)
        data = deep_verify.parse_result(text)  # 再失敗就讓呼叫端照實說
    urls = [s.get("url") for c in data["claims"] if isinstance(c, dict)
            for s in c.get("sources") or [] if isinstance(s, dict) and s.get("url")]
    pages = await deep_verify.load_pages(http, urls, CACHE)
    verified = deep_verify.verify_claims(data, pages, min_ratio)
    stats = {"claims": len(verified["claims"]) + len(verified["dropped"]), "kept": len(verified["claims"]),
             "status": verified["status"], "ratio": verified["ratio"], "pages": len(pages),
             "seconds": round(time.monotonic() - started), "limit": stats_limit}
    LOG.info("deep dsh verified %s/%s claims (%s pages)", stats["kept"], stats["claims"], stats["pages"])
    if verified["status"] == "none":
        raise RuntimeError("deep-no-verified-claims")
    findings = as_findings(verified, data)
    payload = {"question": question, "today": f"{now:%Y-%m-%d}", "note": SYNTH_NOTE, "findings": findings}
    report = await xl_quick.ask_text(webui, model, research.SYNTH_PROMPT,
                                        json.dumps(payload, ensure_ascii=False), 6000,
                                        timeout=research.SUB_TIMEOUT)
    if recheck:
        report, stats["recheck"] = deep_verify.recheck_report(report, pages, question)
    return report, stats
