"""夥伴記憶的每日備份、數量驟減警示與還原。

- 每天一次（台北時間 04:00 之後的第一個排程週期）把記憶庫的全部記憶存成
  runtime/memory-backups/memories-YYYYMMDD.json.gz，保留 BACKUP_DAYS 天。gzip 之後一百多條
  記憶只有幾 KB，不佔空間；不呼叫任何 AI 模型。
- 這次的數量比上一份備份少了 DROP_RATIO 以上（而且至少 DROP_MIN 條）時，推一則 LINE 提醒主人，
  附上可以還原的備份日期。數量變少不一定是壞事（例如手動整理），所以只提醒、不自動還原。
- 還原：python line_memory_backup.py --restore <備份檔> [--dry-run]
  只把備份裡有、但現在找不到相同內容的記憶加回去，不會改動或刪除現有記憶。
- 資料庫快照（每天、保留 DB_DAYS 天，SQLite backup API、唯讀開來源）：主資料庫、對話封存、本機記憶庫
  xl_memory.sqlite3（有才拍），放 memory-backups。
  還原：python line_memory_backup.py --restore-db <快照> --to <還不存在的路徑>（不覆蓋現有的庫）。
"""
from __future__ import annotations

import argparse
import asyncio
import gzip
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path

import httpx

from her_name import HER
import line_care
import line_context
import line_facts
import line_memory

LOG = logging.getLogger("line_memory_backup")

ROOT = Path(__file__).resolve().parents[2]


def _db_path():
    return Path(os.path.abspath(os.environ.get("DB_PATH", "bridge.sqlite3")))


def _live():
    """用的是不是正式那份資料庫（runtime/phone 裡的）。測試、比對腳本開整個 app 時不是。"""
    return os.path.normcase(_db_path().parent) == os.path.normcase(ROOT / "runtime" / "phone")


# 不是正式那份資料庫，備份和鏡像就放在它自己旁邊，測試、比對腳本才不會把正式的備份蓋成空的
FOLDER = Path(os.environ.get("LINE_MEMORY_BACKUPS", "").strip()
              or (ROOT / "runtime" if _live() else _db_path().parent) / "memory-backups")
BACKUP_DAYS = 30
BACKUP_HOUR = 4
DROP_RATIO = 0.10
DROP_MIN = 3
FIELDS = ("id", "content", "type", "path", "created_at", "updated_at")


def _files(folder):
    return sorted(Path(folder).glob("memories-*.json.gz"))


def read(path):
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        data = json.load(handle)
    return data.get("memories") if isinstance(data, dict) else data


def _content_hash(rows):
    encoded = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def xl_memory_db():
    """本機記憶庫（記憶，line_xl_store）：和功能宿主開庫用同一個路徑規則
    （XL_MEM_DB ＞ DB_PATH 旁邊的 xl_memory.sqlite3）。全新安裝、還沒記過東西時這個檔不存在，就不備份。"""
    import line_xl_store  # noqa: PLC0415 - 只有拍快照才需要

    return Path(os.path.abspath(line_xl_store.default_path()))


def _expected_databases():
    """每天拍快照的一般資料庫：主資料庫（大腦 xl-host 也寫這份：xl_mind、xl_rotation、xl_after…）、
    對話封存（記憶事件、出處、日記、usage…）、本機記憶庫（有才拍）。同一個檔只拍一次。"""
    db_path = _db_path()
    out = []
    for source in (db_path, db_path.with_name("line_archive.sqlite3"), xl_memory_db()):
        if source.is_file() and source not in out:
            out.append(source)
    return out


def write(memories, folder=None, now=None, *, context=None):
    """存一份備份；同一天重存會覆蓋當天那份。寫完先驗證暫存檔再取代，並帶 SHA-256 與出處詮釋資料。"""
    folder = Path(folder or FOLDER)
    folder.mkdir(parents=True, exist_ok=True)
    now = now or datetime.now()
    path = folder / f"memories-{now:%Y%m%d}.json.gz"
    before = None
    for older in reversed([p for p in _files(folder) if p != path]):
        try:  # 上一份壞掉（例如寫到一半斷電）就往前找；不能讓一份壞檔卡住之後每天的備份
            before = len(read(older))
            break
        except (OSError, ValueError, EOFError, TypeError) as exc:
            LOG.warning("skipping unreadable backup %s (%s)", older.name, type(exc).__name__)
    rows = [{k: m.get(k) for k in FIELDS if k in m} for m in memories]
    if context is not None and hasattr(context, "db"):
        try:
            imp = context.importance_of()
        except sqlite3.Error:
            imp = {}
        try:
            meta = line_facts.meta(context.db)
        except sqlite3.Error:
            meta = {}
        sources = {}
        try:
            for mid, evidence, said_at, speaker, chat_id, msg_id, channel in context.db.execute(
                "SELECT memory_id, evidence, said_at, speaker, chat_id, msg_id, channel "
                "FROM memory_source ORDER BY id ASC"
            ):
                if mid:
                    sources[str(mid)] = {
                        k: v for k, v in (
                            ("evidence", evidence), ("said_at", said_at), ("speaker", speaker),
                            ("chat_id", chat_id), ("msg_id", msg_id), ("channel", channel),
                        ) if v is not None
                    }
        except sqlite3.Error:
            sources = {}
        for row in rows:
            mid = str(row.get("id") or "")
            if not mid:
                continue
            if mid in imp:
                row["importance"] = imp[mid]
            if mid in meta:
                row["meta"] = meta[mid]
            if sources.get(mid):
                row["source"] = sources[mid]
    payload = {
        "schema_version": 2,
        "saved_at": now.isoformat(timespec="seconds"),
        "count": len(rows),
        "sha256": _content_hash(rows),
        "memories": rows,
    }
    tmp = path.with_suffix(".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False)
    if not verify(tmp, len(rows)):
        tmp.unlink(missing_ok=True)
        raise ValueError("backup verification failed")
    os.replace(tmp, path)
    for old in _files(folder)[:-BACKUP_DAYS]:
        old.unlink()
    return path, before


def dropped(before, after):
    return before is not None and before - after >= DROP_MIN and (before - after) >= before * DROP_RATIO


def latest(folder=None):
    files = _files(folder or FOLDER)
    if not files:
        return None
    try:
        count = len(read(files[-1]))
    except (OSError, ValueError):
        count = None
    stamp = datetime.fromtimestamp(files[-1].stat().st_mtime)
    return {"file": files[-1].name, "at": f"{stamp:%m/%d %H:%M}", "count": count, "kept": len(files)}


DB_DAYS = 7
# 3-2-1 備份原則的「另一份放在別的媒體」：每天把記憶備份和資料庫快照再複製一份到另一顆實體硬碟。
# 路徑、開關都在設定頁改（存在 care_marks）。環境變數 LINE_BACKUP_MIRROR 可改預設。
# 不知道你有哪顆硬碟時預設是空的：沒填就不複製、不提醒。
HOME_MIRROR = ""
MIRROR = os.environ.get("LINE_BACKUP_MIRROR", "").strip() or (
    HOME_MIRROR if _live() else str(_db_path().parent / "backup-mirror"))

STALE_H = 30  # 每天做一次，超過這麼久沒有新的一份就是排程沒跑


def health(db, now=None, folder=None):
    """給 /health 和設定頁：每種備份最近成功是幾小時前（只看檔案時間，不讀內容）；太久沒做就有 alert。
    {"memories_h", "snapshot_h", "mirror_h"（鏡像開著才有）, "alert"（平常沒有）}；從沒做過的是 None。"""
    now, folder = now or datetime.now(), Path(folder or FOLDER)

    def hours(stamp):
        return None if stamp is None else round(max(0.0, (now - stamp).total_seconds()) / 3600, 1)

    def newest(pattern):
        return max((datetime.fromtimestamp(p.stat().st_mtime) for p in folder.glob(pattern)), default=None)

    snaps = [newest(f"{source.stem}-????????.sqlite3") for source in _expected_databases()]
    out = {"memories_h": hours(newest("memories-????????.json.gz")),
           "snapshot_h": hours(min(snaps)) if snaps and None not in snaps else None}
    cfg = mirror_settings(db)
    if cfg["on"] and cfg["path"]:
        last = None
        try:  # 記下來的「月/日 時:分」沒有年份：算出來在未來就是去年的
            last = datetime.strptime(f"{now.year}/{cfg['last'][:11]}", "%Y/%m/%d %H:%M")
            last = last.replace(year=now.year - 1) if last > now + timedelta(days=1) else last
        except ValueError:
            pass
        out["mirror_h"] = hours(last)
    names = {"memories_h": "記憶備份", "snapshot_h": "資料庫快照", "mirror_h": "複製到備份硬碟"}
    late = [f"{names[k]}{'還沒做過' if v is None else f'{v:.0f} 小時沒做'}" for k, v in out.items() if v is None or v > STALE_H]
    if late:
        out["alert"] = "、".join(late) + "，要看一下"
    return out


def mirror_settings(db):
    return {"on": line_care.mark(db, "mirror_on") == "1", "path": line_care.mark(db, "mirror_path") or MIRROR,
            "last": line_care.mark(db, "mirror_last")}


def mirror_copy(config, paths):
    """照設定複製到鏡像資料夾（在背景執行緒跑，不碰資料庫）；回傳複製了幾個檔。"""
    if not config["on"] or not config["path"]:
        return 0
    copied = mirror(paths, config["path"])
    return copied


async def mirror_all(db, paths, now=None):
    config = mirror_settings(db)
    copied = await asyncio.to_thread(mirror_copy, config, paths)
    if copied:
        line_care.mark(db, "mirror_last", f"{(now or datetime.now()):%m/%d %H:%M}（{copied} 個檔）")
    return copied


SIDECARS = ("-wal", "-shm", "-journal")


def _readonly(path, timeout=10):
    """唯讀開正式資料庫：拍快照、還原都不會寫到來源。"""
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=timeout)


def _drop_sidecars(path):
    for suffix in SIDECARS:
        Path(str(path) + suffix).unlink(missing_ok=True)


def _rotate(folder, stem, keep):
    """同一種快照保留 keep 份；刪舊快照時連它的 -wal／-shm 一起刪，主檔已經不在的殘留 -wal／-shm 也清掉
    （以前 WAL 模式的快照被打開過會留下這些，輪替只刪主檔）。"""
    for old in sorted(folder.glob(f"{stem}-*.sqlite3"))[:-keep]:
        old.unlink()
        _drop_sidecars(old)
    for suffix in SIDECARS:
        for side in folder.glob(f"{stem}-*.sqlite3{suffix}"):
            if not Path(str(side)[: -len(suffix)]).exists():
                side.unlink(missing_ok=True)


def _snapshot_one(source, folder, stem, now, keep=DB_DAYS):
    """一個資料庫拍一份一致快照：唯讀開來源 → backup API 寫暫存檔 → 改成單檔（journal_mode=DELETE，
    之後打開不會再長出 -wal／-shm）→ PRAGMA quick_check → 換名。中途失敗不留半份。"""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{stem}-{now:%Y%m%d}.sqlite3"
    partial = target.with_name(target.name + ".tmp")
    _drop_sidecars(partial)
    partial.unlink(missing_ok=True)
    src = _readonly(source)
    dst = sqlite3.connect(str(partial))
    try:
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE").fetchone()
        check = dst.execute("PRAGMA quick_check").fetchone()
        if not check or check[0] != "ok":
            raise sqlite3.DatabaseError("snapshot quick_check failed")
    except Exception:
        dst.close()
        src.close()
        partial.unlink(missing_ok=True)
        _drop_sidecars(partial)
        raise
    dst.close()
    src.close()
    os.replace(partial, target)
    _rotate(folder, stem, keep)
    return target


def snapshot_databases(folder=None, now=None):
    """用 SQLite 的線上備份 API 把主資料庫、對話封存、本機記憶庫（有才拍）各拍一份快照，寫完跑 PRAGMA quick_check
    才取代。保留 DB_DAYS 天。回傳快照路徑清單。"""
    folder = Path(folder or FOLDER)
    now = now or datetime.now()
    return [_snapshot_one(source, folder, source.stem, now) for source in _expected_databases()]


def table_counts(path):
    """每張表的列數（只數數量、不讀內容）：還原後和快照對照用。"""
    conn = _readonly(path)
    try:
        names = [row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        out = {}
        for name in names:
            try:
                out[name] = conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
            except sqlite3.OperationalError:  # FTS 之類要擴充模組才讀得到的虛擬表
                out[name] = None
        return out
    finally:
        conn.close()


def restore_snapshot(snapshot, target):
    """把一份資料庫快照還原成 target（資料庫整個不見或壞掉時用）。
    - target（或它的 -wal／-shm）已經存在就拒絕：不覆蓋線上的庫。快照是那一天的樣子，覆蓋會讓之後刪掉的東西
      復活、之後新增的東西消失，所以要先停服務、把現有的檔自己移開，再還原。
    - 快照先跑 quick_check；寫到暫存檔、quick_check 過了才換名。回傳 table_counts(target)。
    - 手機 App 的收件匣編號（app_meta 的 box）一起清掉，開起來會換新的：快照之後的訊息編號會重用，
      手機看到新編號才會從頭核對，不會把新訊息當成收過的。"""
    snapshot, target = Path(snapshot), Path(target)
    if target.exists() or any(Path(str(target) + s).exists() for s in SIDECARS):
        raise FileExistsError(str(target))
    src = _readonly(snapshot)
    try:
        check = src.execute("PRAGMA quick_check").fetchone()
        if not check or check[0] != "ok":
            raise sqlite3.DatabaseError("snapshot quick_check failed")
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".restore.tmp")
        partial.unlink(missing_ok=True)
        dst = sqlite3.connect(str(partial))
        try:
            src.backup(dst)
            check = dst.execute("PRAGMA quick_check").fetchone()
            if not check or check[0] != "ok":
                raise sqlite3.DatabaseError("restored copy quick_check failed")
            if dst.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='app_meta'").fetchone():
                with dst:
                    dst.execute("DELETE FROM app_meta WHERE name='box'")
        except Exception:
            dst.close()
            partial.unlink(missing_ok=True)
            _drop_sidecars(partial)
            raise
        dst.close()
    finally:
        src.close()
    os.replace(partial, target)
    return table_counts(target)


def verify(path, expected):
    """備份寫完立刻讀回來，確認解得開、筆數與內容雜湊一樣（每天做一次還原測試）。"""
    try:
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, dict):
            memories = data.get("memories")
            if not isinstance(memories, list) or len(memories) != expected:
                return False
            if "count" in data and data["count"] != expected:
                return False
            if "sha256" in data and data["sha256"] != _content_hash(memories):
                return False
            return True
        return isinstance(data, list) and len(data) == expected
    except (OSError, ValueError, EOFError, TypeError):
        return False


def mirror(paths, destination):
    if not destination:
        return 0
    target = Path(destination)
    target.mkdir(parents=True, exist_ok=True)
    for path in paths:
        final = target / Path(path).name
        partial = final.with_name(final.name + ".tmp")  # 複製到一半（拔硬碟）不會蓋掉昨天那份好的
        shutil.copy2(path, partial)
        if partial.stat().st_size != Path(path).stat().st_size:
            partial.unlink(missing_ok=True)
            raise OSError(f"mirror size mismatch: {partial.name}")
        os.replace(partial, final)
    # 每一種檔（memories、bridge、line_archive…）各自保留天數。以前全部 *.sqlite3 混在一起
    # 照檔名排序刪最舊的，名字排前面的那種（主資料庫 bridge-*）會先被刪光。
    groups = {}
    for path in target.iterdir():
        match = BACKUP_NAME.fullmatch(path.name)
        if match and path.is_file():
            groups.setdefault((match["kind"], match["ext"]), []).append(path)
    for (kind, ext), files in groups.items():
        keep = BACKUP_DAYS if ext == "json.gz" else DB_DAYS
        for old in sorted(files)[:-keep]:
            old.unlink()
    return len(paths)


BACKUP_NAME = re.compile(r"(?P<kind>.+)-(?P<day>\d{8})\.(?P<ext>json\.gz|sqlite3)")


def is_network_path(target):
    """\\\\server\\share、//server/share 這類網路路徑（UNC）：鏡像不放網路磁碟。"""
    text = str(target or "").strip()
    return text.startswith(("\\\\", "//")) or bool(Path(text).drive.startswith(("\\\\", "//")))


# 每天三項各自記完成：記憶 JSON、資料庫快照、鏡像。
# 失敗的項目當天最多做 TRIES 次，第 n 次失敗後隔 BACKOFF[n-1] 秒再試；排程和設定頁「現在備份一次」共用 LOCK。
ITEMS = ("memories", "snapshot", "mirror")
ITEM_NAMES = {"memories": "記憶備份", "snapshot": "資料庫快照", "mirror": "複製到備份硬碟"}
TRIES = 3
BACKOFF = (600, 1800)
LOCK = asyncio.Lock()


def item_state(db, item, today):
    """回傳 (今天是否完成, 今天失敗次數, 下次可試的時間戳)；別天的紀錄當作今天還沒做。"""
    parts = line_care.mark(db, f"backup_{item}").split("|")
    if parts[0] != today:
        return False, 0, 0.0
    if len(parts) > 1 and parts[1] == "ok":
        return True, 0, 0.0
    try:
        return False, int(parts[2]), float(parts[3])
    except (IndexError, ValueError):
        return False, 0, 0.0


def item_due(db, item, today, at):
    done, tries, after = item_state(db, item, today)
    return not done and tries < TRIES and at >= after


def item_result(db, item, today, at, ok):
    """記這次結果；回傳 True＝這次是當天最後一次也失敗了（要通知主人）。"""
    if ok:
        line_care.mark(db, f"backup_{item}", f"{today}|ok")
        return False
    tries = item_state(db, item, today)[1] + 1
    wait = BACKOFF[min(tries, len(BACKOFF)) - 1]
    line_care.mark(db, f"backup_{item}", f"{today}|fail|{tries}|{at + wait}")
    return tries >= TRIES


def settled(db, item, today):
    done, tries, _ = item_state(db, item, today)
    return done or tries >= TRIES


def today_files(folder, day):
    """今天已經寫好的記憶備份和資料庫快照（鏡像要複製的就是這些）。"""
    folder = Path(folder or FOLDER)
    return [p for p in (*folder.glob(f"memories-{day:%Y%m%d}.json.gz"), *folder.glob(f"*-{day:%Y%m%d}.sqlite3"))
            if p.is_file()]


async def run_memories(db, webui, day):
    memories = await webui.memories()
    if not isinstance(memories, list):
        return False, None
    path, before = write(memories, now=day, context=getattr(webui, "context", None))
    if not verify(path, len(memories)):
        return False, None
    return True, (before, len(memories))


async def run_item(db, webui, item, day):
    """跑一項；回傳 (成功與否, 記憶數量變化或 None)。例外（含 httpx）一律當失敗，不往外丟。"""
    try:
        if item == "memories":
            return await run_memories(db, webui, day)
        if item == "snapshot":
            shots = await asyncio.to_thread(snapshot_databases, None, day)
            if _expected_databases() and not shots:
                return False, None
            return True, None
        files = today_files(None, day)
        cfg = mirror_settings(db)
        copied = await mirror_all(db, files, day)
        if cfg["on"] and cfg["path"] and files and copied <= 0:
            return False, None
        return True, None
    except (OSError, sqlite3.Error, ValueError, EOFError, httpx.HTTPError) as exc:
        LOG.warning("backup item %s failed (%s)", item, type(exc).__name__)
        return False, None


async def daily(scheduler, owner, now):
    """排程呼叫：過了 BACKUP_HOUR 後，今天還沒完成的項目各自做；失敗的當天退避補做，最多 TRIES 次。
    鏡像等記憶和快照都有結果（成功或用完次數）才做。回傳今天的記憶備份路徑；這輪沒做事回 None。"""
    db, today, at = scheduler.db, f"{now:%Y-%m-%d}", now.timestamp()
    if now.hour < BACKUP_HOUR:
        return None
    def ready(item):  # 鏡像要等記憶和快照都有結果（成功或今天的次數用完）
        return item_due(db, item, today, at) and (
            item != "mirror" or (settled(db, "memories", today) and settled(db, "snapshot", today)))

    if not any(ready(item) for item in ITEMS) or LOCK.locked():
        return None
    day, gave_up, change = now.replace(tzinfo=None), [], None
    async with LOCK:
        for item in ITEMS:  # 依序看：前兩項這輪做完，鏡像同一輪就能接著做
            if not ready(item):
                continue
            ok, info = await run_item(db, scheduler.webui, item, day)
            change = info or change
            if item_result(db, item, today, at, ok):
                gave_up.append(ITEM_NAMES[item])
    notify = getattr(scheduler, "notify", None) or scheduler.deliver  # 系統通知（Discord 那一路送 #設定）
    if owner and gave_up:
        await notify("line", owner, "💾 備份有狀況：今天" + "、".join(gave_up) +
                     f"試了 {TRIES} 次都沒成功，明天會再試。")
    if owner and change and dropped(*change):
        await notify("line", owner, (
            f"🧠 記憶數量從 {change[0]} 條變成 {change[1]} 條，少了不少。"
            "如果不是你自己整理刪的，跟我說，我可以從前一天的備份把少掉的加回來。"))
    path = FOLDER / f"memories-{day:%Y%m%d}.json.gz"
    return path if item_state(db, "memories", today)[0] and path.is_file() else None


async def backup_now(db, webui):
    """設定頁的「現在備份一次」：記憶備份、資料庫快照、複製到鏡像。回傳給人看的一句話。"""
    async with LOCK:
        return await _backup_now(db, webui)


async def _backup_now(db, webui):
    try:
        memories = await webui.memories()
    except httpx.HTTPError as exc:
        LOG.warning("backup_now read failed (%s)", type(exc).__name__)
        return "讀不到記憶，稍後再試。"
    if not isinstance(memories, list):
        return "讀不到記憶，稍後再試。"
    try:
        path, _ = write(memories, context=getattr(webui, "context", None))
    except ValueError:
        return "備份寫好了但讀回來對不上，先不要刪舊備份。"
    if not verify(path, len(memories)):
        return "備份寫好了但讀回來對不上，先不要刪舊備份。"
    try:
        snapshots = await asyncio.to_thread(snapshot_databases)
        more = 0
    except (OSError, sqlite3.Error) as exc:
        LOG.warning("backup_now snapshot failed (%s)", type(exc).__name__)
        return f"記憶備份好了（{len(memories)} 條），但資料庫快照失敗（{type(exc).__name__}），稍後再試。"
    try:
        copied = await mirror_all(db, [path, *snapshots])
    except OSError as exc:
        return f"本機備份好了（{len(memories)} 條記憶），但複製到鏡像失敗（{type(exc).__name__}），檢查硬碟有沒有接上。"
    shots = len(snapshots) + more
    return f"備份好了：{len(memories)} 條記憶、{shots} 個資料庫快照" + (
        f"，鏡像也複製了 {copied} 個檔。" if copied else "（鏡像關著）。")


def mirror_act(db, op, value):
    if op == "on":
        line_care.mark(db, "mirror_on", "1" if value else "0")
        return "鏡像備份" + ("關了。" if not value else "開了。" if mirror_settings(db)["path"] else "開了。還要填放在哪個資料夾，填好才會開始複製。")
    if op == "path":
        target = str(value or "").strip()
        if not target:
            line_care.mark(db, "mirror_path", "")
            return "鏡像的資料夾清掉了，不會再複製。"
        if is_network_path(target):
            return r"鏡像要放在這台電腦的另一顆硬碟，不能用網路路徑（\\電腦\資料夾）。"
        if not target or not Path(target).is_absolute():
            return "要填完整路徑，例如 E:\\backup。"
        same = (ROOT.drive.upper(),)
        if Path(target).resolve().drive.upper() in same:
            return f"鏡像要放在另一顆硬碟（{'、'.join(same)} 跟專案是同一顆），換成別的硬碟或外接硬碟。"
        line_care.mark(db, "mirror_path", target)
        return f"鏡像位置改成 {target}，下次備份生效。"
    return "這個設定我不認得。"


async def restore(webui, path, *, dry_run=False, context=None):
    """把備份裡有、現在沒有相同內容／ID 的記憶加回去（冪等：還原兩次結果一樣；備份裡重複的只加一次）。
    webui.memories() 失敗回 None 時拒絕誤當成空庫；若提供 context，一併還原出處／重要度／事件日期。
    回傳 [{"id": 備份裡的 id, "action": ...}]，不含記憶原文。action：
    - "would-add"：dry run。
    - "add"：確定寫進記憶庫了。
    - "failed"：記憶庫明確拒絕或回應不對，沒寫成。
    - "queued"：連線失敗，outbox 留 pending，等 bridge 下次對帳重送；之後的不再嘗試。
    - "skipped"：連線已斷，這條沒嘗試（恢復後重跑即可，冪等）。"""
    current = await webui.memories()
    if not isinstance(current, list):
        raise RuntimeError("無法讀取現有記憶，停止還原")
    have = {line_context.key_text(m.get("content") or "") for m in current}
    have_ids = {str(m["id"]) for m in current if m.get("id")}
    ctx = context or getattr(webui, "context", None)
    done = []
    offline = False
    for memory in read(path):
        key = line_context.key_text(memory.get("content") or "")
        mid = str(memory.get("id") or "")
        if not key or key in have or (mid and mid in have_ids):
            continue
        have.add(key)
        if mid:
            have_ids.add(mid)
        if offline:
            done.append({"id": str(memory.get("id") or "?"), "action": "skipped"})
            continue
        action = "would-add" if dry_run else "add"
        if not dry_run:
            mtype = memory.get("type") or "user"
            mpath = memory.get("path") or "line/preferences"
            src = dict(memory["source"]) if isinstance(memory.get("source"), dict) else {}
            if not src.get("said_at") and isinstance(memory.get("created_at"), (int, float)):
                src["said_at"] = int(memory["created_at"])  # 沒有出處時用原本的建立時間，不變成「今天說的」
            queued_ok = ctx is not None and hasattr(ctx, "db") and hasattr(webui, "call")
            try:
                if queued_ok:
                    # 跟其他寫入一樣走 outbox 佇列（label=restore），斷線停 pending、下次對帳，出處一起記
                    saved = await line_memory._write(webui, ctx.db, "add", {"content": memory["content"], "type": mtype,
                                                                           "path": mpath}, None, label="restore",
                                                     importance=memory.get("importance"), source=src or None,
                                                     context=ctx, raise_errors=True)
                else:
                    saved = await webui.add_memory(memory["content"], type=mtype, path=mpath)
            except httpx.HTTPStatusError as exc:  # 明確拒絕（4xx）＝這條沒寫成；5xx 在 outbox 留 pending
                status = exc.response.status_code if exc.response is not None else 0
                saved, action = None, ("queued" if queued_ok and status >= 500 else "failed")
                if action == "queued":
                    offline = True
            except httpx.HTTPError:  # 連線失敗：outbox 留 pending，後面的不再一條條逾時
                saved, action, offline = None, ("queued" if queued_ok else "failed"), True
            new_id = saved.get("id") if isinstance(saved, dict) else None
            if action == "add" and queued_ok and saved is None:  # _write 判定回應不對（outbox 已標 failed）
                action = "failed"
            if ctx is not None and new_id:
                if not hasattr(webui, "call"):  # 舊介面（只有 add_memory）：照舊直接記事件
                    ctx.log_memory_event("add", new_id, None, memory["content"], mtype, mpath,
                                         "restore", importance=memory.get("importance"), evidence=src or None)
                if mid:
                    _map_id(ctx.db, mid, new_id)
                meta = memory.get("meta")
                if isinstance(meta, dict):
                    line_facts.set_meta(ctx.db, new_id, meta.get("fact_kind"), meta.get("event_date"))
        done.append({"id": str(memory.get("id") or "?"), "action": action})
    return done


def _map_id(db, old_id, new_id):
    """還原後新 id 跟備份裡舊 id 的對照：之後查舊出處、舊審查紀錄用。"""
    try:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS memory_id_map (new_id TEXT PRIMARY KEY, old_id TEXT NOT NULL, "
                       "ts INTEGER NOT NULL, label TEXT)")
            db.execute("INSERT OR REPLACE INTO memory_id_map (new_id, old_id, ts, label) VALUES (?, ?, ?, 'restore')",
                       (str(new_id), str(old_id), int(time.time())))
    except sqlite3.Error:
        LOG.warning("memory id map write failed")


def archive_path():
    """跟 app.py 一樣：封存 DB 放在 DB_PATH 旁邊的 line_archive.sqlite3（LINE_ARCHIVE 可另外指定）。"""
    explicit = os.environ.get("LINE_ARCHIVE", "").strip()
    if explicit:
        return Path(explicit)
    return Path(os.path.abspath(os.environ.get("DB_PATH") or "bridge.sqlite3")).with_name("line_archive.sqlite3")


def _restore_db_cli(snapshot, target):
    """結束碼：0＝還原好了；1＝快照壞了或讀不到；2＝目標已存在或沒給 --to。只印表數和列數，不印內容。"""
    if not target:
        print("要用 --to 指定還原到哪裡（必須還不存在的路徑）。")
        return 2
    try:
        counts = restore_snapshot(snapshot, target)
    except FileExistsError:
        print("目標已經存在，不覆蓋。先停服務、把現有的資料庫（連同 -wal／-shm）移到別處，再重跑。")
        return 2
    except (OSError, sqlite3.Error) as exc:
        print(f"還原失敗（{type(exc).__name__}）：快照可能壞了，換前一天的快照再試。")
        return 1
    rows = sum(v for v in counts.values() if isinstance(v, int))
    print(f"還原好了：{len(counts)} 張表、{rows} 列。這是快照那一天的樣子，之後新增的不在裡面、之後刪掉的會回來。")
    return 0


_RESTORE_LABELS = (("add", "已加回"), ("queued", "排隊中"), ("failed", "失敗"), ("skipped", "未處理"))


def main(argv=None):
    """手動還原。結束碼：0＝全部確定寫回（或 dry run）；1＝有失敗／排隊中／未處理；2＝封存資料庫被占用。
    還原前建議先停 bridge（封存 DB 同時被兩邊寫，可能遇到 database is locked；還原可重跑，已加回的不會重複）。"""
    parser = argparse.ArgumentParser(description=f"{HER}記憶備份還原（只加回缺少的，不刪不改；建議先停 bridge 再跑）")
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--restore", help="備份檔路徑（memories-YYYYMMDD.json.gz）")
    what.add_argument("--restore-db", metavar="SNAPSHOT",
                      help="資料庫快照（例如 xl_memory-YYYYMMDD.sqlite3）；搭配 --to，目標已存在就拒絕")
    parser.add_argument("--to", help="--restore-db 要還原到的路徑（必須還不存在：先停服務、把現有的檔移開）")
    parser.add_argument("--dry-run", action="store_true", help="只列出會加回哪些，不寫入")
    args = parser.parse_args(argv)
    if args.restore_db:
        return _restore_db_cli(args.restore_db, args.to)

    async def run():
        import xl_base  # noqa: PLC0415 - 只有手動還原才需要

        archive = archive_path()
        ctx = webui = None
        try:
            if archive.is_file():  # CLI 還原也打開封存 DB，出處、重要度、事件日期才會一起回來
                ctx = line_context.LineContext(str(archive))
            else:
                print("找不到封存資料庫（line_archive.sqlite3），這次只加回記憶本身，不記出處")
            async with httpx.AsyncClient() as http:
                # 還原進本機記憶庫（XL_MEM_DB，沒設就是 DB_PATH 旁邊那個），不需要任何金鑰
                webui = xl_base.Host(http, context=ctx)
                print(f"記憶庫：{xl_memory_db()}")
                added = await restore(webui, args.restore, dry_run=args.dry_run)  # restore 從 webui.context 拿 ctx
        except sqlite3.OperationalError:  # bridge 同時在寫封存 DB
            print("封存資料庫被占用（可能 bridge 正在寫入），這次還原沒有完成。"
                  "請先停 bridge 再重跑；還原可以重跑，已加回的不會重複。")
            return 2
        finally:
            if webui is not None:
                await webui.close()
            if ctx is not None:
                ctx.db.close()
        if args.dry_run:
            print(f"會加回 {len(added)} 條")
        else:  # 分開計數，不把沒寫成的算成「已加回」
            counts = {key: sum(1 for row in added if row["action"] == key) for key, _ in _RESTORE_LABELS}
            print("、".join(f"{label} {counts[key]} 條" for key, label in _RESTORE_LABELS))
            if counts["queued"]:
                print("排隊中：記憶庫暫時寫不進去，已記在 outbox，bridge 下次寫入時會對帳重送；"
                      "但舊 id 對照和事件日期不會跟著回來，建議恢復後立刻重跑還原。")
            if counts["failed"]:
                print("失敗：記憶庫拒絕了這幾條，沒有寫進去，請看 bridge 紀錄後重跑。")
            if counts["skipped"]:
                print("未處理：中斷後沒有再嘗試，恢復後重跑即可。")
        for row in added:  # 只印 ID 和動作，不印記憶原文
            print("-", row["id"], row["action"])
        return 0 if all(row["action"] in ("add", "would-add") for row in added) else 1

    return asyncio.run(run())


if __name__ == "__main__":
    raise SystemExit(main())
