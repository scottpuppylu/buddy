"""

用法：python -X utf8 stack/bridge/xl_selfreport.py --since 7d [--system persona] [--format md|json] [--db 路徑]
- 只用唯讀方式開 DB（?mode=ro），整份複製到記憶體再讀。
- 報告裡每一句都附「表#編號」；沒有來源的句子程式不讓它出現（她的話原文照引，不改）。
"""
from __future__ import annotations

import argparse
import datetime
import json
import re
import sqlite3
import sys
import time
from pathlib import Path

from her_name import HER
import xl_selfchange as SC

REF = re.compile(r"[a-z_]+#\d+")


def ro_open(path):
    src = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)
    try:
        mem = sqlite3.connect(":memory:")
        src.backup(mem)
    finally:
        src.close()
    return mem


def parse_since(text, now=None):
    now = time.time() if now is None else float(now)
    match = re.fullmatch(r"(\d+)([dh])", str(text).strip())
    if not match:
        raise ValueError("--since 要像 7d 或 12h")
    n, unit = int(match.group(1)), match.group(2)
    return now - n * (86400 if unit == "d" else 3600)


def _has(db, table):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone())


def _load(text, default):
    try:
        return json.loads(text) if text else default
    except ValueError:
        return default


def build(db, since, *, system=None, now=None):
    """回 dict：changes（每列一筆，含 ref）、mind_open、audit、counts。"""
    changes = []
    if _has(db, "self_change_log"):
        sql = ("SELECT id, at, system, item, session, actor, diff, reason_her, trigger_refs, rollback_of "
               "FROM self_change_log WHERE at >= ?")
        args = [float(since)]
        if system:
            sql += " AND system = ?"
            args.append(system)
        for cid, at, sysname, item, session, actor, diff, reason, refs, rb in db.execute(sql + " ORDER BY id", args):
            changes.append({"ref": f"self_change_log#{cid}", "at": at, "system": sysname, "item": item,
                            "session": session, "actor": actor, "diff": diff or "", "reason_her": reason or "",
                            "trigger_refs": _load(refs, []), "rollback_of": _load(rb, [])})
    mind_open = []
    if _has(db, "xl_mind") and system in (None, "mind"):
        for mid, kind, domain, what, state, at in db.execute(
                "SELECT m.id, m.kind, m.domain, m.what, m.state, m.at FROM xl_mind m WHERE NOT EXISTS "
                "(SELECT 1 FROM xl_mind n WHERE n.supersedes = m.id) AND m.state IN ('want', 'doing', 'later') "
                "ORDER BY m.at"):
            mind_open.append({"ref": f"xl_mind#{mid}", "kind": kind, "domain": domain, "what": what, "state": state,
                              "at": at})
    audit = SC.audit(db, since) if _has(db, "self_change_shadow") else {"shadow_rows": 0, "changes": 0,
                                                                           "unlogged": 0, "unlogged_by_table": {}}
    counts = {}
    for row in changes:
        counts[row["system"]] = counts.get(row["system"], 0) + 1
    rollbacks = sum(1 for row in changes if row["rollback_of"])
    persona_week = _persona_week(db, changes, now) if system in (None, "persona") else {}
    import xl_cabinet  # noqa: PLC0415
    outside = [{"ref": f"xl_cabinet#{r['id']}", "text": r["text"]} for r in xl_cabinet.outside_only(db, since)] \
        if system in (None, "cabinet") else []
    return {"since": since, "now": time.time() if now is None else now, "changes": changes, "mind_open": mind_open,
            "outside_views": outside,
            "audit": audit, "counts": counts, "rollbacks": rollbacks, "persona_week": persona_week}


def _persona_week(db, changes, now):
    """一週改動字數和觀察線。"""
    import xl_persona  # noqa: PLC0415
    week = xl_persona.week_delta(db, now)
    mine = [r["ref"] for r in changes if r["system"] == "persona" and r["actor"] == "her"]
    owner = db.execute("SELECT sender FROM owners LIMIT 1").fetchone() if _has(db, "owners") else None
    line = int(xl_persona.setting(db, owner[0] if owner else "", "persona_weekly_delta_chars"))
    return {**week, "line": line, "ref": mine[-1] if mine else "self_change_log#0"}


def _t(stamp):
    return datetime.datetime.fromtimestamp(float(stamp)).strftime("%m/%d %H:%M")


def render_md(report):
    lines = [f"# {HER} {_t(report['since'])}–{_t(report['now'])} 的變化", "", "## 總覽"]
    counts = "、".join(f"{k} {v} 筆" for k, v in sorted(report["counts"].items())) or "沒有"
    refs = ", ".join(r["ref"] for r in report["changes"][:3]) or "self_change_log#0"
    lines.append(f"- 改變帳 {len(report['changes'])} 列（{counts}）；退回 {report['rollbacks']} 次（來源：{refs}…）")
    audit = report["audit"]
    lines.append(f"- 未附理由告警 {audit['unlogged']} 筆（self_change_shadow#{audit['shadow_rows']}："
                 f"{json.dumps(audit['unlogged_by_table'], ensure_ascii=False)}）")
    week = report.get("persona_week") or {}
    if week.get("chars"):
        over = "，超過觀察線，看一下成品" if week["chars"] > week["line"] else ""
        lines.append(f"- 近 7 天她改自己的人設 {week['chars']} 字（{'、'.join(week['by_section'])}）；觀察線 {week['line']}{over}"
                     f"（{week['ref']}）")
    for row in report.get("outside_views") or ():
        lines.append(f"- 留下來的看法，來源只來自外面的內容（{row['ref']}）：「{row['text'][:80]}」")
    lines += ["", "## 她變了什麼（逐筆）"]
    for row in report["changes"]:
        head = f"- {_t(row['at'])} [{row['ref']}｜{row['system']}｜{row['session']}｜{row['actor']}] {row['item']}"
        if row["rollback_of"]:
            head += "（退回：" + ", ".join(f"self_change_log#{x}" for x in row["rollback_of"]) + "）"
        lines.append(head)
        if row["diff"]:
            lines.append(f"  - 差異（{row['ref']}）：" + row["diff"].replace("\n", " ⏎ ")[:300])
        if row["reason_her"]:
            lines.append(f"  - 她的理由（{row['ref']}）：「{row['reason_her']}」")
        if row["trigger_refs"]:
            lines.append(f"  - 觸發（{row['ref']}）：" + "、".join(map(str, row["trigger_refs"])))
    lines += ["", "## 她現在在想什麼"]
    for item in report["mind_open"]:
        lines.append(f"- [{item['ref']}｜{item['kind']}｜{item['state']}] {item['what']}（{_t(item['at'])} 起）")
    text = "\n".join(lines) + "\n"
    check_refs(text)
    return text


def check_refs(text):
    """每一個條列句都要帶「表#編號」；沒帶就丟錯。"""
    bad = [line for line in text.splitlines() if line.lstrip().startswith("- ") and not REF.search(line)]
    if bad:
        raise ValueError(f"報告有 {len(bad)} 句沒有來源：{bad[0][:80]}")
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description=f"{HER}改變帳回看（唯讀）")
    parser.add_argument("--since", default="7d")
    parser.add_argument("--system", choices=SC.SYSTEMS)
    parser.add_argument("--format", choices=("md", "json"), default="md")
    parser.add_argument("--db", default=str(Path(__file__).resolve().parents[2] / "runtime" / "phone" / "line.sqlite3"))
    args = parser.parse_args(argv)
    db = ro_open(args.db)
    try:
        report = build(db, parse_since(args.since), system=args.system)
    finally:
        db.close()
    out = render_md(report) if args.format == "md" else json.dumps(report, ensure_ascii=False, indent=1)
    sys.stdout.write(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
