"""夥伴在 LINE 回覆裡附圖表。

模型需要用圖說明時，在回覆裡放一段：

    ```chart
    {"type": "line", "title": "台積電近五日收盤", "x": ["11/10", "11/11"],
     "series": [{"name": "收盤", "values": [1400, 1420]}], "unit": "元"}
    ```

橋接把這段拿掉、用 matplotlib 在本機畫成 PNG（不呼叫任何 AI 模型），存在 runtime/charts，
存在本機、由 transport 當檔案上傳。type 只收 line／bar／pie；格式不對就略過那張圖。
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import secrets
import subprocess
import sys
import importlib.util
import time
from pathlib import Path

from her_name import HER


LOG = logging.getLogger("line_chart")
ROOT = Path(__file__).resolve().parents[2]
FOLDER = Path(os.environ.get("LINE_CHART_DIR", str(ROOT / "runtime" / "charts")))
KEEP = 7 * 86400
MAX_CHARTS = 2
THUMB_SIDE = 720  # App 小圖的長邊
MAX_IMAGES = 4  # 一次回覆最多 5 則訊息，文字至少佔 1 則
# 工作模式畫好的圖放這裡。大腦只能寫她的工作資料夾（workspace-write），所以預設放在 buddy-workspace 裡
OUTBOX = Path(os.environ.get("LINE_CHART_OUTBOX", str(ROOT / "runtime" / "buddy-workspace" / "charts" / "outbox")))
IMAGE_RE = re.compile(r"\[\[\s*圖片\s*[:：]\s*([^\]\n]+?)\s*\]\]")
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
IMAGE_MAX_BYTES = 20 * 1024 * 1024
PREVIEW_MAX_BYTES = 1024 * 1024
MAX_POINTS = 60
MAX_SERIES = 5
TOKEN_RE = re.compile(r"[0-9a-f]{24}")
BLOCK_RE = re.compile(r"\n?```\s*chart\s*\n(.*?)\n?```[ \t]*\n?", re.S | re.I)
COLORS = ("#00876C", "#E07A2E", "#3D6FD1", "#C2416B", "#7A5CC2")
NOTE = (
    "【圖表】只有在圖比文字更好懂時（走勢、比較、占比），才在回答裡加一段 ```chart 區塊，內容是一行 JSON："
    '{"type":"line|bar|pie","title":"標題","x":["標籤",…],"series":[{"name":"名稱","values":[數字,…]}],"unit":"單位"}。'
    "數字必須來自查到的資料或對話裡的數字，不能編；一則最多 2 張；聊天、撒嬌、做事回報不要畫。"
    f"區塊會變成圖片；正文照常用{HER}的口吻講重點（可以吐槽、可以關心），不要變成分析報告，也不要提到「區塊」或 JSON。"
)


def _number(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("not a number")
    return float(value)


class AsText(ValueError):
    """這張圖畫了會誤導（例如圓餅圖合計是 0），改成一行文字說明放回正文。"""


def parse(raw):
    """把 JSON 文字驗證成乾淨的圖表規格；不合格丟 ValueError。"""
    spec = json.loads(raw)
    if not isinstance(spec, dict):
        raise ValueError("chart is not an object")
    kind = str(spec.get("type") or "").lower()
    if kind not in ("line", "bar", "pie"):
        raise ValueError("unknown chart type")
    labels = [str(x)[:24] for x in spec.get("x") or []][:MAX_POINTS]
    series = []
    for item in (spec.get("series") or [])[:MAX_SERIES]:
        if not isinstance(item, dict):
            continue
        values = [_number(v) for v in (item.get("values") or [])][:len(labels)]
        if len(values) == len(labels) and any(v is not None for v in values):
            series.append({"name": str(item.get("name") or "")[:24], "values": values})
    if not labels or not series:
        raise ValueError("chart has no data")
    if kind == "pie":
        series = series[:1]
        if any(v is None or v < 0 for v in series[0]["values"]):
            raise ValueError("pie needs positive values")
        if not sum(series[0]["values"]):
            unit = str(spec.get("unit") or "")[:12]
            items = "、".join(f"{x} {v:g}{unit}" for x, v in zip(labels, series[0]["values"]))
            title = str(spec.get("title") or "")[:40]
            raise AsText(f"（{title + '：' if title else ''}{items}。全部加起來是 0，所以沒有畫圓餅圖。）")
    return {"type": kind, "title": str(spec.get("title") or "")[:40], "x": labels, "series": series,
            "unit": str(spec.get("unit") or "")[:12]}


def extract(text):
    """拿掉回覆裡所有 ```chart 區塊，回傳 (正文, [合格的規格…])。"""
    specs = []

    def take(match):
        try:
            if len(specs) < MAX_CHARTS:
                specs.append(parse(match.group(1)))
        except AsText as exc:
            LOG.info("chart shown as text (pie total is zero)")
            return f"\n{exc}\n"
        except (ValueError, TypeError) as exc:
            LOG.warning("chart skipped (%s)", exc)
        return "\n"

    body = BLOCK_RE.sub(take, text or "")
    return re.sub(r"\n{3,}", "\n\n", body).strip(), specs


def _font():
    from matplotlib import font_manager

    for name in ("Microsoft JhengHei", "Noto Sans TC", "Noto Sans CJK TC", "PingFang TC"):
        try:
            font_manager.findfont(name, fallback_to_default=False)
            return name
        except ValueError:
            continue
    return None


def _render_here(spec, folder=None):
    """畫成 PNG，回傳檔名代號（token）。"""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    folder = Path(folder or FOLDER)
    folder.mkdir(parents=True, exist_ok=True)
    font = _font()
    style = {"font.family": [font, "sans-serif"] if font else ["sans-serif"], "axes.unicode_minus": False,
             "font.size": 13}
    with plt.rc_context(style):
        fig, ax = plt.subplots(figsize=(8, 6), dpi=130)
        fig.patch.set_facecolor("#FFFFFF")
        x = spec["x"]
        if spec["type"] == "pie":
            values = spec["series"][0]["values"]
            ax.pie(values, labels=x, colors=[COLORS[i % len(COLORS)] for i in range(len(x))],
                   autopct="%1.0f%%", startangle=90, counterclock=False,
                   wedgeprops={"edgecolor": "white", "linewidth": 2}, textprops={"fontsize": 14},
                   pctdistance=0.68)
            for text in ax.texts[1::2]:  # 百分比字放在色塊上：用白字
                text.set_color("white")
            ax.axis("equal")
        else:
            count = len(spec["series"])
            width = 0.8 / count
            for index, item in enumerate(spec["series"]):
                color = COLORS[index % len(COLORS)]
                if spec["type"] == "line":
                    ax.plot(range(len(x)), [math.nan if v is None else v for v in item["values"]],
                            marker="o", linewidth=2.4, color=color, label=item["name"] or None)
                else:
                    offsets = [i - 0.4 + width * (index + 0.5) for i in range(len(x))]
                    ax.bar(offsets, [0 if v is None else v for v in item["values"]], width=width * 0.92,
                           color=color, label=item["name"] or None)
            step = max(1, math.ceil(len(x) / 10))
            ax.set_xticks(range(0, len(x), step))
            ax.set_xticklabels(x[::step], rotation=30 if len(x) > 6 else 0, ha="right" if len(x) > 6 else "center")
            ax.grid(axis="y", color="#E3E8E6", linewidth=1)
            ax.set_axisbelow(True)
            for side in ("top", "right"):
                ax.spines[side].set_visible(False)
            if spec["unit"]:
                ax.set_ylabel(spec["unit"], rotation=0, labelpad=16)
            if count > 1 or spec["series"][0]["name"]:
                ax.legend(frameon=False)
        if spec["title"]:
            ax.set_title(spec["title"], fontsize=17, fontweight="bold", pad=14)
        fig.tight_layout()
        token = secrets.token_hex(12)
        fig.savefig(folder / f"{token}.png", format="png")
        plt.close(fig)
    return token


def file_for(token, folder=None):
    if not TOKEN_RE.fullmatch(token or ""):
        return None
    path = Path(folder or FOLDER) / f"{token}.png"
    try:  # 過了保存期限（purge 還沒輪到清）就當作沒有，網址不能永久有效
        fresh = time.time() - path.stat().st_mtime <= KEEP
    except OSError:
        return None
    return str(path) if fresh and path.is_file() else None


def purge(folder=None):
    folder = Path(folder or FOLDER)
    now = time.time()
    for path in (p for p in folder.iterdir() if p.is_file()) if folder.is_dir() else ():
        try:
            if now - path.stat().st_mtime > KEEP:
                path.unlink()
        except OSError:
            pass


def _adopt_here(name, folder=None, outbox=None):
    """工作模式（DSH）自己畫好放在 OUTBOX 的圖 → 轉成可公開的 token。
    只收 OUTBOX 裡、直接放在資料夾下的圖片檔；縮到 LINE 預覽圖上限（1MB）以內。"""
    from PIL import Image

    outbox = Path(outbox or OUTBOX).resolve()
    name = (name or "").strip()
    if not name or name != os.path.basename(name) or Path(name).suffix.lower() not in IMAGE_EXTS:
        return None
    path = (outbox / name).resolve()
    if path.parent != outbox or not path.is_file() or path.stat().st_size > IMAGE_MAX_BYTES:
        return None
    folder = Path(folder or FOLDER)
    folder.mkdir(parents=True, exist_ok=True)
    token = secrets.token_hex(12)
    target = folder / f"{token}.png"
    with Image.open(path) as image:
        image = image.convert("RGBA" if "A" in image.getbands() else "RGB")
        for side in (2000, 1500, 1100, 800):
            image.thumbnail((side, side))
            image.save(target, format="PNG", optimize=True)
            if target.stat().st_size <= PREVIEW_MAX_BYTES:
                return token
        image.convert("P", palette=Image.ADAPTIVE).save(target, format="PNG", optimize=True)
    if target.stat().st_size <= PREVIEW_MAX_BYTES:
        return token
    target.unlink(missing_ok=True)
    return None


def _thumb_here(source, target):
    """小圖：長邊 720、照片轉正、WebP（透明的留著）。"""
    from PIL import Image, ImageOps

    with Image.open(source) as image:
        image = ImageOps.exif_transpose(image)
        image = image.convert("RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB")
        image.thumbnail((THUMB_SIDE, THUMB_SIDE))
        image.save(target, format="WEBP", quality=80)
    return str(target)


def _base_python():
    """橋接的 venv 沒裝 matplotlib／Pillow；它底下的系統 Python 有，就交給它畫。"""
    base = getattr(sys, "_base_executable", "") or ""
    return base if base and os.path.normcase(base) != os.path.normcase(sys.executable) else ""


def _in_base(*args, python=""):
    """另開一個行程畫，畫完記憶體整塊還回去。python：用哪一個；沒給就用底下的系統 Python。"""
    base = python or _base_python()
    if not base:
        raise RuntimeError("no plotting interpreter")
    done = subprocess.run([base, "-X", "utf8", str(Path(__file__).resolve()), *args], capture_output=True, text=True,
                          encoding="utf-8", timeout=60, check=False,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if done.returncode != 0:
        raise RuntimeError("plot worker failed: " + (done.stderr or "")[-300:])
    return done.stdout.strip() or None


def _has(module):
    return importlib.util.find_spec(module) is not None


def render(spec, folder=None):
    """一律另開行程：在這裡載入 matplotlib 的話，約 50 MB 會占到重開為止。這個環境有裝就用自己這個 Python。"""
    return _in_base("--render", json.dumps(spec, ensure_ascii=False), str(Path(folder or FOLDER)),
                    python=sys.executable if _has("matplotlib") else "")


def thumb(source, target):
    """手機 App 的小圖。做不出來就丟例外，用的人拿原圖。"""
    return _thumb_here(source, target) if _has("PIL") else _in_base("--thumb", str(source), str(target))


def adopt(name, folder=None, outbox=None):
    if _has("PIL"):
        return _adopt_here(name, folder, outbox)
    return _in_base("--adopt", name or "", str(Path(folder or FOLDER)), str(Path(outbox or OUTBOX)))


def take(text):
    """回覆 → (正文, [圖片代號…])。```chart 區塊在這裡畫；[[圖片:檔名]] 是工作模式自己畫好的圖。
    圖片回本機代號「/chart/<token>.png」，由 transport 上傳檔案。"""
    body, specs = extract(text)
    names = IMAGE_RE.findall(body)
    if names:
        body = IMAGE_RE.sub("", body).strip()
    urls = []
    if specs or names:
        purge()
        purge(OUTBOX)
        for spec in specs:
            try:
                urls.append(f"/chart/{render(spec)}.png")
            except Exception as exc:  # noqa: BLE001 - 畫不出來就只回文字
                LOG.warning("chart render failed (%s)", type(exc).__name__)
        for name in names[:MAX_IMAGES]:
            try:
                token = adopt(name)
            except Exception as exc:  # noqa: BLE001 - 壞圖就跳過
                LOG.warning("image adopt failed (%s)", type(exc).__name__)
                token = None
            if token:
                urls.append(f"/chart/{token}.png")
    return body, urls[:MAX_IMAGES]


if __name__ == "__main__":  # 畫圖工人：由 _in_base 呼叫
    if sys.argv[1:2] == ["--render"]:
        print(_render_here(json.loads(sys.argv[2]), sys.argv[3]))
    elif sys.argv[1:2] == ["--thumb"]:
        print(_thumb_here(sys.argv[2], sys.argv[3]))
    elif sys.argv[1:2] == ["--adopt"]:
        print(_adopt_here(sys.argv[2], sys.argv[3], sys.argv[4]) or "")
