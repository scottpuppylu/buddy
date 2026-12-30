"""她滑 IG／脆的那支手機，她這邊的一半。做事的那一半在 bridge（social_hand：瀏覽器只有它開得了）。

- 她的工具在另一個行程（mylog_mcp）：一步寫進 line.sqlite3 的 social_steps，等 bridge 做完寫回來，拿走就刪。
- 等太久先跟她說還在載入；再叫同一步會接到原本那一步，不會做兩次（讚不會按兩次）。
- 滑到哪放在資料庫旁邊的 social_scroll.json（social_cli.KEEP_S 內接得回去）：中途被叫走、換一段對話、重開都一樣。
- 她做的、看的、那時候想的，寫進她現有的那一份記憶（her_log；note 走 social_look.save_note），這裡不另開一本。
- 滑了幾則記在原本的 social_feed_runs（who='her'），她的話、設定頁、我記得的事都讀同一份。

抄誰：每一步怎麼走是 social_cli.Scroll；表當信箱、拿走就刪，和 xl_idle_acts 同一種做法。
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import time

import social_cli

LOG = logging.getLogger("line.social_scroll")

STATE = "social_scroll.json"
# 一步最多等幾秒，時間到了手上有幾則先給幾則。醒來不用趕（工具逾時 300 秒，留時間抓圖），他傳訊息來就先停（hurry）；聊天時他在等
WAIT_S = {"wake": 280, "chat": 9}
POLL_S = 0.15
GONE_S = 600        # 做完沒人來拿的，留多久
RUN_GAP_S = 1800    # 隔這麼久沒動，下一次算另外一次滑
SOURCE = {"ig": "ig_login", "threads": "threads_login"}
TITLE = {"ig": "IG 動態", "threads": "Threads 動態"}


def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS social_steps (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, ask TEXT NOT NULL, "
               "state TEXT NOT NULL DEFAULT 'wait', answer TEXT NOT NULL DEFAULT '', done REAL)")


# ---------- 信箱 ----------
def ask(db, on, do, args, until, hurry=lambda: False):
    """叫 bridge 做一步，等到 until（time.monotonic）或 hurry() 說他在等了。回 social_cli.Shell 的結果。"""
    init(db)
    want = json.dumps({"on": on, "do": do, "args": args}, ensure_ascii=False, sort_keys=True)
    with db:
        row = db.execute("SELECT id FROM social_steps WHERE ask=? AND at>?", (want, time.time() - GONE_S)).fetchone()
        step = row[0] if row else db.execute("INSERT INTO social_steps (at, ask) VALUES (?, ?)", (time.time(), want)).lastrowid
    while True:
        row = db.execute("SELECT state, answer FROM social_steps WHERE id=?", (step,)).fetchone()
        if row is None:
            return social_cli.Shell._no("failed", "這一步沒有做成，再叫一次就好")  # noqa: SLF001
        if row[0] == "done":
            with db:
                db.execute("DELETE FROM social_steps WHERE id=?", (step,))
            return json.loads(row[1])
        if time.monotonic() >= until or hurry():
            break
        time.sleep(POLL_S)
    with db:  # 還沒開始做的就收回，不然她走了才按下去
        back = db.execute("DELETE FROM social_steps WHERE id=? AND state='wait'", (step,)).rowcount
    if back:
        return social_cli.Shell._no("waiting", "瀏覽器那邊還沒輪到我這一步，所以沒有做；晚點再叫一次")  # noqa: SLF001
    return social_cli.Shell._no("waiting", "還在載入。再叫一次同一步就接著等（不會做兩次），也可以先去做別的")  # noqa: SLF001


def next_step(db):
    """bridge：拿最早排著的一步。"""
    init(db)
    row = db.execute("SELECT id, ask FROM social_steps WHERE state='wait' ORDER BY id LIMIT 1").fetchone()
    if row is None:
        return None
    with db:
        if not db.execute("UPDATE social_steps SET state='doing' WHERE id=? AND state='wait'", (row[0],)).rowcount:
            return None
    return {"id": row[0], "ask": json.loads(row[1])}


def answer(db, step, got):
    with db:
        db.execute("UPDATE social_steps SET state='done', answer=?, done=? WHERE id=?",
                   (json.dumps(got, ensure_ascii=False), time.time(), step))


def sweep(db, owner, *, restart=False):
    """bridge：收掉沒人來拿的。她按下去了但沒等到結果的，照樣記得；重開時做到一半的讚說不準有沒有成功，也照實記。"""
    init(db)
    now = time.time()
    for step, at, want, state, said in db.execute(
            "SELECT id, at, ask, state, answer FROM social_steps WHERE at<? OR (? AND state='doing')", (now - GONE_S, restart)).fetchall():
        want = json.loads(want)
        got = json.loads(said) if state == "done" else {}
        if want["do"] in social_cli.ANYONE and (got.get("ok") or got.get("state") == "unsure" or state == "doing"):
            shell = social_cli.Shell(want["on"], None)
            args = {k: v for k, v in want["args"].items() if k in ("to", "url", "why")}
            line = got.get("did") or shell.line(want["do"], **args) + "（那時候沒等到回應，不確定有沒有成功）"
            Memory(db, owner, "wake")(want["do"], line, args.get("url", ""), at=at, sure=bool(got.get("ok")))
        with db:
            db.execute("DELETE FROM social_steps WHERE id=?", (step,))
    path = _path(db)
    try:  # 別人的貼文文字不一直放著：過了接得回去的時間就刪
        if now - path.stat().st_mtime > social_cli.KEEP_S:
            path.unlink()
    except OSError:
        pass


# ---------- 滑到哪 ----------
def _path(db):
    import social_look  # noqa: PLC0415
    return social_look.screen_path(db).with_name(STATE)


def load(db):
    try:
        return json.loads(_path(db).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def save(db, data):
    path = _path(db)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


# ---------- 記得 ----------
class Memory:
    """每一步記進她現有的記憶。Scroll.remember 就是叫這個。"""

    def __init__(self, db, owner, side, clock=time.time, round=""):  # noqa: A002
        self.db, self.owner, self.side, self.clock, self.round = db, owner, side, clock, round

    def __call__(self, step, line, url="", *, at=None, sure=True):
        import her_log  # noqa: PLC0415
        at = self.clock() if at is None else at
        if step == "note":
            return note(self.db, self.owner, line, at, url=url, on="threads" if "threads." in url else "ig",
                        session="idle" if self.side == "wake" else self.side)
        her_log.write(self.db, self.owner, "did" if step in social_cli.ANYONE else "saw", line, side=self.side, actor="her", at=at,
                      src_table="social", src_id=f"{step}:{at:.6f}:{url}", evidence=[("url", url)] if url else ())
        run = _run(self.db, at, make=step in social_cli.ANYONE, round=self.round, join=True)
        if run is None:
            return
        row, detail = run
        if step in social_cli.ANYONE and sure:
            did = detail.setdefault("did", {})
            did[step] = did.get(step, 0) + 1
        if step == "leave":
            detail["left"] = True
        with self.db:
            self.db.execute("UPDATE social_feed_runs SET detail=? WHERE id=?", (json.dumps(detail, ensure_ascii=False), row))


def note(db, owner, words, at, *, on, url="", title="", topic="", like=None, session=None):
    """她滑到的東西、她自己的話，記進筆記（scroll 的 note 和 look_note 都走這裡）。同一則再記一次就是改寫。"""
    import social_feed  # noqa: PLC0415
    import social_look  # noqa: PLC0415
    import line_ownlife  # noqa: PLC0415
    line_ownlife.init(db)
    social_feed.init(db)
    old = db.execute("SELECT id FROM ownlife_notes WHERE url=? AND source=? AND at>? ORDER BY id DESC LIMIT 1",
                     (url, SOURCE[on], at - social_cli.KEEP_S)).fetchone() if url else None
    social_look.save_note(db, owner, words, datetime.datetime.fromtimestamp(at), url=url, title=title or TITLE[on], source=SOURCE[on],
                          topic=topic, like=like, note_id=old and old[0], session=session)
    if not old:  # 算進她那一次滑的：記了幾則
        with db:
            db.execute("UPDATE social_feed_runs SET notes=notes+1 WHERE id=(SELECT id FROM social_feed_runs WHERE who='her' AND state='ok' "
                       "AND COALESCE(ended, at)>? ORDER BY id DESC LIMIT 1)", (at - RUN_GAP_S,))


def pressed(db, owner, step, url):
    """這一則她有沒有真的按過（帳上有記）。"""
    if not url or db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='her_log'").fetchone() is None:
        return False
    return db.execute("SELECT 1 FROM her_log WHERE owner=? AND src_table='social' AND kind='did' AND src_id LIKE ? AND instr(text, ?) LIMIT 1",
                      (str(owner), f"{step}:%", url)).fetchone() is not None


def numbered(db, since=0.0):
    """她自己滑到的那幾則，照編號：{n: 貼文}。最後一次滑比 since 早就回空的（那時候編號講的是別的畫面）。"""
    now = load(db) or {}
    if not isinstance(now, dict) or float(now.get("at") or 0) <= since:
        return {}
    return {int(n): post for n, post in (now.get("posts") or now.get("was") or {}).items()}


class Seen:
    """她看過哪幾則：和排程同一張表。真的拿給她看的才算。"""

    def __init__(self, db, clock=time.time, round=""):  # noqa: A002
        self.db, self.clock, self.round = db, clock, round

    def known(self, urls):
        import social_feed  # noqa: PLC0415
        seen = seen_keys(self.db, self.clock())
        return {u for u in urls if social_feed.post_key(u) in seen}

    def add(self, urls):
        import social_feed  # noqa: PLC0415
        if not urls:
            return
        at, keys = self.clock(), list(dict.fromkeys(social_feed.post_key(u) for u in urls))
        row, _detail = _run(self.db, at, round=self.round)
        new = set(keys) - seen_keys(self.db, at)  # 同一則又看到不再算一次
        ig = sum(k.startswith("ig:") for k in new)
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO social_feed_seen VALUES (?, ?)", [(k, at) for k in keys])
            self.db.execute("UPDATE social_feed_runs SET ig=ig+?, threads=threads+?, ended=? WHERE id=?", (ig, len(new) - ig, at, row))


def seen_keys(db, now=None):
    """看過的貼文代碼。舊資料存的是整個網址，一起換成代碼。"""
    import social_feed  # noqa: PLC0415
    return {social_feed.post_key(u) for u in social_feed.seen_urls(db, datetime.datetime.fromtimestamp(now or time.time()))}


def round_of(db, side, at):
    """這是哪一輪：她一次醒來、或一段聊天（隔 RUN_GAP_S 沒滑就算下一段）。"""
    if side == "wake" and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='xl_wake_runs'").fetchone():
        row = db.execute("SELECT wake_id FROM xl_wake_runs WHERE finished IS NULL ORDER BY at DESC LIMIT 1").fetchone()
        if row:
            return f"wake:{row[0]}"
    import social_feed  # noqa: PLC0415
    social_feed.init(db)
    row = db.execute("SELECT detail FROM social_feed_runs WHERE who='her' AND state='ok' AND COALESCE(ended, at)>? ORDER BY id DESC LIMIT 1",
                     (at - RUN_GAP_S,)).fetchone()
    last = json.loads(row[0] or "{}").get("round", "") if row else ""
    return last if last.startswith(f"{side}:") else f"{side}:{at:.3f}"


def _run(db, at, make=True, round="", join=False):  # noqa: A002
    """她這一次滑的那一列（social_feed_runs，who='her'）：(編號, detail)。沒有就開一列；另一輪、過了半夜也是另一列。
    join＝按讚、離開這種跟著剛剛那一次，不管是不是同一輪。"""
    import social_feed  # noqa: PLC0415
    social_feed.init(db)
    row = db.execute("SELECT id, detail, day FROM social_feed_runs WHERE who='her' AND state='ok' AND COALESCE(ended, at)>? ORDER BY id DESC LIMIT 1",
                     (at - RUN_GAP_S,)).fetchone()
    detail, day = json.loads(row[1] or "{}") if row else {}, datetime.datetime.fromtimestamp(at).date().isoformat()
    if row and detail.get("scroll") and not detail.get("left") and (join or not round or (detail.get("round"), row[2]) == (round, day)):
        return row[0], detail
    if not make:
        return None
    detail = {"scroll": True, "did": {}, **({"round": round} if round else {})}
    with db:
        new = db.execute("INSERT INTO social_feed_runs (day, at, ended, state, who, detail) VALUES (?, ?, ?, 'ok', 'her', ?)",
                         (day, at, at, json.dumps(detail))).lastrowid
    return new, detail


def did_words(did):
    return "、".join(f"{social_cli.DID[k]} {n} 次" for k, n in (did or {}).items() if k in social_cli.DID)


# ---------- 工具 ----------
class Remote:
    """一個平台一個：和 social_cli.Shell 同樣的 read、act，做事的在 bridge。"""

    def __init__(self, db, platform, until, hurry=lambda: False):
        self.db, self.platform, self.until, self.hurry = db, platform, until, hurry

    def read(self, what, **args):
        while True:
            got = ask(self.db, self.platform, what, args, self.until, self.hurry)
            if got["state"] != "waiting" or time.monotonic() >= self.until or self.hurry():
                return got  # 頁面載得慢、還有時間：接著等

    def act(self, what, **args):
        got = ask(self.db, self.platform, what, args, self.until)
        if got["state"] == "unsure":  # 送出去了、不確定：也記得，之後她才不會以為沒按過
            self.unsure(what, args)
        return got

    def unsure(self, what, args):
        line = social_cli.Shell(self.platform, None).line(what, **args) + "（沒等到回應，不確定有沒有成功）"
        self.memory(what, line, args.get("url", ""), sure=False)


def scroll(db, owner, side, *, sees=True, wait=None, hurry=lambda: False):
    """hurry()：他剛傳訊息來嗎；是的話往下讀到一半就先交出手上的，按讚那種做到完。"""
    this = round_of(db, side, time.time())
    memory, until = Memory(db, owner, side, round=this), time.monotonic() + (WAIT_S[side] if wait is None else wait)
    shells = {p: Remote(db, p, until, hurry) for p in social_cli.NAMES}
    for shell in shells.values():
        shell.memory = memory

    def halt(why):
        import social_feed  # noqa: PLC0415
        import xl_idle  # noqa: PLC0415
        if not social_feed.held():
            return ""
        xl_idle.queue_act(db, "social", {"leave": True, "why": why[:120]}, session="idle" if side == "wake" else side)
        return "好，先不去了，他會在設定頁看到"
    return social_cli.Scroll(shells, load=lambda: load(db), save=lambda now: save(db, now), seen=Seen(db, round=this), tally=lambda: so_far(db, time.time()), remember=memory, halt=halt, sees=sees)


def use(db, owner, args, *, side, sees=True, hurry=lambda: False):
    """工具 scroll 的一步 → (文字, 圖, 有沒有做成)。"""
    text, images, ok = scroll(db, owner, side, sees=sees, hurry=hurry).use(args)
    if str(args.get("do")) == "open":  # 打開的時候，和聊天、醒來同一份「現在的我」（her_now）
        import her_now  # noqa: PLC0415
        text = "\n\n".join(x for x in (her_now.block(db, owner, time.time()), text) if x)
    return text, images, ok


# ---------- 醒來、聊天、設定頁看得到的事實 ----------
def place(db):
    """滑到一半停在哪；沒有就空字串。"""
    return social_cli.Scroll({}, load=lambda: load(db), save=None, seen=None, remember=None).place()


def days(db, now, back=7):
    """最近幾天她自己滑的：[{"day", "times", "ig", "threads", "did", "notes"}]，新的在前，沒滑的那天不列。times＝幾輪（round_of）。"""
    import social_feed  # noqa: PLC0415
    social_feed.init(db)
    since = (datetime.datetime.fromtimestamp(now) - datetime.timedelta(days=back - 1)).date().isoformat()
    out, rounds = {}, {}
    for row, day, ig, threads, notes, detail in db.execute(
            f"SELECT id, day, ig, threads, notes, detail FROM social_feed_runs WHERE who='her' AND day>=? AND {social_feed.SCROLLED} ORDER BY id DESC",
            (since,)).fetchall():
        one = out.setdefault(day, {"day": day, "times": 0, "ig": 0, "threads": 0, "notes": 0, "did": {}})
        detail = json.loads(detail or "{}")
        rounds.setdefault(day, set()).add(detail.get("round") or row)
        one["times"] = len(rounds[day])
        for key, n in (("ig", ig), ("threads", threads), ("notes", notes)):
            one[key] += int(n or 0)
        for step, n in (detail.get("did") or {}).items():
            one["did"][step] = one["did"].get(step, 0) + n
    return list(out.values())


def lately(db, owner, now, within=12 * 3600, most=6):
    """最近這段時間她自己滑的時候按了什麼：一行，新的在前。"""
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='her_log'").fetchone() is None:
        return ""
    import her_log  # noqa: PLC0415
    if her_log.standby_state(db, owner) != "off":
        return ""
    rows = db.execute("SELECT at, text FROM her_log WHERE owner=? AND src_table='social' AND kind='did' AND at>? AND at<=? ORDER BY at DESC, id DESC",
                      (str(owner), now - within, now)).fetchall()
    if not rows:
        return ""
    more = f"（還有 {len(rows) - most} 件，用 my_log 的 feed 查）" if len(rows) > most else ""
    return "我滑的時候按的：" + "；".join(f"{time.strftime('%H:%M', time.localtime(at))} {text}" for at, text in rows[:most]) + more


def floors(db, owner):
    """他期待的最低標準（設定頁）：({"ig": 則數, "threads": 則數}, 幾輪內)。設 0、或那個平台他關掉了，就不在裡面。"""
    import line_ownlife  # noqa: PLC0415
    import social_feed  # noqa: PLC0415
    want = {p: int(line_ownlife.get(db, owner, f"want_{p}")) for p in social_feed.settings(db, owner)["platforms"]}
    return {p: n for p, n in want.items() if n}, int(line_ownlife.get(db, owner, "want_rounds"))


def asked(want, rounds):
    """他交代的這件事，一句；兩邊都是 0 就空字串。"""
    if not want:
        return ""
    where = {"ig": "滑 IG", "threads": "滑脆"}[next(iter(want))] if len(want) == 1 else "滑 IG 和脆"
    each = "、".join({"ig": " IG 至少 {} 則", "threads": "脆至少 {} 則"}[p].format(n) for p, n in want.items())
    return (f"他交給我的每天的事：自己{where}。他期待的最低標準是一天{f' {rounds} 輪內' if rounds else ''}{each}；"
            "想多看當然可以，沒有最多。怎麼滑、看什麼、按不按讚都我自己決定")


def progress(db, now, want, platforms, back=0):
    """今天（back=1 昨天）滑了幾輪、兩邊各看了幾則、離他的最低標準各差幾則。只有數字，不催。"""
    day = (datetime.datetime.fromtimestamp(now) - datetime.timedelta(days=back)).date().isoformat()
    one = next((d for d in days(db, now, back + 1) if d["day"] == day), None)
    each = []
    for p in platforms:
        n, floor = one[p] if one else 0, want.get(p)
        gap = "" if not floor else f"（離最低標準{'' if back else '還'}差 {floor - n}）" if n < floor else "（過了他期待的最低標準）" if back \
            else "（過了他期待的最低標準，想看可以繼續看）"
        each.append(f"{'IG ' if p == 'ig' else social_cli.NAMES[p] + ' '}{n} 則{gap}")
    when = "昨天" if back else "今天"
    head = f"{when}滑了 {one['times']} 輪" if one else f"{when}{'沒去滑' if back else '還沒滑'}"
    if not one and not want:
        return head
    did = did_words(one["did"]) if one else ""
    return f"{head}：{'、'.join(each)}" + (f"；{did}" if did else "")


def lines(db, now, owner, *, yesterday=True, spot=True, standard=True):
    """醒來和聊天看到的：今天做到哪、滑到一半停在哪；昨天（一天說一次）；他交代的這件事、離最低標準差多少（standard）。
    醒來時最低標準也一天只說一次：每次都說的話，她會整段都在算還差多少，他剛說的話反而沒提。"""
    import social_feed  # noqa: PLC0415
    want, rounds = floors(db, owner)
    if not standard:
        want = {}
    on = social_feed.settings(db, owner)["platforms"]
    return [x for x in (asked(want, rounds), progress(db, now, want, on), place(db) if spot else "",
                        progress(db, now, want, on, back=1) if yesterday else "") if x]


def so_far(db, now):
    """今天到現在兩邊各看了幾則（只有數字）。"""
    one = next(iter(days(db, now, 1)), None)
    return f"今天到現在：IG {one['ig']} 則、脆 {one['threads']} 則" if one else ""


def today(db, now, owner):
    """定下次醒來時附的那一句；他沒有交代則數就不附。"""
    import social_feed  # noqa: PLC0415
    want, _rounds = floors(db, owner)
    return progress(db, now, want, social_feed.settings(db, owner)["platforms"]) if want else ""


def panel(db, now):
    """設定頁一天一行。"""
    return [f"{d['day'][5:]}　滑 {d['times']} 輪，IG {d['ig']} 則、脆 {d['threads']} 則"
            + (f"，{did_words(d['did'])}" if d["did"] else "") + (f"，記了 {d['notes']} 則" if d["notes"] else "") for d in days(db, now)]
