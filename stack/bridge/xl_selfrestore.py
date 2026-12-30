"""退回到任一時間點。他隨時可以；她自己不能用。

三步：
1. 寫回：該時間點以前最近的快照＋快照之後到該時間點的改變帳 → 當時的狀態；用追加的方式寫回，每個系統追加一列帳
   （actor＝him／admin，rollback_of＝被退回的那些列）。舊列一律不刪。
2. 換代：xl_persona.begin_generation，並立 self_change_flags.force_rotate（聊天和閒時兩條會話下一輪開新一代；
   會話端：xl_host 聊天主會話換代前讀（記 force_rotate_done:chat）、閒時醒來讀（記 force_rotate_done:idle），
   同一個 change_id 只換一次）。
3. 讓她知道：生活帳（life_log）追加一筆中性的事實。

涵蓋 persona、setting、mind；加上 us、him（xl_bond）、links（xl_links）和 handoff（xl_handoff，換代便條）。
自我記憶的表還沒有。
mind 的狀態 sha 不算 dropped 的項目（xl_mind 只追加，退回時把之後新增的項目標 dropped）。
us／him／links／handoff 的每一列帳都帶完整的 op（add／fix／move_out／drop／restore），從快照往後套就是精確的狀態；
快照裡沒有這幾個系統（表建好以前的快照）就從空的開始、把帳從頭套一次。退回時舊列只標 invalid_at，不刪。
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
import time
from pathlib import Path

from her_name import HER
import xl_selfchange as SC

SYSTEMS_RESTORABLE = ("persona", "setting", "mind", "us", "him", "links", "handoff", "mood", "cabinet")
EXACT_REPLAY = ("us", "him", "links", "handoff", "mood", "cabinet")  # 帳裡有完整 op，可以從頭套


def _replay(db, state, since, until, systems, full=()):
    """快照之後到目標時間的改變帳：persona 和 setting 用 after 補上；mind 不用帳，plan 直接照時間算；
    us／him／links 照 op 精確套上。full 裡的系統（快照沒有它）從最早的帳開始套。"""
    import xl_bond  # noqa: PLC0415
    import xl_handoff  # noqa: PLC0415
    import xl_links  # noqa: PLC0415
    start = min([float(since)] + [0.0 for _ in full])
    for at, sysname, item, before, after in db.execute(
            "SELECT at, system, item, before, after FROM self_change_log WHERE at > ? AND at <= ? ORDER BY id",
            (start, until)):
        if sysname not in systems or (sysname not in full and at <= since):
            continue
        value = json.loads(after) if after else None
        if sysname in ("us", "him"):
            state[sysname] = xl_bond.replay(state.get(sysname, []), value, json.loads(before) if before else None)
            continue
        if sysname == "links":
            state["links"] = xl_links.replay(state.get("links", []), value)
            continue
        if sysname == "handoff":
            state["handoff"] = xl_handoff.replay(state.get("handoff", []), value)
            continue
        if sysname == "cabinet":
            import xl_cabinet  # noqa: PLC0415
            state["cabinet"] = xl_cabinet.replay(state.get("cabinet", []), value, json.loads(before) if before else None)
            continue
        if sysname == "mood":
            import line_mood  # noqa: PLC0415
            state["mood"] = line_mood.replay(state.get("mood", []), value)
            continue
        if sysname == "persona":
            if isinstance(value, list):
                state["persona"] = [{"key": k, "ord": i, "title": t, "body": b} for i, (k, t, b) in enumerate(value)]
            elif isinstance(value, str):
                rows = state.setdefault("persona", [])
                row = next((r for r in rows if r["key"] == item), None)
                if row:
                    row["body"] = value
                elif value.startswith("## "):  # 她後來多寫的一節（xl_persona.add_section）
                    rows.append({"key": item, "ord": len(rows), "title": value.splitlines()[0][3:].strip(), "body": value})
        elif sysname == "setting":
            rows = {r["key"]: r for r in state.get("setting", [])}
            if value is None:
                rows.pop(item, None)
            else:
                rows[item] = {"key": item, "value": str(value)}
            state["setting"] = [rows[k] for k in sorted(rows)]


def plan(db, systems, to):
    """回 dict：target（各系統目標狀態）、current、diff（哪些系統會變）、rollback_of、snapshot。"""
    SC.init(db)
    snap = SC.snapshot_at(db, to)
    if snap is None:
        raise ValueError("目標時間以前沒有任何快照，不能退回")
    sid, sat, state = snap
    target = {k: v for k, v in state.items() if k in systems}
    full = tuple(k for k in systems if k in EXACT_REPLAY and k not in state)
    for k in full:
        target[k] = []
    _replay(db, target, sat, float(to), systems, full)
    current = {k: v for k, v in SC.state_rows(db).items() if k in systems}
    if "mind" in current:
        target["mind"] = SC.mind_rows(db, to)
    rolled = [r[0] for r in db.execute(
        "SELECT id FROM self_change_log WHERE at > ? AND system IN (%s) ORDER BY id" % ",".join("?" * len(systems)),
        (float(to), *systems))]
    changed = [k for k in systems if SC.system_sha(k, target.get(k, [])) != SC.system_sha(k, current.get(k, []))]
    return {"snapshot": sid, "snapshot_at": sat, "target": target, "current": current, "changed": changed,
            "rollback_of": rolled}


def _restore_persona(db, rows, actor, session, rolled, to, now):
    import xl_persona  # noqa: PLC0415
    before = [[r[0], r[1], r[2]] for r in db.execute("SELECT key, title, body FROM persona_self ORDER BY ord")]
    with SC.change(db, "persona", "restore", session=session, actor=actor, before=before,
                   after=[[r["key"], r["title"], r["body"]] for r in rows], rollback_of=rolled, now=now):
        xl_persona._replace(db, [(r["key"], r["title"], r["body"]) for r in rows], actor, f"restore:{to}", now)  # noqa: SLF001
        xl_persona._snapshot(db, "rollback", actor, f"退回到 {_t(to)}", now)  # noqa: SLF001 - 同一套版本表


def _restore_setting(db, rows, actor, session, rolled, now):
    target = {r["key"]: r["value"] for r in rows}
    current = {f"{c}:{s}:{n}": v for c, s, n, v in db.execute(
        "SELECT channel, sender, name, value FROM inner_settings WHERE sender != '__meta__'")}
    with SC.change(db, "setting", "restore", session=session, actor=actor, before=current, after=target,
                   rollback_of=rolled, now=now):
        for key in sorted(set(current) | set(target)):
            channel, sender, name = key.split(":", 2)
            if key not in target:
                db.execute("DELETE FROM inner_settings WHERE channel=? AND sender=? AND name=?", (channel, sender, name))
            elif current.get(key) != target[key]:
                db.execute("INSERT OR REPLACE INTO inner_settings VALUES (?, ?, ?, ?)",
                           (channel, sender, name, target[key]))


def _restore_mind(db, to, actor, session, rolled, now):
    """每一件事照鏈往回找到那一刻的樣子（狀態和到期日），那一刻還沒有的就收起來。只追加新列。"""
    import xl_mind  # noqa: PLC0415
    latest = db.execute("SELECT m.id, m.owner, m.at, m.state, m.due_at, m.why, m.supersedes FROM xl_mind m WHERE NOT "
                        "EXISTS (SELECT 1 FROM xl_mind n WHERE n.supersedes = m.id)").fetchall()
    for mid, owner, at, state, due, why, older in latest:
        then = (at, state, due, why, older)
        while then is not None and then[0] > to:
            then = db.execute("SELECT at, state, due_at, why, supersedes FROM xl_mind WHERE id=?",
                              (then[4],)).fetchone() if then[4] else None
        want, want_due, want_why = ("dropped", due, why) if then is None else (then[1], then[2], then[3])
        if (state, due) != (want, want_due):
            xl_mind.transition(db, owner, mid, want, why=want_why, src="restore", due_at=want_due,
                               clear_due=want_due is None, now=now, actor=actor, session=session, rollback_of=rolled)


def _ids(db, system):
    return {r[0] for r in db.execute("SELECT id FROM self_change_log WHERE system=?", (system,))}


def _t(stamp):
    return datetime.datetime.fromtimestamp(float(stamp)).strftime("%Y-%m-%d %H:%M")


def apply(db, systems, to, *, actor, reason, now=None):
    """真的退回。回 plan＋after_shas。"""
    if actor not in ("him", "admin"):
        raise PermissionError("只有你可以退回（她自己不能用退回工具）")
    if actor == "admin" and not str(reason or "").strip():
        raise PermissionError("退回要寫原因（底線／防護出事，或他說要退）")
    now = time.time() if now is None else float(now)
    result = plan(db, systems, to)
    session = "him" if actor == "him" else "admin"
    rolled = result["rollback_of"]
    if "persona" in result["changed"]:
        _restore_persona(db, result["target"].get("persona", []), actor, session, rolled, to, now)
    if "setting" in result["changed"]:
        _restore_setting(db, result["target"].get("setting", []), actor, session, rolled, now)
    if "mind" in result["changed"]:
        _restore_mind(db, float(to), actor, session, rolled, now)
    for zone in ("us", "him"):
        if zone in result["changed"]:
            import xl_bond  # noqa: PLC0415
            xl_bond.restore(db, zone, result["target"].get(zone, []), actor=actor, session=session,
                            rolled=[r for r in rolled if r in _ids(db, zone)], now=now)
    if "links" in result["changed"]:
        import xl_links  # noqa: PLC0415
        xl_links.restore(db, result["target"].get("links", []), actor=actor, session=session,
                         rolled=[r for r in rolled if r in _ids(db, "links")], now=now)
    if "handoff" in result["changed"]:
        import xl_handoff  # noqa: PLC0415
        xl_handoff.restore(db, result["target"].get("handoff", []), actor=actor, session=session,
                           rolled=[r for r in rolled if r in _ids(db, "handoff")], now=now)
    if "cabinet" in result["changed"]:
        import xl_cabinet  # noqa: PLC0415
        xl_cabinet.restore(db, result["target"].get("cabinet", []), actor=actor, session=session,
                           rolled=[r for r in rolled if r in _ids(db, "cabinet")], now=now)
    if "mood" in result["changed"]:
        import line_mood  # noqa: PLC0415
        line_mood.restore(db, result["target"].get("mood", []), actor=actor, session=session,
                          rolled=[r for r in rolled if r in _ids(db, "mood")], now=now)
    # 第 2 步：換代
    try:
        import xl_persona  # noqa: PLC0415
        xl_persona.begin_generation(db, now, sync=False)
    except Exception:  # noqa: BLE001 - 表還沒建（沒有人設）就跳過
        pass
    last = db.execute("SELECT MAX(id) FROM self_change_log").fetchone()[0]
    SC.set_flag(db, "force_rotate", json.dumps({"sessions": ["chat", "idle"], "change_id": last, "to": to}), now)
    # 第 3 步：讓她知道
    fact = f"{_t(to)} 之後到 {_t(now)} 我在 {'、'.join(systems)} 的改變被退回了，原因：{reason or '他說要退'}"
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='life_log'").fetchone():
        with db:
            db.execute("INSERT INTO life_log (day, at, kind, what, source, created_at) VALUES (?, ?, 'event', ?, "
                       "'selfchange', ?)", (datetime.datetime.fromtimestamp(now).strftime("%Y-%m-%d"), now, fact, now))
        _to_ledger(db, now)
    result["after_shas"] = SC.state_shas({k: v for k, v in SC.state_rows(db).items() if k in systems})[0]
    result["fact"] = fact
    return result


def _to_ledger(db, now):
    """退回的事實和哪些不算數了，同時進她的帳。"""
    import her_log  # noqa: PLC0415
    import her_log_old  # noqa: PLC0415
    import schedule_host  # noqa: PLC0415
    her_log_old.follow(db, "life_log")
    try:
        her_log.note_void(db, schedule_host.owner(db), now=now)
    except Exception as exc:  # noqa: BLE001 - 每天對帳會再補
        her_log.failed(db, "void", type(exc).__name__)


def restore_diary(db, to, *, actor, reason, now=None):
    """她的小日記退回到某時間點。日記是一天一篇、每一版都留著的表（xl_diary），
    不放進快照比對（SYSTEMS_RESTORABLE），另外走這裡：每一天追加一版＋改變帳一列，再讓她知道。"""
    import xl_diary  # noqa: PLC0415
    now = time.time() if now is None else float(now)
    done = xl_diary.restore_to(db, to, actor=actor, reason=reason, now=now)
    if done and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='life_log'").fetchone():
        fact = f"{_t(to)} 之後到 {_t(now)} 我的日記（{'、'.join(d['day'] for d in done)}）被退回了，原因：{reason or '他說要退'}"
        with db:
            db.execute("INSERT INTO life_log (day, at, kind, what, source, created_at) VALUES (?, ?, 'event', ?, "
                       "'selfchange', ?)", (datetime.datetime.fromtimestamp(now).strftime("%Y-%m-%d"), now, fact, now))
        _to_ledger(db, now)
    return done


def _main_diary(args, to):
    import sqlite3  # noqa: PLC0415
    import xl_diary  # noqa: PLC0415
    if args.dry_run:
        import xl_selfreport  # noqa: PLC0415
        db = xl_selfreport.ro_open(args.db)
        view = {"diary": xl_diary.restore_plan(db, to)}
    else:
        db = sqlite3.connect(args.db)
        view = {"diary": restore_diary(db, to, actor=args.actor, reason=args.reason)}
    db.close()
    print(json.dumps(view, ensure_ascii=False, indent=1, default=str))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=f"{HER}改變帳：退回到任一時間點")
    parser.add_argument("--system", required=True, choices=(*SYSTEMS_RESTORABLE, "diary", "all"))
    parser.add_argument("--to", required=True, help="YYYY-MM-DD HH:MM（本機時間）")
    parser.add_argument("--actor", required=True, choices=("him", "admin"))
    parser.add_argument("--reason", default="")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--db", default=str(Path(__file__).resolve().parents[2] / "runtime" / "phone" / "line.sqlite3"))
    args = parser.parse_args(argv)
    systems = SYSTEMS_RESTORABLE if args.system == "all" else (args.system,)
    to = datetime.datetime.strptime(args.to, "%Y-%m-%d %H:%M").timestamp()
    import sqlite3  # noqa: PLC0415
    if args.system == "diary":
        return _main_diary(args, to)
    if args.dry_run:
        import xl_selfreport  # noqa: PLC0415
        db = xl_selfreport.ro_open(args.db)
        result = plan(db, systems, to)
    else:
        db = sqlite3.connect(args.db)
        result = apply(db, systems, to, actor=args.actor, reason=args.reason)
    db.close()
    view = {k: result[k] for k in ("snapshot", "changed", "rollback_of") if k in result}
    view["diff"] = {k: SC.make_diff(result["current"].get(k), result["target"].get(k)) for k in result["changed"]}
    print(json.dumps(view, ensure_ascii=False, indent=1, default=str))
    if args.system == "all":  # all＝連日記一起退
        return _main_diary(args, to)
    return 0


if __name__ == "__main__":
    sys.exit(main())
