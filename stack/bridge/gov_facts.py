"""官方開放資料直查：主計總處統計發布、氣象署地震列表、證交所月營收、高鐵票價表。

為什麼要直查：用一般搜尋問失業率、CPI、地震、月營收，常答到好幾個月前的那一期，票價常查不到。撈到的是轉載文章，期別落後；官方發布頁的標題本身就是最新數字。
對標 FreshLLMs／FreshPrompt（arXiv 2310.03214）：證據附上「資料期別＋發布日」，同一指標只報最新期別；
Google／Gemini grounding 對有發布週期的數字優先採官方來源。

這裡只放「解析」：輸入原始 HTML／JSON，輸出證據包的一行一行文字，不連網（網路在 web_boost.WebBoost 做），
所以單元測試用 tests/fixtures 的真實樣本就能跑。所有來源都免帳號、免金鑰。
"""
from __future__ import annotations

import html
import json
import os
import re
from datetime import datetime

STAT_LIST_URL = "https://www.stat.gov.tw/News.aspx?n=3703&sms=10980"
STAT_BASE = "https://www.stat.gov.tw/"
QUAKE_URL = "https://www.cwa.gov.tw/V8/C/E/MOD/EQ_ROW.html"
QUAKE_BASE = "https://www.cwa.gov.tw"
REVENUE_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap05_L"

# 主計總處的主題：(問句觸發詞, 標題要有的詞, 說明)
STAT_TOPICS = (
    ("cpi", re.compile(r"物價|CPI|通膨|通貨膨脹|消費者物價", re.I), re.compile(r"消費者物價指數|CPI"), "消費者物價（CPI）"),
    ("jobs", re.compile(r"失業|就業|勞動力"), re.compile(r"失業率"), "失業率"),
    ("wage", re.compile(r"薪資|薪水|平均薪|月薪中位"), re.compile(r"經常性薪資|總薪資|薪資"), "薪資"),
    ("gdp", re.compile(r"GDP|經濟成長|國內生產毛額", re.I), re.compile(r"經濟成長率|GDP", re.I), "經濟成長率"),
)
STAT_ROW = re.compile(
    r'<a href="(News_Content\.aspx\?n=3703&(?:amp;)?s=\d+)"\s+title="([^"]+)".*?<span>(\d{3})-(\d{2})-(\d{2})</span>',
    re.S)
QUAKE_ROW = re.compile(r'<tr id="eq-\d+" class="eq-row".*?</tr>', re.S)


def roc_period(title):
    """標題裡的資料期別（民國 → 西元），例如「115年10月」→ "2026 年 10 月"、「115年第3季」→ "2026 年第 3 季"。"""
    match = re.search(r"(\d{3})年(?:第(\d)季|(\d{1,2})月)?", title)
    if not match:
        return ""
    year = int(match[1]) + 1911
    if match[2]:
        return f"{year} 年第 {match[2]} 季"
    if match[3]:
        return f"{year} 年 {int(match[3])} 月"
    return f"{year} 年"


def parse_stat_list(raw):
    """主計總處統計發布列表 → [{"title", "date", "url"}]，照網頁順序（最新在前）。"""
    items = []
    for href, title, year, month, day in STAT_ROW.findall(raw or ""):
        items.append({"title": html.unescape(title).strip().replace("％", "%"), "url": STAT_BASE + html.unescape(href),
                      "date": f"{int(year) + 1911}-{month}-{day}"})
    return items


def stat_topics(text):
    return [topic for topic in STAT_TOPICS if topic[1].search(text or "")]


def stat_lines(items, text):
    """問到的指標各取最新一則發布（再附上一期給模型比較），標明期別和發布日。"""
    lines = []
    for _, _, title_pattern, label in stat_topics(text):
        matched = [item for item in items if title_pattern.search(item["title"])]
        if not matched:
            continue
        latest = matched[0]
        line = (f"- 主計總處最新發布的{label}（{latest['date']} 發布，資料期別 {roc_period(latest['title']) or '見標題'}）："
                f"{latest['title']}。{latest['url']}")
        if len(matched) > 1:
            line += f"（上一期：{matched[1]['title']}，{matched[1]['date']} 發布）"
        lines.append(line)
    if lines:
        lines.append("  資料源：行政院主計總處統計發布（官方）。同一指標只報最新期別，並說是幾月的資料。")
    return lines


def _text(fragment):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def parse_quakes(raw):
    """氣象署地震列表（公開網頁片段，不是正式 API）→ [{num, when, intensity, place, depth, magnitude, url}]。
    結構變了就回空清單（呼叫端會改用一般搜尋），不丟例外。"""
    quakes = []
    for row in QUAKE_ROW.findall(raw or ""):
        num = re.search(r'data-num="(\d+)"', row)
        link = re.search(r'href="(/V8/C/E/EQ/EQ(\d{3})\d{3}-(\d{4})-(\d{4})\d*\.html)"', row)
        when = re.search(r"<span>(\d{2})/(\d{2}) (\d{2}):(\d{2})", row)
        intensity = re.search(r'headers="maximum"[^>]*>([^<]+)<', row)
        place = re.search(r"<span>地點</span>(.*?)</li>", row, re.S)
        depth = re.search(r"<span>深度</span>\s*([\d.]+)\s*km", row)
        magnitude = re.search(r"<span>地震規模</span>\s*([\d.]+)", row)
        if not (num and link and when and magnitude):
            continue
        year = int(link[2]) + 1911
        quakes.append({
            "num": num[1], "when": f"{year}-{when[1]}-{when[2]} {when[3]}:{when[4]}",
            "intensity": _text(intensity[1]) if intensity else "", "place": _text(place[1]) if place else "",
            "depth": depth[1] if depth else "", "magnitude": magnitude[1], "url": QUAKE_BASE + link[1]})
    return quakes


def quake_lines(quakes):
    """最近一筆（含小區域地震）＋最近一筆有編號的顯著地震。"""
    if not quakes:
        return []

    def describe(q):
        kind = "小區域地震" if q["num"] == "000" else f"第 {q['num']} 號顯著有感地震"
        return (f"{q['when']}（台北時間）{q['place']}，規模 {q['magnitude']}、深度 {q['depth']} 公里、"
                f"最大震度 {q['intensity']}（{kind}）。{q['url']}")

    lines = [f"- 氣象署地震列表最新一筆：{describe(quakes[0])}"]
    numbered = next((q for q in quakes if q["num"] != "000"), None)
    if numbered and numbered is not quakes[0]:
        lines.append(f"- 最近一筆有編號的顯著有感地震：{describe(numbered)}")
    lines.append("  資料源：中央氣象署地震測報中心（官方）。")
    return lines


def revenue_lines(rows, codes):
    """證交所上市公司月營收（openapi t187ap05_L，只有最新一個月）。codes：四碼股票代號。"""
    lines = []
    for code in codes:
        row = next((r for r in rows if str(r.get("公司代號")) == code), None)
        if not row:
            continue
        ym = str(row.get("資料年月") or "")
        period = f"{int(ym[:3]) + 1911} 年 {int(ym[3:])} 月" if len(ym) == 5 and ym.isdigit() else ym

        def yi(key):  # 千元 → 億元
            try:
                return f"{int(row.get(key) or 0) / 1e5:,.1f} 億元"
            except ValueError:
                return "不明"

        def pct(key):
            try:
                return f"{float(row.get(key)):+.2f}%"
            except (TypeError, ValueError):
                return "不明"

        issued = str(row.get("出表日期") or "")
        issued = f"{int(issued[:3]) + 1911}-{issued[3:5]}-{issued[5:7]}" if len(issued) == 7 else issued
        lines.append(
            f"- {row.get('公司名稱', code)}（{code}）{period}營收 {yi('營業收入-當月營收')}，"
            f"月增 {pct('營業收入-上月比較增減(%)')}、年增 {pct('營業收入-去年同月增減(%)')}；"
            f"今年累計 {yi('累計營業收入-當月累計營收')}（累計年增 {pct('累計營業收入-前期比較增減(%)')}）。"
            f"證交所 {issued} 出表。")
    if lines:
        lines.append("  資料源：臺灣證券交易所公開資訊（上市公司每月營收，官方）。這裡只有最新一個月；"
                     "問「最近一季」時說明這是月營收，季營收和獲利要看公司財報。")
    return lines


_FARES = {}
THSR_NAMES = {"0990": "南港", "1000": "台北", "1010": "板橋", "1020": "桃園", "1030": "新竹", "1035": "苗栗",
              "1040": "台中", "1043": "彰化", "1047": "雲林", "1050": "嘉義", "1060": "台南", "1070": "左營"}


def thsr_fares():
    """高鐵票價表（交通部 TDX ODFare，匯出成 assets/thsr_fares.json，不即時呼叫以免用掉每天 20 次的匿名額度）。"""
    if not _FARES:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "thsr_fares.json")
        try:
            with open(path, encoding="utf-8") as handle:
                _FARES.update(json.load(handle))
        except (OSError, ValueError):
            pass
    return _FARES


def fare_line(origin_id, dest_id, table=None):
    table = table if table is not None else thsr_fares()
    fares = (table.get("pairs") or {}).get(f"{origin_id}-{dest_id}") or (table.get("pairs") or {}).get(
        f"{dest_id}-{origin_id}")
    if not fares:
        return ""
    names = f"{THSR_NAMES.get(origin_id, origin_id)}→{THSR_NAMES.get(dest_id, dest_id)}"
    parts = [f"標準車廂全票 {fares['standard']} 元"]
    if fares.get("business"):
        parts.append(f"商務車廂 {fares['business']} 元")
    if fares.get("free"):
        parts.append(f"自由座 {fares['free']} 元")
    if fares.get("concession"):
        parts.append(f"孩童／敬老／愛心等優待票（標準車廂）{fares['concession']} 元")
    return (f"- 高鐵 {names} 票價：" + "、".join(parts) + "。早鳥、大學生等優惠另計。"
            f"資料源：交通部 TDX 高鐵票價（官方，{table.get('exported', '')} 匯出）。")
