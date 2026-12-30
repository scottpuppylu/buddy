"""做事用得到的說明，每個會話開頭固定帶一次：檔案怎麼傳給他、哪幾件事有現成的做法。

不看他說了什麼來決定帶不帶：說明一直都在，要不要用、什麼時候用由她決定。做法本身不放進對話，只列用途和檔案在哪，
要做的時候她自己打開（和 DSH 桌面版、Claude Code 的 skills 同一種做法：清單常駐、內文用到才讀）。
帶在會話最前面、核心的後面，之後都在快取裡；內容變了（設定改了、資料夾換了、加了一份）才再帶一次。
設定 ob_work_skills、ob_github_skill 關了，清單就不列那幾份。只用標準函式庫。
"""
from __future__ import annotations

import hashlib
import ntpath
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "dsh-skills"
CARRIED = "how"         # xl_host.Carried 的那一格
WORK = ("compare-drafts", "receipts-to-sheet", "notes-to-todos")
GITHUB = "github-readonly"
FILES_HEAD = "【回傳檔案】"
HEAD = "【工具】"
FILES = ("- 要傳檔案給他：存進這一則的回傳資料夾，我這一則回完，裡面的檔就會跟著傳給他。資料夾已經開好，位置是 `{root}\\<名字>`，"
         "名字每一則不同，寫在那一則的" + FILES_HEAD + "後面。檔案直接放進去，不開子資料夾。{limits}")
SKILLS = ("- 這幾件事有寫好的做法，放在 `{root}`，要做的時候先打開 `<名字>\\SKILL.md` 照著做"
          "（裡面的 {{PY}} 是 `{py}`，{{HERE}} 是那個名字的資料夾）：\n{rows}")
_DESC = re.compile(r"^description:\s*(.+)$", re.M)


def python_exe() -> str:
    """她在 pwsh 裡跑的那支：xl-host 自己是 pythonw 開的，那支沒有輸出也不等人，換成旁邊的 python.exe。"""
    path = Path(sys.executable)
    beside = path.with_name("python.exe")
    return str(beside) if path.name.lower() == "pythonw.exe" and beside.is_file() else str(path)


def _on(host, key) -> bool:
    try:
        return str(host.cfg(key)) == "on"
    except Exception:  # noqa: BLE001 - 讀不到設定就不帶
        return False


def names(host) -> list:
    """設定頁開著的那幾份。"""
    return [*(WORK if _on(host, "ob_work_skills") else ()), *((GITHUB,) if _on(host, "ob_github_skill") else ())]


def row(name) -> str:
    """一行：名字＋什麼時候用（SKILL.md 的 description）；讀不到回空字串（不列）。"""
    path = ROOT / name / "SKILL.md"
    try:
        found = _DESC.search(path.read_text(encoding="utf-8"))
    except OSError:
        return ""
    return f"  - {name}：{found.group(1).strip()}" if found else ""


def skills_note(host) -> str:
    rows = [text for text in map(row, names(host)) if text]
    return SKILLS.format(root=ROOT, py=python_exe(), rows="\n".join(rows)) if rows else ""


def folder_of(outbox) -> tuple:
    """薄轉接層那兩行（discord_media.OUTBOX_NOTE）→ (放資料夾的地方, 這一則的名字, 收哪些檔)；沒有就三個空字串。"""
    first, _, limits = str(outbox or "").partition("\n")
    if not first.startswith(FILES_HEAD):
        return "", "", ""
    root, name = ntpath.split(first[len(FILES_HEAD):].strip().replace("/", "\\"))
    return root, name, limits.strip()


DEEP = ("- 他要的東西值得花 10 到 20 分鐘深入查（另一組人去查、逐條核對，很花錢），先問他一次：在回覆最後另起一行寫"
        "〔待確認動作〕深查｜題目。他按了按鈕才會開始，回「好」不算；桌寵上按不了，請他到 Discord 或 App 按。一般的問題我自己查就好。")


DEEP_OFF = ("- 深度研究（另一組人花 10 到 20 分鐘查、逐條核對）他現在關著，在設定頁「做事和查資料」打開才能用。"
            "他多半不知道有這個：他要深入研究、逐條查證時，我照樣自己查，回他時提一句有這個、現在關著。一般的問題不用提。")


def deep_note(host) -> str:
    """深度研究怎麼開（設定頁和 /deep on 是同一個開關）；關著就說關著，她才不會自己查完、他卻不知道還有深查。
    核准按鈕那道關了就沒有按鈕可按，也不說。"""
    try:
        import line_authz  # noqa: PLC0415
        shown = line_authz.setting(host.db, host.db.execute("SELECT sender FROM owners").fetchone()[0], "authz_gate") == "on"
        on = host.db.execute("SELECT 1 FROM research_preferences r JOIN owners o ON o.channel=r.channel AND o.sender=r.sender "
                             "WHERE r.enabled=1").fetchone()
    except Exception:  # noqa: BLE001 - 表還沒建：當成沒開
        return ""
    return (DEEP if on else DEEP_OFF) if shown else ""


def lead(host, session, outbox="") -> tuple:
    """→ (放在會話最前面的說明, 帶了哪幾段的記號)；這個會話帶過、內容沒變的不再帶。"""
    root, _name, limits = folder_of(outbox)
    parts = []
    if root:
        parts.append(FILES.format(root=root, limits=limits))
    parts += [skills_note(host), deep_note(host)]
    before = host._carried.all(session, CARRIED)  # noqa: SLF001
    new = {hashlib.sha1(part.encode("utf-8")).hexdigest()[:12]: part for part in parts if part}
    new = {key: part for key, part in new.items() if key not in before}
    return (HEAD + "我做事用得到的\n" + "\n".join(new.values()) if new else ""), list(new)
