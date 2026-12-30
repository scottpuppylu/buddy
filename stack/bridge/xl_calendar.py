"""台灣的放假日、補班日（大家共用的時間），讀本機 CSV 變成一句事實。

- 資料：政府資料開放平臺「中華民國政府行政機關辦公日曆表」（https://data.gov.tw/dataset/14718，
  政府資料開放授權條款第 1 版），一年一個 CSV，放在 runtime/calendar/ 底下（下載後才會有）。
  也讀英文欄位的版本（date,name,isHoliday,...）。
- 檔案不在、讀不懂、欄位不對：安靜回空字串，不報錯、不擋她。
- 只說「今天／明天放假或補班」這種事實，平常的週末和上班日不多一行；颱風停班停課由她自己查（人設裡有網址）。
"""
import csv
import datetime
import functools
import io
import re
from pathlib import Path

CAL_DIR = Path(__file__).resolve().parents[2] / "runtime" / "calendar"
_DATE = ("西元日期", "date", "Date")
_OFF = ("是否放假", "isHoliday", "isholiday")
_NAME = ("備註", "name", "Name", "description")
_YES = {"2", "是", "true", "yes", "y", "1"}


def _day(text):
    parts = re.split(r"[/\-.]", str(text or "").strip())
    try:
        if len(parts) == 3:
            return datetime.date(int(parts[0]), int(parts[1]), int(parts[2]))
        digits = re.sub(r"\D", "", parts[0])
        if len(digits) == 8:
            return datetime.date(int(digits[:4]), int(digits[4:6]), int(digits[6:]))
    except ValueError:
        pass
    return None


def _pick(row, keys):
    for key in keys:
        value = (row.get(key) or "").strip()
        if value:
            return value
    return ""


def _read(path):
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "cp950"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return ""


@functools.lru_cache(maxsize=4)
def load(signature):
    """signature＝((檔名, 修改時間, 大小), …)；檔案變了就重讀。回 {date: (放假, 名稱)}。"""
    days = {}
    for name, _mtime, _size in signature:
        try:
            rows = csv.DictReader(io.StringIO(_read(CAL_DIR / name)))
            for row in rows:
                day = _day(_pick(row, _DATE))
                if day is None:
                    continue
                off = _pick(row, _OFF).lower() in _YES
                days[day] = (off, _pick(row, _NAME))
        except (OSError, csv.Error, AttributeError):
            continue
    return days


def _days():
    try:
        files = sorted(CAL_DIR.glob("*.csv"))
        return load(tuple((p.name, p.stat().st_mtime, p.stat().st_size) for p in files))
    except OSError:
        return {}


def _kind(days, day):
    """('holiday', 名稱)｜('makeup', '')｜None（平常日子，不值得講）。"""
    if day not in days:
        return None
    off, name = days[day]
    weekend = day.weekday() >= 5
    if off and (name or not weekend):
        return ("holiday", name if "補" not in name else "")
    if not off and weekend:
        return ("makeup", "")
    return None


def note(now):
    """一句事實（例：「明天國慶日放假」），沒有就回空字串。"""
    try:
        days = _days()
        if not days:
            return ""
        today = datetime.date.fromtimestamp(float(now))
        tomorrow = today + datetime.timedelta(days=1)
        t, n = _kind(days, today), _kind(days, tomorrow)
        out = []
        if t and t[0] == "holiday":
            out.append(f"今天{t[1]}放假")
        elif t:
            out.append("今天要補班")
        if n and n[0] == "holiday" and not (t and t == n):
            out.append(f"明天{n[1]}放假")
        elif n and n[0] == "makeup":
            out.append("明天要補班")
        return "；".join(out)
    except Exception:  # noqa: BLE001 - 行事曆只是背景事實，任何錯都不影響醒來和聊天
        return ""


def suffix(now):
    """接在「現在幾點」後面用：有事回「；明天國慶日放假」，沒事回空字串。"""
    line = note(now)
    return f"；{line}" if line else ""
